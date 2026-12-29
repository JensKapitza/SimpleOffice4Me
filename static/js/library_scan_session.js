(() => {
  'use strict';

  const tx = (german, english) => window.SimpleOfficeI18n?.text(german, english) ?? german;

  const textNode = (text, className = '') => {
    const node = document.createElement('div');
    node.className = className;
    node.textContent = String(text ?? '');
    return node;
  };

  const requestId = () => {
    if (window.crypto?.randomUUID) return window.crypto.randomUUID();
    const bytes = new Uint8Array(16);
    window.crypto.getRandomValues(bytes);
    return [...bytes].map(value => value.toString(16).padStart(2, '0')).join('');
  };

  const create = options => {
    let session = null;
    let revision = 0;
    let pendingScan = null;
    let actionPending = false;
    let statusUnknown = false;
    let actionUnconfirmed = false;
    let statusReadPending = false;
    const status = options.status;
    const history = options.history;
    const location = options.location;
    const input = options.input;
    const scanButton = options.scanButton;
    const buttons = options.buttons;
    const recoveryButton = options.recoveryButton;
    const cameraButton = options.cameraButton;

    const updateControls = () => {
      const blocked = actionPending || statusUnknown || statusReadPending;
      const active = session?.status === 'active' && !blocked;
      input.disabled = !active;
      scanButton.disabled = !active || pendingScan !== null;
      if (cameraButton) cameraButton.disabled = scanButton.disabled;
      for (const button of Object.values(buttons)) button.disabled = blocked;
      location.disabled = Boolean(session) || blocked;
      if (recoveryButton) {
        recoveryButton.hidden = !statusUnknown || actionPending || pendingScan !== null || statusReadPending;
        recoveryButton.disabled = recoveryButton.hidden;
      }
    };

    const render = value => {
      session = value && typeof value === 'object' ? value : null;
      const active = session?.status === 'active';
      const paused = session?.status === 'paused';
      buttons.start.hidden = Boolean(session);
      buttons.pause.hidden = !active;
      buttons.resume.hidden = !paused;
      buttons.finish.hidden = !session;
      updateControls();
      if (!session) {
        status.textContent = tx('Keine Scan-Sitzung aktiv.', 'No scan session is active.');
        history.replaceChildren();
        return;
      }
      if ([...location.options].some(option => option.value === session.location_id)) {
        location.value = session.location_id;
      }
      const stateLabel = active ? tx('läuft', 'running') : tx('pausiert', 'paused');
      status.textContent = [
        `${tx('Sitzung', 'Session')} ${stateLabel}: ${session.location_path || tx('Standort', 'Location')}`,
        `${session.total || 0} ${tx('Scans', 'scans')}`,
        `${session.assigned || 0} ${tx('zugeordnet', 'assigned')}`,
        `${session.duplicates || 0} ${tx('Dubletten', 'duplicates')}`,
        `${session.missing || 0} ${tx('offen', 'open')}`,
        `${session.errors || 0} ${tx('Fehler', 'errors')}`,
      ].join(' · ');
      history.replaceChildren();
      const labels = {
        assigned: tx('Zugeordnet', 'Assigned'),
        duplicate: tx('Bereits am Standort', 'Already at this location'),
        missing: tx('Noch nicht im Inventar', 'Not in inventory yet'),
        error: tx('Fehler', 'Error'),
      };
      for (const row of [...(session.recent || [])].reverse()) {
        const label = labels[row.outcome] || tx('Scan', 'Scan');
        const identity = row.display_id ? ` #${row.display_id}` : '';
        const name = row.name ? ` ${row.name}` : '';
        history.append(textNode(`${label}:${identity}${name}`, 'list-group-item py-2'));
      }
    };

    const validSession = value => value === null || (
      value && typeof value === 'object' && typeof value.session_id === 'string'
      && value.session_id.length > 0 && typeof value.location_id === 'string'
      && value.location_id.length > 0 && ['active', 'paused'].includes(value.status)
      && (value.recent === undefined || Array.isArray(value.recent)));
    const hasSession = payload => payload && payload.ok !== false
      && Object.prototype.hasOwnProperty.call(payload, 'session') && validSession(payload.session);

    const markUnknown = () => {
      actionUnconfirmed = true;
      statusUnknown = true;
      status.textContent = tx('Sitzungsstatus unklar. Scannen gesperrt, bis laufende Antworten geklärt sind.',
        'Session status unknown. Scanning is locked until pending responses are resolved.');
      updateControls();
    };

    // An unconfirmed lifecycle POST is never repeated. Wait for any scan
    // acknowledgement as well, then perform exactly one authoritative GET.
    const readStatus = async (recovery = false, keyboardRecovery = false) => {
      if (actionPending || pendingScan !== null || statusReadPending) return;
      // Move focus before hiding its owner. Only an explicit recovery from
      // the focused button transfers focus; background reads never do.
      if (keyboardRecovery) status.focus({preventScroll: true});
      statusUnknown = true;
      statusReadPending = true;
      status.textContent = tx('Sitzungsstatus wird geprüft. Scannen gesperrt.',
        'Checking session status. Scanning is locked.');
      updateControls();
      const requested = ++revision;
      try {
        const response = await fetch(options.url, {
          method: 'GET', cache: 'no-store', credentials: 'same-origin', redirect: 'error',
          headers: {'Accept': 'application/json'},
        });
        const payload = await response.json().catch(() => ({}));
        if (requested !== revision) return;
        if (!response.ok || !hasSession(payload)) throw new Error('Unconfirmed session status');
        statusUnknown = false;
        render(payload.session);
        if (recovery) status.textContent += actionUnconfirmed
          ? tx(' · Aktueller Status geprüft; vorherige Aktion nicht bestätigt.',
            ' · Current status checked; previous action was not confirmed.')
          : tx(' · Aktueller Status geprüft.', ' · Current status checked.');
        actionUnconfirmed = false;
      } catch {
        if (requested !== revision) return;
        statusUnknown = true;
        status.textContent = tx('Sitzungsstatus unklar. Scannen gesperrt. Bitte Status erneut prüfen.',
          'Session status unknown. Scanning is locked. Please check the status again.');
      } finally {
        statusReadPending = false;
        updateControls();
        if (keyboardRecovery && document.activeElement === status && document.hasFocus?.() !== false) {
          const next = statusUnknown ? recoveryButton : session?.status === 'active' ? input
            : session?.status === 'paused' ? buttons.resume : location.value ? buttons.start : location;
          if (next && !next.hidden && !next.disabled) next.focus({preventScroll: true});
        }
      }
    };

    const recoverWhenReady = () => statusUnknown && !actionPending && pendingScan === null
      ? readStatus(true) : undefined;

    recoveryButton?.addEventListener('click', () => {
      if (statusUnknown && !actionPending && pendingScan === null && !statusReadPending) {
        return readStatus(true, document.activeElement === recoveryButton);
      }
    });

    const action = async (name, extra = {}) => {
      if (actionPending || statusUnknown || statusReadPending) return null;
      revision += 1;
      actionPending = true;
      updateControls();
      try {
        const form = new FormData();
        form.set('_csrf_token', options.csrf);
        form.set('action', name);
        for (const [key, value] of Object.entries(extra)) form.set(key, value);
        const response = await fetch(options.url, {
          method: 'POST',
          body: form,
          headers: {'Accept': 'application/json'},
        });
        const payload = await response.json().catch(() => ({}));
        const expected = name === 'finish' ? null : name === 'pause' ? 'paused' : 'active';
        if (!response.ok || !hasSession(payload)
            || (expected === null ? payload.session !== null : payload.session?.status !== expected)) {
          throw new Error('Unconfirmed lifecycle action');
        }
        revision += 1;
        render(payload.session);
        return payload.session;
      } catch {
        markUnknown();
        return null;
      } finally {
        actionPending = false;
        updateControls();
        await recoverWhenReady();
      }
    };

    buttons.start.addEventListener('click', async () => {
      if (actionPending || statusUnknown || statusReadPending) return;
      if (!location.value) {
        status.textContent = tx('Bitte zuerst ein Regal auswählen oder scannen.', 'Select or scan a shelf first.');
        return;
      }
      const result = await action('start', {location_id: location.value});
      if (result?.status === 'active') input.focus();
    });
    buttons.pause.addEventListener('click', () => action('pause'));
    buttons.resume.addEventListener('click', async () => {
      const result = await action('resume');
      if (result?.status === 'active') input.focus();
    });
    buttons.finish.addEventListener('click', async () => {
      if (actionPending || statusUnknown || statusReadPending) return;
      if (!window.confirm(tx('Scan-Sitzung abschließen? Der Sitzungsfortschritt wird danach verworfen.', 'Finish the scan session? Its progress will be discarded.'))) return;
      await action('finish');
    });

    return Object.freeze({
      load: async () => {
        updateControls();
        const requested = ++revision;
        try {
          const response = await fetch(options.url, {
            method: 'GET', cache: 'no-store', credentials: 'same-origin', redirect: 'error',
            headers: {'Accept': 'application/json'},
          });
          const payload = await response.json().catch(() => ({}));
          if (requested !== revision) return;
          if (!response.ok || !hasSession(payload)) throw new Error('Unconfirmed initial session status');
          statusUnknown = false;
          render(payload.session);
        } catch {
          if (requested !== revision) return;
          statusUnknown = true;
          status.textContent = tx('Sitzungsstatus unklar. Scannen gesperrt. Bitte Status erneut prüfen.',
            'Session status unknown. Scanning is locked. Please check the status again.');
          updateControls();
        }
      },
      requireActive: () => {
        if (actionPending || statusUnknown || statusReadPending || pendingScan !== null) return false;
        if (session?.status === 'active') return true;
        status.textContent = session ? tx('Die Scan-Sitzung ist pausiert.', 'The scan session is paused.') : tx('Bitte zuerst eine Scan-Sitzung starten.', 'Start a scan session first.');
        return false;
      },
      addRequestFields: (form, expected = null) => {
        if (actionPending || statusUnknown || statusReadPending || pendingScan !== null || session?.status !== 'active') return null;
        if (expected && (expected.sessionId !== session.session_id || expected.locationId !== session.location_id
            || typeof expected.scanId !== 'string' || !expected.scanId || expected.scanId.length > 64)) return null;
        form.set('scan_session_id', session.session_id);
        form.set('scan_id', expected ? expected.scanId : requestId());
        pendingScan = ++revision;
        updateControls();
        return pendingScan;
      },
      isCurrent: requested => requested === revision,
      accept: (value, requested = revision) => {
        if (requested !== revision) return false;
        revision += 1;
        render(value);
        return true;
      },
      finishRequest: requested => {
        if (pendingScan !== requested) return;
        pendingScan = null;
        updateControls();
        return recoverWhenReady();
      },
    });
  };

  window.SimpleOfficeLibraryScanSession = Object.freeze({create});
})();
