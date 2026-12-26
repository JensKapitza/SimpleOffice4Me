(() => {
  'use strict';
  const root = document.querySelector('[data-screen-root]');
  if (!root) return;
  const byId = (id) => document.getElementById(id);
  const message = byId('screen-message');
  const roleLabel = byId('screen-session-role');
  const stateLabel = byId('screen-session-state');
  const audioStatus = byId('screen-share-audio-status');
  let clearAudioStatus = () => {};
  let captureEpoch = 0;
  let session = null, role = '', code = '', pc = null, stream = null;
  let pollTimer = null, lastSequence = 0, stopping = false, pollFailures = 0, starting = false;
  let iceServers = [], iceLoaded = false;
  const pendingCandidates = [];
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';

  const show = (text, kind = 'secondary') => {
    message.className = `alert alert-${kind}`;
    message.textContent = text;
  };
  const setState = (value) => { stateLabel.textContent = value || 'nicht verbunden'; };
  const watchOutgoingAudio = (capture, addedTracks) => {
    if (!audioStatus || stream !== capture || role !== 'sender') return;
    const audio = addedTracks.filter(track => track.kind === 'audio');
    const update = () => {
      if (stream !== capture || role !== 'sender' || stopping) return;
      const active = audio.some(track => track.readyState === 'live' && track.enabled && !track.muted);
      const next = active ? audioStatus.dataset.withAudio : audioStatus.dataset.videoOnly;
      if (audioStatus.textContent !== next) audioStatus.textContent = next;
    };
    const events = ['ended', 'mute', 'unmute'];
    for (const track of audio) for (const event of events) track.addEventListener(event, update);
    const removeTrack = event => {
      if (stream !== capture || role !== 'sender' || stopping) return;
      if (event.track.kind === 'video') { void stop(true); return; }
      if (audio.includes(event.track)) { event.track.stop(); update(); }
    };
    capture.addEventListener?.('removetrack', removeTrack);
    clearAudioStatus = () => {
      for (const track of audio) for (const event of events) track.removeEventListener(event, update);
      capture.removeEventListener?.('removetrack', removeTrack);
      audioStatus.textContent = '';
    };
    update();
  };
  const api = async (url, options = {}) => {
    const headers = new Headers(options.headers || {});
    if (options.method && options.method !== 'GET') headers.set('X-CSRF-Token', csrf);
    if (options.body) headers.set('Content-Type', 'application/json');
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch(url, {...options, headers, credentials: 'same-origin', signal: controller.signal});
      if (!response.ok) {
        const error = new Error(`Serverfehler HTTP ${response.status}`);
        error.status = response.status; throw error;
      }
      return await response.json();
    } finally { window.clearTimeout(timeout); }
  };
  const sendSignal = (type, payload) => {
    if (!session || !role) return Promise.reject(new Error('Keine aktive Session.'));
    return api(`/screen/api/sessions/${encodeURIComponent(session.session_id)}/signals`, {
      method: 'POST', body: JSON.stringify({role, code, type, payload})
    });
  };
  const signalFailure = (context, error) => {
    const detail = error instanceof Error ? error.message : String(error || 'unbekannt');
    show(`${context}: ${detail}`, 'danger'); setState('Fehler');
  };
  const flushCandidates = async (peer, active) => {
    if (!peer.remoteDescription) return;
    while (active() && pendingCandidates.length) {
      await peer.addIceCandidate(pendingCandidates.shift());
    }
  };
  const loadIceServers = async () => {
    if (iceLoaded) return iceServers;
    iceLoaded = true;
    const endpoint = root.dataset?.iceUrl || '';
    if (!endpoint) return iceServers;
    try {
      const data = await api(endpoint);
      if (Array.isArray(data.iceServers)) iceServers = data.iceServers;
    } catch (_) {
      // Relay is optional. Direct ICE remains available when the relay endpoint
      // is disabled or temporarily unavailable.
      iceServers = [];
    }
    return iceServers;
  };
  const createPeer = async () => {
    const servers = await loadIceServers();
    const peer = new RTCPeerConnection({iceServers: servers});
    peer.onicecandidate = (event) => {
      if (pc !== peer || !session || stopping) return;
      if (event.candidate) sendSignal('ice', event.candidate.toJSON())
        .catch((error) => { if (pc === peer && session && !stopping) signalFailure('ICE-Kandidat konnte nicht übertragen werden', error); });
    };
    peer.onconnectionstatechange = () => {
      if (pc !== peer || !session || stopping) return;
      setState(peer.connectionState);
      if (['disconnected', 'failed', 'closed'].includes(peer.connectionState)) window.SimpleOfficeScreenSupport?.disconnected();
      if (peer.connectionState === 'failed') {
        signalFailure('WebRTC-Verbindung fehlgeschlagen', 'ICE-Aushandlung ohne Ergebnis');
        void stop(true, false);
      } else if (peer.connectionState === 'closed') {
        void stop(true, false);
      }
    };
    peer.onicecandidateerror = (event) => { if (pc === peer && session && !stopping) signalFailure('ICE-Fehler', event.errorText || event.errorCode); };
    return peer;
  };
  const handleSignals = async (messages) => {
    const current = session, peer = pc, currentRole = role;
    const active = () => current && peer && session === current && pc === peer && role === currentRole && !stopping;
    for (const item of messages) {
      if (!active()) return;
      lastSequence = Math.max(lastSequence, Number(item.seq || 0));
      try {
        if (item.type === 'offer' && currentRole === 'receiver') {
          await peer.setRemoteDescription(item.payload);
          if (!active()) return;
          await flushCandidates(peer, active);
          if (!active()) return;
          const answer = await peer.createAnswer();
          if (!active()) return;
          await peer.setLocalDescription(answer);
          if (!active()) return;
          await sendSignal('answer', peer.localDescription.toJSON());
        } else if (item.type === 'answer' && currentRole === 'sender') {
          await peer.setRemoteDescription(item.payload);
          if (!active()) return;
          await flushCandidates(peer, active);
        } else if (item.type === 'ice' && item.payload) {
          if (peer.remoteDescription) await peer.addIceCandidate(item.payload);
          else pendingCandidates.push(item.payload);
        } else if (item.type === 'bye') {
          show('Die Gegenstelle hat die Verbindung beendet.', 'secondary'); await stop(false, false); return;
        }
      } catch (error) {
        if (!active()) return;
        signalFailure(`WebRTC-${item.type}-Verarbeitung fehlgeschlagen`, error);
        await stop(true, false); return;
      }
    }
  };
  const poll = async () => {
    if (!session || !role || stopping) return;
    const polledSession = session;
    try {
      const suffix = `?role=${encodeURIComponent(role)}&after=${lastSequence}`;
      const data = await api(`/screen/api/sessions/${encodeURIComponent(session.session_id)}/signals${suffix}`, {headers: {'X-Screen-Code': code}});
      if (session !== polledSession || stopping) return;
      await handleSignals(data.messages || []);
      if (session !== polledSession || stopping) return;
      pollFailures = 0;
      lastSequence = Math.max(lastSequence, Number(data.last_sequence || 0));
    } catch (error) {
      if (session !== polledSession || stopping) return;
      signalFailure('Signaling-Verbindung fehlgeschlagen', error);
      pollFailures += 1;
      if ([403, 404, 410].includes(error.status) || pollFailures >= 3) {
        await stop(false, false); return;
      }
    }
    if (session === polledSession && !stopping) pollTimer = window.setTimeout(poll, pollFailures ? 700 * (2 ** pollFailures) : 700);
  };
  const stopNativeCapture = () => {
    try { window.SimpleOfficeNativeScreen?.stopShare?.(); } catch (_) { /* optional bridge */ }
  };
  const stop = async (notify = true, resetMessage = true) => {
    if (stopping) return;
    captureEpoch += 1;
    stopping = true;
    window.SimpleOfficeScreenSupport?.stop();
    const supportPanel = byId('screen-support-panel');
    if (supportPanel) supportPanel.hidden = false;
    window.SimpleOfficeScreenWorkspace?.stop();
    if (pollTimer) window.clearTimeout(pollTimer); pollTimer = null;
    // Start notification while identifiers still exist, but release capture immediately.
    const notification = notify && session && role === 'sender' ? sendSignal('bye', null).catch(() => {}) : Promise.resolve();
    clearAudioStatus(); clearAudioStatus = () => {};
    if (pc) pc.close(); pc = null;
    if (stream) stream.getTracks().forEach((track) => track.stop()); stream = null;
    stopNativeCapture();
    session = null; role = ''; code = ''; lastSequence = 0; pendingCandidates.length = 0;
    byId('screen-local-preview').srcObject = null; byId('screen-local-preview').classList.add('d-none');
    byId('screen-remote-video').srcObject = null; byId('screen-remote-video').classList.add('d-none');
    byId('screen-share-code-box').classList.add('d-none');
    byId('screen-share-code').value = '';
    byId('screen-share-link-box')?.classList.add('d-none');
    const qr = byId('screen-share-qr'); qr.removeAttribute('src'); qr.classList.add('d-none');
    byId('screen-share-start').disabled = false;
    byId('screen-share-stop').disabled = true; byId('screen-receive-stop').disabled = true; byId('screen-fullscreen').disabled = true;
    roleLabel.textContent = '–'; setState('nicht verbunden'); pollFailures = 0; stopping = false;
    if (resetMessage) show('Freigabe beendet.', 'secondary');
    await notification;
  };
  const captureDisplay = async () => {
    if (window.SimpleOfficeNativeScreen?.startShare) {
      const nativeStream = await window.SimpleOfficeNativeScreen.startShare();
      if (nativeStream instanceof MediaStream && nativeStream.getVideoTracks().length) return nativeStream;
    }
    if (!navigator.mediaDevices?.getDisplayMedia) throw new Error('Bildschirmaufnahme wird von diesem Browser nicht unterstützt.');
    return navigator.mediaDevices.getDisplayMedia({video: {frameRate: {ideal: 30, max: 60}}, audio: true});
  };

  byId('screen-share-start').addEventListener('click', async () => {
    if (starting || session || stream) return;
    starting = true;
    const epoch = ++captureEpoch;
    const isCurrent = () => captureEpoch === epoch && role === 'sender' && !stopping;
    const startButton = byId('screen-share-start');
    startButton.disabled = true;
    let captureSession = null;
    try {
      role = 'sender'; roleLabel.textContent = 'Sender'; setState('Code wird erzeugt');
      const created = await api('/screen/api/sessions', {method: 'POST', body: '{}'});
      captureSession = created.session;
      if (!isCurrent()) {
        if (captureSession?.session_id && captureSession.join_code) await api(
          `/screen/api/sessions/${encodeURIComponent(captureSession.session_id)}/signals`,
          {method:'POST', body:JSON.stringify({role:'sender',code:captureSession.join_code,type:'bye',payload:null})}
        ).catch(() => {});
        return;
      }
      session = captureSession; code = session.join_code;
      byId('screen-share-code').value = code;
      byId('screen-share-link').value = `${window.location?.origin || ''}/screen/view/${encodeURIComponent(code)}`;
      byId('screen-proxy-link').value = root.dataset.proxyOrigin ? `${root.dataset.proxyOrigin}/screen/view/${encodeURIComponent(code)}` : '';
      byId('screen-share-link-box')?.classList.remove('d-none');
      byId('screen-share-code-box').classList.remove('d-none');
      const qr = byId('screen-share-qr');
      qr.src = `/screen/api/sessions/${encodeURIComponent(session.session_id)}/connect-qr.svg`;
      qr.classList.remove('d-none');
      byId('screen-share-stop').disabled = false;
      show(`Verbindungscode ${code} ist bereit. Jetzt Bildschirmfreigabe auswählen.`, 'primary');
      setState('Bildschirmauswahl');
      const capture = await captureDisplay();
      if (!isCurrent() || session !== captureSession) {
        capture.getTracks().forEach(track => track.stop());
        // A native capture can finish starting after the first Stop call.
        if (!session || role !== 'sender') stopNativeCapture();
        return;
      }
      stream = capture;
      if (!capture.getVideoTracks().some(track => track.readyState === 'live')) { await stop(true); return; }
      for (const track of capture.getVideoTracks()) {
        track.addEventListener('ended', () => { if (isCurrent() && stream === capture) void stop(true); });
      }
      window.SimpleOfficeScreenWorkspace?.start();
      window.SimpleOfficeScreenSupport?.start(session, role, code);
      const preview = byId('screen-local-preview'); preview.srcObject = stream; preview.classList.remove('d-none');
      const peer = await createPeer();
      if (!isCurrent() || stream !== capture || session !== captureSession) { peer.close(); return; }
      pc = peer;
      const addedTracks = capture.getTracks();
      addedTracks.forEach(track => pc.addTrack(track, capture));
      const active = () => isCurrent() && stream === capture && session === captureSession && pc === peer;
      const offer = await peer.createOffer();
      if (!active()) return;
      await peer.setLocalDescription(offer);
      if (!active()) return;
      await sendSignal('offer', peer.localDescription.toJSON());
      if (!active()) return;
      watchOutgoingAudio(capture, addedTracks);
      poll();
      show(`Teilen aktiv. Verbindungscode: ${code}`, 'success'); setState('wartet auf Empfänger');
    } catch (error) {
      if (!isCurrent() || (captureSession && session !== captureSession)) return;
      await stop(true, false);
      signalFailure('Bildschirmfreigabe konnte nicht gestartet werden', error);
    } finally {
      starting = false;
      if (!session) startButton.disabled = false;
    }
  });
  byId('screen-share-stop').addEventListener('click', () => stop(true));
  byId('screen-copy-code').addEventListener('click', async () => {
    const value = byId('screen-share-code').value;
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value);
      show('Verbindungscode kopiert.', 'success');
    } catch (_) {
      byId('screen-share-code').select();
      show('Verbindungscode ist markiert und kann kopiert werden.', 'secondary');
    }
  });
  byId('screen-copy-link')?.addEventListener('click', async () => {
    const input = byId('screen-share-link');
    try { await navigator.clipboard.writeText(input.value); show('Zuschauer-Link kopiert.', 'success'); }
    catch (_) { input.select(); show('Zuschauer-Link zum Kopieren markiert.', 'secondary'); }
  });
  byId('screen-copy-proxy-link')?.addEventListener('click', async () => {
    const input = byId('screen-proxy-link');
    if (!input.value) { show('Kein LAN-Proxy-Link verfügbar.', 'warning'); return; }
    try { await navigator.clipboard.writeText(input.value); show('LAN-Link kopiert.', 'success'); }
    catch (_) { input.select(); show('LAN-Link zum Kopieren markiert.', 'secondary'); }
  });
  byId('screen-receive-start').addEventListener('click', async () => {
    let epoch;
    try {
      await stop(false, false);
      epoch = ++captureEpoch;
      const joinCode = String(byId('screen-join-code').value || '').trim().toUpperCase();
      if (!joinCode) throw new Error('Verbindungscode fehlt.');
      const resolved = await api('/screen/api/join', {method: 'POST', body: JSON.stringify({code:joinCode})});
      if (captureEpoch !== epoch || stopping) return;
      session = resolved.session; role = 'receiver'; code = joinCode;
      const current = session;
      const supportPanel = byId('screen-support-panel');
      if (supportPanel) supportPanel.hidden = session.view_only === true;
      if (session.view_only !== true) window.SimpleOfficeScreenSupport?.start(session, role, code);
      roleLabel.textContent = 'Empfänger'; setState('verbindet');
      const peer = await createPeer();
      if (captureEpoch !== epoch || session !== current || role !== 'receiver' || stopping) { peer.close(); return; }
      pc = peer;
      peer.ontrack = (event) => {
        if (pc !== peer || session !== current || stopping) return;
        const video = byId('screen-remote-video'); video.srcObject = event.streams[0];
        video.classList.remove('d-none'); byId('screen-fullscreen').disabled = false;
      };
      byId('screen-receive-stop').disabled = false; poll(); show('Verbindung wird aufgebaut …', 'primary');
    } catch (error) { if (epoch !== captureEpoch) return; await stop(false, false); signalFailure('Verbindung fehlgeschlagen', error); }
  });
  const viewerCode = String(root.dataset?.viewerCode || '').trim();
  if (viewerCode) {
    byId('screen-join-code').value = viewerCode;
    byId('screen-receive-start').click();
  }
  byId('screen-receive-stop').addEventListener('click', () => stop(true));
  byId('screen-fullscreen').addEventListener('click', async () => {
    try { await byId('screen-remote-video').requestFullscreen?.(); }
    catch (error) { signalFailure('Vollbild konnte nicht geöffnet werden', error); }
  });
  byId('screen-android-cast')?.addEventListener('click', () => {
    const result = window.SimpleOfficeNativeScreen?.openCast?.();
    show(result === 'ok' ? 'Android Anzeige-Auswahl wurde geöffnet.' : 'Auf diesem Gerät ist keine System-Anzeige-Auswahl verfügbar.', result === 'ok' ? 'success' : 'warning');
  });
  document.querySelectorAll('[data-desktop-screen-action]').forEach((button) => button.addEventListener('click', async (event) => {
    if (!window.simpleOfficeDesktop?.screenAction) return;
    event.preventDefault();
    try {
      const result = await window.simpleOfficeDesktop?.screenAction(button.dataset.desktopScreenAction);
      show(result?.message || 'Systemdialog wurde geöffnet.', 'success');
    } catch (error) { signalFailure('Systemdialog konnte nicht geöffnet werden', error); }
  }));
  window.addEventListener('beforeunload', (event) => {
    if (stream) { event.preventDefault(); event.returnValue = ''; }
  });
  window.addEventListener('pagehide', () => {
    window.SimpleOfficeScreenSupport?.disconnected();
    if (session && role === 'sender') {
      fetch(`/screen/api/sessions/${encodeURIComponent(session.session_id)}/signals`, {
        method: 'POST', credentials: 'same-origin', keepalive: true,
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
        body: JSON.stringify({role, code, type: 'bye', payload: null})
      }).catch(() => {});
    }
    void stop(false, false);
  });
})();
