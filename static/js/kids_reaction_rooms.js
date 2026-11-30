(function () {
  "use strict";
  const page = document.querySelector("[data-reaction-room]");
  if (!page) return;
  const { keyStation, elapsedMs } = globalThis.KidsReactionGame;
  const element = (name) => page.querySelector(`[data-room-${name}]`);
  const text = (en, de) => page.dataset.en === "1" ? en : de;
  const tickMs = 500;
  const notice = element("notice");
  const entry = element("entry");
  const play = element("play");
  const touch = element("touch");
  const keyboard = element("keyboard");
  const kickoff = element("start");
  const next = element("next");
  const leave = element("leave");
  const mode = element("mode");
  const peers = element("roster");
  const invite = element("invite");
  const qrWrap = element("qr-wrap");
  const qr = element("qr");
  const CODE_PATTERN = /^[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{8}$/;
  const stationLabel = element("station");
  const targetLabel = element("target");
  const board = element("board");
  const result = element("result");
  const times = element("times");
  let token = "";
  let room = null;
  let epoch = 0;
  let busy = false;
  let queued = null;
  let pollTimer = null;
  let cueTimer = null;
  let cue = null;
  let pressed = false;
  let drawn = null;
  let lastCueAt = -Infinity;
  const usbButton = element("usb");
  const usbStatus = element("usb-status");
  const usbApi = globalThis.KidsReactionUsb;
  const arrayApi = globalThis.KidsReactionArrayUsb;
  const protocol = element("usb-protocol");
  const protocolWrap = element("usb-protocol-wrap");
  const arrayPanel = element("usb-array");
  const arrayIdentity = element("usb-array-identity");
  const arrayStatus = element("usb-array-status");
  const arrayNote = element("usb-array-note");
  const arrayGame = element("usb-array-game");
  const arrayShortcut = element("usb-array-shortcut");
  const arrayLocate = element("usb-array-locate");
  const canUsb = !!(usbButton && usbStatus && usbApi && window.top === window
    && window.isSecureContext && navigator.serial?.requestPort);
  let usbSession = null;
  const hostButton = element("host");
  const joinButton = element("join-submit");
  const roomCode = element("code");

  function usbControls() {
    if (!canUsb) return;
    const pending = !!usbSession && !usbSession.ready;
    const array = usbSession?.array === true;
    const arrayBlocked = array && (usbSession.acquiring || usbSession.board?.pending ||
      usbSession.board?.mode !== "game" || usbSession.board?.permission !== true);
    hostButton.disabled = joinButton.disabled = roomCode.disabled = pending || Boolean(arrayBlocked);
    if (protocol) protocol.disabled = !!usbSession;
    if (arrayPanel) arrayPanel.hidden = !array || !usbSession.ready;
    // The browser owns the chooser. Allow cancellation from the app once the
    // port has been selected, without leaving a second chooser open.
    usbButton.disabled = pending && !usbSession.board;
    copy(usbButton, usbSession?.ready ? text("Disconnect Pico", "Pico trennen") :
      pending ? (usbSession.board ? text("Cancel Pico setup", "Pico-Einrichtung abbrechen") :
        text("Select an adapter…", "Adapter auswählen …")) :
      text("Connect Pico (adult setup)", "Pico verbinden (mit Erwachsenen)"));
  }

  function arrayEvent(own, message) {
    if (usbSession !== own || !own.ready || document.hidden) return;
    const { board: device } = own;
    const modes = {
      locked: text("Locked", "Gesperrt"), game: text("Game", "Spiel"),
      shortcut: text("Shortcuts", "Shortcuts"),
    };
    copy(arrayIdentity, `${text("Station ID", "Stations-ID")} ${device.identity} · ${device.count} ${text("buttons", "Tasten")}`);
    const permission = device.permission === true ? text("Game allowed", "Spiel erlaubt") :
      device.permission === false ? text("Game disabled at the DIP switch", "Spiel am DIP gesperrt") :
      text("Checking permission", "Spielfreigabe wird geprüft");
    copy(arrayStatus, `${text("Connected", "Verbunden")} · ${modes[device.mode]} · ${permission}`);
    arrayGame.disabled = !!device.pending || device.permission !== true;
    arrayShortcut.disabled = arrayLocate.disabled = !!device.pending;
    const notes = {
      pending: text("Waiting for confirmation…", "Warte auf Bestätigung …"),
      denied: text("Station declined the request. Check the DIP or the LED profile.",
        "Station hat die Anfrage abgelehnt. Prüfe DIP-Schalter oder LED-Profil."),
      "not-confirmed": text("Station did not confirm the request.", "Station hat die Anfrage nicht bestätigt."),
      "mode-confirmed": text("Mode confirmed.", "Modus bestätigt."),
      located: text("Find signal confirmed.", "Blinksignal bestätigt."),
      "mode-deferred": text("Mode will change after the room closes.", "Moduswechsel nach dem Schließen des Raums."),
      button: `${text("Button pressed", "Taste gedrückt")}: ${message.button}`,
    };
    if (message.type === "ready") copy(arrayNote, "");
    else if (notes[message.type]) copy(arrayNote, notes[message.type]);
    usbControls();
  }

  function closeUsb() {
    const own = usbSession;
    usbSession = null;
    if (own?.board) void own.board.close();
    usbControls();
    if (canUsb) copy(usbStatus, text("On-screen controls ready.", "Bildschirmsteuerung bereit."));
  }

  function usbFailure(own, reason) {
    if (usbSession !== own) return;
    closeUsb();
    if (room || busy) retire(reason === "dip-abort" ?
      text("Game disabled at the DIP switch. Room ended.", "Spiel am DIP gesperrt. Raum beendet.") :
      text("Pico disconnected. Room ended.", "Pico getrennt. Raum beendet."));
    const message = reason === "unrecognized" ?
      text("Pico did not answer. Check the firmware and UART adapter, or use on-screen controls.",
        "Pico antwortet nicht. Prüfe Firmware und UART-Adapter oder nutze die Bildschirmsteuerung.") :
      reason === "no-port" ?
        text("No adapter selected. You can still use on-screen controls.",
          "Kein Adapter ausgewählt. Du kannst die Bildschirmsteuerung nutzen.") :
        text("Pico unavailable. Select again or use on-screen controls.",
          "Pico nicht verfügbar. Erneut wählen oder Bildschirmsteuerung nutzen.");
    copy(usbStatus, message);
  }

  function boardEvent(own, event) {
    if (usbSession !== own || !own.ready || own.finishing || document.hidden || !cue || cue.ticket !== event.ticket
        || event.id !== 1 || room?.station !== cue.station) return;
    if (event.type === "target") {
      cue.boardAck = true;
      copy(touch, text("Press the lit button", "Leuchtenden Taster drücken"));
      copy(element("prompt"), touch.textContent);
    } else if (event.type === "hit" && cue.boardAck) {
      submitPress(event.ms);
    } else if (event.type === "miss" && cue.boardAck) {
      pressed = true;
      copy(touch, text("Time is up", "Zeit abgelaufen"));
    }
  }

  async function chooseUsb(event) {
    if (!canUsb || !event.isTrusted || room || busy || document.hidden) return;
    if (usbSession) {
      if (usbSession.board) closeUsb();
      return;
    }
    const array = !!(arrayApi && protocol?.value === "array");
    const own = { ready: false, board: null, array };
    usbSession = own;
    usbControls();
    copy(usbStatus, text("Select the Pico's UART adapter…", "Wähle den UART-Adapter des Pico …"));
    try {
      const port = await navigator.serial.requestPort({ filters: usbApi.PORT_FILTERS });
      if (usbSession !== own || document.hidden) return;
      const Controller = array ? arrayApi.ArrayStations : usbApi.UsbStations;
      own.board = new Controller(port, (message) => {
        if (!array || ["target", "hit", "miss"].includes(message.type)) boardEvent(own, message);
        else arrayEvent(own, message);
        if (array && message.type === "mode-deferred" && room && usbSession === own) {
          own.pendingMode = true;
          copy(notice, text("Pico mode will change after the room closes.", "Pico-Moduswechsel nach dem Schließen des Raums."));
        }
      }, (status) => {
        if (usbSession !== own) return;
        if (status !== "ready") { usbFailure(own, status); return; }
        own.ready = true;
        usbControls();
        if (array) {
          arrayEvent(own, {type: "ready"});
          copy(usbStatus, text("Array connected. Select game mode to enter a room.",
            "Taster-Array verbunden. Wähle den Spielmodus, um einen Raum zu öffnen."));
        } else copy(usbStatus, text("Pico connected. Open or join a room.", "Pico verbunden. Raum öffnen oder beitreten."));
      });
      usbControls();
      copy(usbStatus, text("Waiting for the Pico to answer…", "Warte auf die Antwort des Pico …"));
      await own.board.open();
    } catch (error) {
      usbFailure(own, !own.board && error?.name === "NotFoundError" ? "no-port" : "lost");
    }
  }

  const copy = (target, value) => {
    if (target.textContent !== value) target.textContent = value;
  };
  const show = (target, value) => { target.hidden = !value; };
  const languageError = (code) => {
    const messages = {
      bad_request: ["Check the room code and try again.", "Prüfe den Raumcode und versuche es erneut."],
      unavailable: ["Room not found or already started.", "Raum nicht gefunden oder bereits gestartet."],
      room_full: ["All stations in this room are occupied.", "Alle Stationen in diesem Raum sind belegt."],
      room_limit: ["Close your other room or try again shortly.", "Schließe deinen anderen Raum oder versuche es gleich erneut."],
      already_joined: ["This browser is already a station in the room.", "Dieser Browser ist bereits eine Station im Raum."],
      try_later: ["Too many attempts. Please wait.", "Zu viele Versuche. Bitte warte kurz."],
      round_limit: ["This room has reached its round limit. Open a new one.", "Dieser Raum hat sein Rundenlimit erreicht. Öffne einen neuen Raum."],
      not_ready: ["Wait for a second station and try again.", "Warte auf eine zweite Station und versuche es erneut."],
      local_https_only: ["Open the local HTTPS address and sign in.", "Öffne die lokale HTTPS-Adresse und melde dich an."],
      room_gone: ["The room has ended. Open or join a new one.", "Der Raum ist beendet. Öffne einen neuen oder tritt erneut bei."],
      disconnected: ["Connection ended. Open or join a new room.", "Verbindung beendet. Öffne einen neuen Raum oder tritt erneut bei."],
    };
    return text(...(messages[code] || messages.disconnected));
  };

  async function post(action, data, stationToken, closing = false) {
    const abort = new AbortController();
    const deadline = window.setTimeout(() => abort.abort(), 3500);
    try {
      const response = await fetch(page.dataset.api, {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        redirect: "error",
        headers: {
          "Content-Type": "application/json", "X-CSRF-Token": page.dataset.csrf,
          "X-Reaction-Station": stationToken,
        },
        body: JSON.stringify({ action, ...data }),
        signal: abort.signal,
        keepalive: closing,
      });
      return await response.json();
    } finally {
      window.clearTimeout(deadline);
    }
  }

  function hideCue() {
    window.clearTimeout(cueTimer);
    if (cue && usbSession?.ready) usbSession.board.off();
    cue = null;
    pressed = false;
    touch.disabled = true;
    touch.dataset.active = "no";
    copy(element("prompt"), "");
  }

  function renderScore() {
    const key = JSON.stringify([room.rows, room.scores, room.turn, room.winner]);
    if (key === drawn) return;
    drawn = key;
    const groups = room.scores.length > 1 ? room.scores
      : (room.scores.length === 1 && room.turn === 2 ? [...room.scores, { rows: room.rows }] : [{ rows: room.rows }]);
    const items = [];
    for (const [index, { rows }] of groups.entries()) {
      for (const row of rows) {
        const line = document.createElement("li");
        const mark = row.hit ? text("Hit", "Treffer") : text("Missed", "Verpasst");
        const turn = room.mode === "duel" ? `${text("Turn", "Durchgang")} ${index + 1} · ` : "";
        line.textContent = `${turn}${text("Station", "Station")} ${row.id}: ${mark} · ${row.ms} ms`;
        items.push(line);
      }
    }
    times.replaceChildren(...items);
    const labels = room.scores.map((score, index) => {
      const turn = room.mode === "duel" ? `${text("Turn", "Durchgang")} ${index + 1}: ` : "";
      const rate = typeof score.rate === "number" ? `, ${score.rate}${text("/min", "/Min")}` : "";
      return `${turn}${score.hits} ${text("hits", "Treffer")}, ${score.misses} ${text("missed", "verpasst")}, ${score.total} ms${rate}`;
    });
    if (room.winner !== null) labels.push(room.winner === 0 ? text("Tie", "Gleichstand") :
      `${text("Winner: player", "Gewonnen: Spieler") } ${room.winner}`);
    copy(result, labels.join(" · ") || text("No completed rounds yet.", "Noch keine abgeschlossenen Runden."));
  }

  function render(feedback = "") {
    show(entry, !room);
    for (const name of ["active", "play", "board"]) show(element(name), room);
    if (!room) {
      hideCue();
      show(invite, false);
      qr.removeAttribute("src");
      show(qrWrap, false);
      for (const field of [stationLabel, peers, invite, targetLabel, touch, result]) copy(field, "");
      times.replaceChildren();
      copy(notice, feedback || text("No room is open on this browser.", "In diesem Browser ist kein Raum geöffnet."));
      return;
    }
    const host = room.role === "host";
    const lobby = room.phase === "lobby";
    copy(stationLabel, `${text("Your station:", "Deine Station:")} ${room.station}`);
    copy(peers, `${text("Connected stations:", "Verbundene Stationen:")} ${room.stations.join(", ")}`);
    show(invite, !!room.join_code);
    copy(invite, room.join_code ? `${text("Room code:", "Raumcode:")} ${room.join_code}` : "");
    if (room.join_code && page.dataset.qr) {
      qr.setAttribute("src", `${page.dataset.qr}?code=${encodeURIComponent(room.join_code)}`);
      show(qrWrap, true);
    } else {
      qr.removeAttribute("src");
      show(qrWrap, false);
    }
    show(element("controls"), host);
    const canStart = lobby || room.phase === "complete";
    mode.disabled = !canStart;
    kickoff.disabled = room.stations.length < 2;
    show(kickoff, canStart);
    copy(kickoff, lobby ? text("Start round", "Runde starten") : text("Start another round", "Weitere Runde starten"));
    show(next, room.phase === "change");
    copy(leave, host ? text("Stop room for everyone", "Raum für alle beenden") : text("Leave room", "Raum verlassen"));
    const target = room.target;
    copy(targetLabel, target ? `${text("Active station:", "Aktive Station:")} ${target.station}` :
      text("No active station", "Keine aktive Station"));
    const ownTarget = target && target.station === room.station;
    if (!ownTarget || (cue && target.ticket !== cue.ticket)) hideCue();
    if (!cue && ownTarget) {
      cue = { ...target, now: null };
      wake("ack", { ticket: target.ticket });
    }
    if (!cue || (cue.now === null && !cue.boardAck)) copy(touch, `${text("Wait:", "Warte:")} ${text("Station", "Station")} ${room.station}`);
    if (feedback) copy(notice, feedback);
    else if (lobby) copy(notice, text("Waiting in the room.", "Warten im Raum."));
    else if (room.phase === "change") copy(notice, text("Swap players. The host starts turn 2.", "Wechselt die Spieler. Der Host startet Durchgang 2."));
    else if (room.phase === "complete") copy(notice, text("Round complete!", "Runde geschafft!"));
    else if (room.mode === "duel") copy(notice, `${text("Turn", "Durchgang")} ${room.turn}`);
    else copy(notice, room.mode === "ordered" ? text("Sequence round", "Reihenfolge-Runde") :
      text("Practice round", "Übungsrunde"));
    if (!feedback && usbSession?.pendingMode) {
      copy(notice, text("Pico mode will change after the room closes.", "Pico-Moduswechsel nach dem Schließen des Raums."));
    }
    renderScore();
  }

  function arm(ticket, currentEpoch) {
    const pendingCue = cue;
    if (!pendingCue || pendingCue.ticket !== ticket) return;
    if (usbSession?.ready) {
      // The physical board is always station 1 on the wire. The signed-in browser remains
      // the assigned room station, and forwards the device's local interval unchanged.
      usbSession.board.arm({ ticket, id: 1, window: pendingCue.window });
      return;
    }
    const paint = () => window.requestAnimationFrame(() => {
      if (currentEpoch !== epoch || document.hidden || !cue || cue !== pendingCue) return;
      const cueText = `${text("Touch me", "Berühre mich")} · ${text("Key", "Taste")} ${room.station}`;
      copy(touch, cueText);
      copy(element("prompt"), cueText);
      touch.dataset.active = "yes";
      touch.disabled = false;
      pendingCue.now = performance.now();
      lastCueAt = pendingCue.now;
      if (pendingCue.window) {
        cueTimer = window.setTimeout(() => {
          if (cue === pendingCue) {
            touch.disabled = true;
            touch.dataset.active = "no";
            pressed = true;
            copy(touch, text("Time is up", "Zeit abgelaufen"));
          }
        }, pendingCue.window);
      }
    });
    const pause = lastCueAt + 650 - performance.now();
    if (pause > 0) cueTimer = window.setTimeout(paint, pause);
    else paint();
  }

  function retire(feedback = "", keepArray = false) {
    const previousToken = token;
    const action = room?.role === "host" ? "stop" : "leave";
    epoch++;
    token = "";
    room = null;
    queued = null;
    busy = false;
    drawn = null;
    hideCue();
    if (!keepArray) closeUsb();
    else usbControls();
    window.clearTimeout(pollTimer);
    render(feedback);
    if (previousToken) void post(action, {}, previousToken, true).catch(() => {
      // The server's short visibility/freshness lease expires regardless.
    });
  }

  async function send(action, data = {}) {
    if (document.hidden) return;
    const currentEpoch = epoch;
    const oldToken = token;
    busy = true;
    window.clearTimeout(pollTimer);
    try {
      const snapshot = await post(action, data, oldToken);
      if (currentEpoch !== epoch || document.hidden) {
        if (snapshot.token) void post("leave", {}, snapshot.token, true).catch(() => { /* short lease */ });
        return;
      }
      if (snapshot.error) {
        if (!oldToken && usbSession?.array) closeUsb();
        if (!oldToken || ["not_ready", "round_limit", "stale"].includes(snapshot.error)) {
          if (snapshot.error === "stale" && action === "ack") {
            retire(languageError("disconnected"));
            return;
          }
          render(snapshot.error === "stale" ? text("That target has passed.", "Dieses Ziel ist schon vorbei.") :
            languageError(snapshot.error));
        } else retire(languageError(snapshot.error));
        return;
      }
      if (snapshot.token) token = snapshot.token;
      if (!token || !snapshot.station) {
        retire(languageError("disconnected"));
        return;
      }
      room = snapshot;
      render();
      if (action === "ack") arm(data.ticket, currentEpoch);
      if (!oldToken) keyboard.focus({ preventScroll: true });
    } catch {
      if (currentEpoch === epoch) retire(languageError("disconnected"));
    } finally {
      if (currentEpoch === epoch) {
        busy = false;
        if (queued) {
          const [following, fields] = queued;
          queued = null;
          void send(following, fields);
        } else if (token && !document.hidden) {
          pollTimer = window.setTimeout(() => { void send("state"); }, tickMs);
        }
      }
    }
  }

  function wake(action, data = {}) {
    if (document.hidden || usbSession?.finishing) return;
    if (!busy) { void send(action, data); return; }
    // A valid action can follow an in-flight room refresh; don't issue two
    // simultaneous state-mutating requests or overwrite an enrolled session.
    if (token && !queued) queued = [action, data];
  }

  function submitPress(ms) {
    if (document.hidden || !cue || pressed || !Number.isInteger(ms) || ms < 0
        || (cue.window && ms >= cue.window) || ms > 120000) return;
    pressed = true;
    touch.disabled = true;
    touch.dataset.active = "no";
    copy(touch, text("Pressed. Wait for the next station.", "Gedrückt. Warte auf die nächste Station."));
    wake("press", { ticket: cue.ticket, ms });
  }

  function press() {
    if (usbSession || !cue || cue.now === null || touch.disabled) return;
    submitPress(elapsedMs(cue.now));
  }

  try {
    const shared = new URLSearchParams(window.location.search).get("code") || "";
    const code = shared.trim().toUpperCase();
    if (CODE_PATTERN.test(code)) element("code").value = code;
  } catch (_ignored) { /* prefill is best-effort; manual entry always works */ }

  if (canUsb) {
    usbButton.hidden = false;
    usbButton.addEventListener("click", chooseUsb);
    if (arrayApi && protocolWrap && arrayPanel) {
      protocolWrap.hidden = false;
      const control = (event, command) => {
        const own = usbSession;
        if (event.isTrusted && !document.hidden && own?.array && own.ready && !room && !busy) command(own.board);
      };
      arrayGame.addEventListener("click", event => control(event, device => device.setMode("game")));
      arrayShortcut.addEventListener("click", event => control(event, device => device.setMode("shortcut")));
      arrayLocate.addEventListener("click", event => control(event, device => device.locate()));
    }
    usbControls();
  } else if (usbStatus) {
    copy(usbStatus, text("A Pico needs a desktop browser with Web Serial and trusted HTTPS. You can play on-screen here.",
      "Ein Pico braucht einen Desktop-Browser mit Web Serial und vertrauenswürdigem HTTPS. Hier kannst du am Bildschirm spielen."));
  }
  async function enterRoom(action, data = {}) {
    const own = usbSession;
    if (!own?.array) { if (!own || own.ready) wake(action, data); return; }
    if (busy || own.acquiring || !own.ready || document.hidden || own.board.mode !== "game" ||
        own.board.permission !== true) return;
    own.acquiring = true;
    usbControls();
    const confirmed = await own.board.begin();
    if (usbSession !== own || document.hidden) return;
    own.acquiring = false;
    if (!confirmed) {
      closeUsb();
      copy(notice, text("Pico did not confirm game mode. Reconnect before entering.",
        "Der Pico hat den Spielbetrieb nicht bestätigt. Verbinde ihn erneut, bevor du den Raum betrittst."));
      return;
    }
    usbControls();
    wake(action, data);
  }

  hostButton.addEventListener("click", () => { void enterRoom("host"); });
  element("join").addEventListener("submit", (event) => {
    event.preventDefault();
    if (usbSession && (!usbSession.ready || usbSession.acquiring ||
        (usbSession.array && (usbSession.board.mode !== "game" || usbSession.board.permission !== true)))) return;
    const code = roomCode.value.trim().toUpperCase();
    if (!CODE_PATTERN.test(code)) {
      copy(notice, languageError("bad_request"));
      return;
    }
    roomCode.value = "";
    void enterRoom("join", { code });
  });
  kickoff.addEventListener("click", () => wake("start", { mode: mode.value }));
  next.addEventListener("click", () => wake("next"));
  leave.addEventListener("click", async () => {
    const feedback = text("Room closed on this browser.", "Raum in diesem Browser geschlossen.");
    const own = usbSession;
    if (!own?.array || !own.ready) { retire(feedback); return; }
    if (own.finishing) return;
    own.finishing = true;
    hideCue();
    const released = await own.board.finish();
    if (usbSession !== own) return;
    own.finishing = false;
    own.pendingMode = false;
    retire(feedback, released && !document.hidden);
  });
  touch.addEventListener("click", press);
  keyboard.addEventListener("keydown", (event) => {
    const focus = event.target === touch ? touch : keyboard;
    if (!room || keyStation(event, focus) !== room.station) return;
    event.preventDefault();
    press();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      if (token || busy) retire(languageError("disconnected"));
      else if (usbSession) closeUsb();
    }
  });
  window.addEventListener("pagehide", () => {
    if (token || busy) retire(languageError("disconnected"));
    else if (usbSession) closeUsb();
  });
}());
