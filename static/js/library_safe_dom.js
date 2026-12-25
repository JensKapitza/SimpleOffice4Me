(() => {
  'use strict';

  const tx = (de, en) => window.SimpleOfficeI18n?.text(de, en)
    ?? (document.documentElement?.lang === 'en' ? en : de);

  const sameOriginHttpUrl = value => {
    try {
      const raw = String(value ?? '').trim();
      if (!raw) return null;
      const url = new URL(raw, window.location.href);
      if (!['http:', 'https:'].includes(url.protocol) || url.origin !== window.location.origin) return null;
      return url.href;
    } catch (_) {
      return null;
    }
  };

  const element = (tag, options = {}) => {
    const node = document.createElement(tag);
    if (options.className) node.className = options.className;
    if (options.text !== undefined) node.textContent = String(options.text ?? '');
    return node;
  };

  const alertNode = (message, className = 'alert alert-warning py-2') =>
    element('div', {className, text: message});

  const renderFindRows = (target, rows) => {
    target.replaceChildren();
    for (const row of Array.isArray(rows) ? rows : []) {
      const href = sameOriginHttpUrl(row?.detail_url);
      if (!href) continue;
      const link = element('a', {className: 'list-group-item list-group-item-action'});
      link.href = href;
      link.append(element('strong', {text: `#${row?.display_id ?? ''} ${row?.name ?? ''}`}));
      link.append(element('div', {text: `${tx('Standort:', 'Location:')} ${row?.location_path || tx('nicht zugeordnet', 'not assigned')}${row?.location_code ? ` · ${row.location_code}` : ''}`}));
      target.append(link);
    }
  };

  const renderAssignedBook = (status, history, data) => {
    status.replaceChildren(alertNode(`#${data?.display_id ?? ''} ${data?.name ?? ''} → ${data?.location_path ?? ''}`, 'alert alert-success py-2 mb-1'));
    const href = sameOriginHttpUrl(data?.detail_url);
    if (!href) return;
    const link = element('a', {className: 'list-group-item list-group-item-action py-2'});
    link.href = href;
    link.append(document.createTextNode(`✓ #${data?.display_id ?? ''} ${data?.name ?? ''} `));
    link.append(element('span', {className: 'float-end small', text: data?.location?.code ?? ''}));
    history.prepend(link);
  };

  const renderCaptureLink = (status, data) => {
    const box = element('div', {className: 'alert alert-warning py-2'});
    box.append(document.createTextNode(tx('Noch nicht im Inventar. ', 'Not yet in inventory. ')));
    const href = sameOriginHttpUrl(data?.capture_url);
    if (href) {
      const link = element('a', {className: 'alert-link', text: tx('Jetzt Buch erfassen und danach hier weitermachen', 'Capture the book now and continue here afterwards')});
      link.href = href;
      box.append(link, document.createTextNode('.'));
    } else {
      box.append(document.createTextNode(tx('Erfassungslink wurde aus Sicherheitsgründen verworfen.', 'The capture link was rejected for safety reasons.')));
    }
    status.replaceChildren(box);
  };

  const renderCopyChoice = (status, pending, onChoose, onCancel, focus = false) => {
    const box = element('div', {className: 'alert alert-warning py-2'});
    box.setAttribute('role', 'group');
    box.setAttribute('aria-label', tx('Offene Exemplarwahl', 'Pending copy choice'));
    const heading = element('strong', {className: 'd-block',
      text: tx('Offen: ', 'Pending: ') + pending.code + ' · ' + pending.time});
    heading.tabIndex = -1;
    box.append(heading);
    const message = pending.stale
      ? tx('Sitzung oder Ziel hat sich geändert. Prüfe den bisherigen Sitzungsverlauf; keine erneute Zuordnung hier.',
           'The session or destination changed. Check the previous session history; do not reassign here.')
      : pending.uncertain
        ? tx('Antwort unklar. Nur dieselbe Auswahl bewusst erneut versuchen.', 'Response unknown. Explicitly retry only the same choice.')
        : pending.error;
    box.append(element('p', {className: 'small mb-2', text: message}));
    const choices = Array.isArray(pending.choices) ? pending.choices : [];
    if (!pending.stale) {
      for (const row of choices) {
        const id = String(row?.object_id ?? '');
        if (!/^[0-9a-f-]{36}$/i.test(id) || (pending.chosen && id !== pending.chosen)) continue;
        const button = element('button', {className: 'btn btn-outline-primary d-block text-start mb-2',
          text: '#' + (row.display_id ?? '') + ' ' + (row.name ?? '') + ' · '
            + (row.location || tx('Lagerort nicht bekannt', 'Location unknown'))
            + (pending.uncertain ? ' · ' + tx('Dieselbe Auswahl erneut versuchen', 'Retry same choice') : '')});
        button.type = 'button';
        button.disabled = Boolean(pending.busy);
        button.addEventListener('click', () => onChoose(id));
        box.append(button);
      }
    }
    if (!pending.chosen || pending.stale) {
      const cancel = element('button', {className: 'btn btn-outline-secondary',
        text: pending.stale ? tx('Offene Karte schließen', 'Close pending entry') : tx('Auswahl abbrechen', 'Cancel choice')});
      cancel.type = 'button';
      cancel.disabled = Boolean(pending.busy);
      cancel.addEventListener('click', onCancel);
      box.append(cancel);
    }
    status.replaceChildren(box);
    if (focus) heading.focus({preventScroll: true});
  };

  const renderPrinters = (box, printers, onSelect) => {
    box.replaceChildren();
    for (const row of Array.isArray(printers) ? printers : []) {
      const uri = String(row?.uri ?? '');
      const button = element('button', {
        className: 'btn btn-sm btn-outline-secondary me-1 mb-1 printer-choice',
        text: `${row?.name ?? ''} · ${row?.kind ?? ''}`,
      });
      button.type = 'button';
      button.addEventListener('click', () => onSelect(uri));
      box.append(button);
    }
  };

  window.SimpleOfficeLibrarySafeDom = Object.freeze({
    alertNode,
    renderAssignedBook,
    renderCaptureLink,
    renderCopyChoice,
    renderFindRows,
    renderPrinters,
    sameOriginHttpUrl,
  });
})();
