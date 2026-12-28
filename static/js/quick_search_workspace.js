/* Live quick-search workspace: debounced search, keyboard navigation, preview
   pane, recents and favorites. Progressive enhancement: without JavaScript
   the form submits to the server-rendered result list. All labels are set
   through textContent; markup strings are never assigned. */
(() => {
  'use strict';
  const root = document.querySelector('[data-quick-workspace]');
  if (!root) return;
  const input = document.getElementById('quick-search-query');
  const list = root.querySelector('[data-quick-list]');
  const countBadge = root.querySelector('[data-quick-count]');
  const filtersBar = root.querySelector('[data-quick-filters]');
  const emptyFilter = root.querySelector('[data-quick-empty-filter]');
  const emptyState = root.querySelector('[data-quick-empty]');
  const feedback = document.getElementById('quick-search-copy-feedback');
  const preview = root.querySelector('[data-quick-preview]');
  if (!input || !list) return;
  const api = root.dataset.quickApi;
  const previewApi = root.dataset.quickPreview;
  const german = (root.dataset.quickLang || 'de') !== 'en';
  const text = (de, en) => (german ? de : en);
  const KIND_LABELS = {
    all: ['Alle', 'All'], case: ['Akte', 'Case'], document: ['Dokument', 'Document'], appointment: ['Termin', 'Appointment'],
    task: ['Aufgabe', 'Task'], chat: ['Chat', 'Chat'], contact: ['Kontakt', 'Contact'],
    project: ['Projekt', 'Project'], object: ['Objekt', 'Object'], invoice: ['Rechnung', 'Invoice'],
    link: ['Link', 'Link'],
  };
  const kindLabel = kind => (KIND_LABELS[kind] || [kind, kind])[german ? 0 : 1];

  const collectionApi = root.dataset.quickCollection;
  const collectionScope = root.dataset.quickCollectionScope || '';
  const collectionKey = 'quicksearch.collection.v2';
  const eligibleKinds = new Set(['document', 'appointment', 'task', 'chat', 'contact', 'project', 'object', 'link']);
  const scopeValid = /^[0-9a-f]{64}$/.test(collectionScope) && Boolean(collectionApi);
  // Never read or migrate origin-wide metadata written by older clients.
  try { window.localStorage.removeItem('quicksearch.recent.v1'); } catch {}
  try { window.localStorage.removeItem('quicksearch.fav.v1'); } catch {}

  function collectionRef(match) {
    if (!match || !eligibleKinds.has(match.kind)) return null;
    let ref = typeof match.ref === 'string' || typeof match.ref === 'number' ? String(match.ref) : '';
    // A chat message hit belongs to the currently readable room, not a stored snippet.
    if (match.kind === 'chat') ref = ref.split('/', 1)[0];
    const valid = match.kind === 'link' ? /^[A-Za-z0-9_-]{1,64}$/.test(ref)
      : /^(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/i.test(ref);
    return valid ? {kind: match.kind, ref} : null;
  }
  const refKey = item => item.kind + ':' + item.ref;
  function boundedRefs(values, maximum) {
    const found = new Set();
    return (Array.isArray(values) ? values : []).slice(0, maximum).map(collectionRef).filter(ref => {
      if (!ref || found.has(refKey(ref))) return false;
      found.add(refKey(ref));
      return true;
    });
  }
  function emptyCollections() { return {scope: collectionScope, recents: [], favorites: []}; }
  function loadCollections() {
    try {
      const previous = JSON.parse(window.sessionStorage.getItem(collectionKey) || 'null');
      if (!scopeValid || previous?.scope !== collectionScope) {
        window.sessionStorage.removeItem(collectionKey);
        return emptyCollections();
      }
      return {scope: collectionScope, recents: boundedRefs(previous.recents, 8), favorites: boundedRefs(previous.favorites, 20)};
    } catch {
      try { window.sessionStorage.removeItem(collectionKey); } catch {}
      return emptyCollections();
    }
  }
  const collections = loadCollections();
  function saveCollections() {
    if (!scopeValid) return;
    try {
      // An old restored document must not overwrite the new login's references.
      const current = JSON.parse(window.sessionStorage.getItem(collectionKey) || 'null');
      if (current && current.scope !== collectionScope) return;
      window.sessionStorage.setItem(collectionKey, JSON.stringify(collections));
    } catch {}
  }
  // Also strip unexpected/legacy fields from any same-scope reference envelope.
  saveCollections();

  function el(tag, attrs, label) {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(attrs || {})) {
      if (name === 'text') node.textContent = value;
      else if (value !== null && value !== undefined) node.setAttribute(name, value);
    }
    if (label !== undefined) node.textContent = label;
    return node;
  }

  function isFavorite(key) { return collections.favorites.some(item => refKey(item) === key); }
  function toggleFavorite(match) {
    const ref = collectionRef(match);
    if (!scopeValid || !ref) return;
    const key = refKey(ref);
    const items = collections.favorites.filter(item => refKey(item) !== key);
    if (!isFavorite(key)) items.unshift(ref);
    collections.favorites = items.slice(0, 20);
    saveCollections();
    renderCollections();
    list.querySelectorAll('[data-quick-fav]').forEach(button => {
      const active = isFavorite(button.dataset.quickFav);
      button.textContent = active ? '★' : '☆';
      button.setAttribute('aria-pressed', String(active));
    });
  }
  function recordRecent(match) {
    const ref = collectionRef(match);
    if (!scopeValid || !ref) return;
    collections.recents = [ref, ...collections.recents.filter(item => refKey(item) !== refKey(ref))].slice(0, 8);
    saveCollections();
  }

  function copyText(value, okMessage) {
    if (!navigator.clipboard || typeof navigator.clipboard.writeText !== 'function') return;
    navigator.clipboard.writeText(value || '').then(() => {
      if (feedback) feedback.textContent = okMessage;
    }).catch(() => {
      if (feedback) feedback.textContent = text('Kopieren fehlgeschlagen.', 'Copy failed.');
    });
  }
  function absoluteUrl(url) {
    try { return new URL(url, window.location.origin).toString(); }
    catch { return url; }
  }

  function card(match) {
    const article = el('article', {
      class: 'card shadow-sm', 'data-quick-match': match.kind,
      'data-quick-ref': match.ref || '', role: 'option', 'aria-selected': 'false', tabindex: '-1',
    });
    const body = el('div', {class: 'card-body p-2 p-sm-3 d-flex flex-wrap align-items-center justify-content-between gap-2'});
    const main = el('div', {class: 'min-w-0 flex-grow-1', style: 'min-width: 0'});
    main.append(el('span', {class: 'badge text-bg-light border mb-1'}, kindLabel(match.kind)));
    const link = el('a', {class: 'd-block fw-semibold text-break', 'data-quick-open': '', href: match.url}, match.label);
    link.addEventListener('click', () => recordRecent(match));
    main.append(link);
    if (match.detail) main.append(el('small', {class: 'd-block text-secondary text-break'}, match.detail));
    const actions = el('div', {class: 'd-flex gap-2 flex-shrink-0 quick-card-actions'});
    const collection = collectionRef(match);
    const favoriteKey = collection ? refKey(collection) : '';
    const fav = el('button', {
      type: 'button', class: 'btn btn-sm btn-outline-secondary', 'data-quick-fav': favoriteKey,
      'aria-pressed': String(isFavorite(favoriteKey)),
      'aria-label': text('Favorit umschalten', 'Toggle favorite'),
    }, isFavorite(favoriteKey) ? '★' : '☆');
    fav.addEventListener('click', event => { event.stopPropagation(); toggleFavorite(match); });
    const copyName = el('button', {
      type: 'button', class: 'btn btn-sm btn-outline-secondary',
      'aria-label': `${text('Bezeichnung kopieren: ', 'Copy name: ')}${match.label}`,
    }, text('Kopieren', 'Copy'));
    copyName.addEventListener('click', event => {
      event.stopPropagation();
      copyText(match.label, text('Bezeichnung kopiert.', 'Name copied.'));
    });
    const copyLink = el('button', {
      type: 'button', class: 'btn btn-sm btn-outline-secondary',
      'aria-label': `${text('Link kopieren: ', 'Copy link: ')}${match.label}`,
    }, text('Link', 'Link'));
    copyLink.addEventListener('click', event => {
      event.stopPropagation();
      copyText(absoluteUrl(match.url), text('Link kopiert.', 'Link copied.'));
    });
    const see = el('button', {
      type: 'button', class: 'btn btn-sm btn-outline-secondary', 'data-quick-preview-open': '',
      'aria-label': `${text('Vorschau: ', 'Preview: ')}${match.label}`,
    }, text('Vorschau', 'Preview'));
    see.addEventListener('click', event => { event.stopPropagation(); openPreview(match); });
    const open = el('a', {class: 'btn btn-sm btn-outline-primary', 'data-quick-open': '', href: match.url}, text('Öffnen', 'Open'));
    open.addEventListener('click', () => recordRecent(match));
    if (scopeValid && collection) actions.append(fav);
    actions.append(copyName, copyLink, see, open);
    body.append(main, actions);
    article.append(body);
    article.addEventListener('click', event => {
      if (event.target.closest('a,button')) return;
      openPreview(match);
    });
    return article;
  }

  function currentFilter() {
    const active = root.querySelector('[data-quick-filter][aria-pressed="true"]');
    return active ? active.dataset.quickFilter : 'all';
  }
  function applyFilter(kind) {
    let visible = 0;
    list.querySelectorAll('[data-quick-match]').forEach(row => {
      row.hidden = kind !== 'all' && row.dataset.quickMatch !== kind;
      if (!row.hidden) visible += 1;
    });
    if (emptyFilter) emptyFilter.hidden = visible > 0;
    return visible;
  }
  function updateCounts() {
    const rows = Array.from(list.querySelectorAll('[data-quick-match]'));
    root.querySelectorAll('[data-quick-filter]').forEach(button => {
      const kind = button.dataset.quickFilter;
      const count = kind === 'all' ? rows.length : rows.filter(row => row.dataset.quickMatch === kind).length;
      const badge = button.querySelector('[data-quick-filter-count]');
      if (badge) badge.textContent = String(count);
      button.hidden = count === 0;
    });
    if (countBadge) countBadge.textContent = String(rows.length);
    if (filtersBar) filtersBar.hidden = rows.length === 0;
  }

  function visibleCards() {
    return Array.from(list.querySelectorAll('[data-quick-match]:not([hidden])'));
  }
  function setActive(card) {
    list.querySelectorAll('[data-quick-match].quick-card-active').forEach(node => {
      node.classList.remove('quick-card-active');
      node.setAttribute('aria-selected', 'false');
    });
    if (card) {
      card.classList.add('quick-card-active');
      card.setAttribute('aria-selected', 'true');
      card.scrollIntoView({block: 'nearest'});
    }
  }

  let previewRequest = null;
  const previewRows = preview?.querySelector('[data-quick-preview-rows]');
  const previewActions = preview?.querySelector('[data-quick-preview-actions]');
  const previewFeedback = preview?.querySelector('[data-quick-preview-feedback]');
  const previewManual = preview?.querySelector('[data-quick-preview-manual]');

  function resetPreviewContent() {
    previewRows.replaceChildren();
    previewActions.replaceChildren();
    previewFeedback.textContent = '';
    previewManual.hidden = true;
    previewManual.value = '';
  }

  async function copyPreview(value, request) {
    if (request !== previewRequest) return;
    let copied = false;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(value);
        copied = true;
      }
    } catch {
      // Clipboard access can be unavailable on HTTP LAN installs or denied by the browser.
    }
    if (request !== previewRequest) return;
    if (copied) {
      previewManual.hidden = true;
      previewManual.value = '';
      previewFeedback.textContent = text('Vorschau kopiert.', 'Preview copied.');
    } else {
      previewManual.value = value;
      previewManual.hidden = false;
      previewFeedback.textContent = text(
        'Automatisches Kopieren nicht verfügbar. Du kannst den Text im Feld markieren und kopieren.',
        'Automatic copying is unavailable. You can select and copy the text in the field.');
      previewManual.focus();
      previewManual.select();
    }
  }

  function localReaderUrl(value) {
    if (typeof value !== 'string' || !value.startsWith('/') || value.startsWith('//')) return null;
    try {
      const url = new URL(value, window.location.origin);
      return url.origin === window.location.origin && !url.username && !url.password && !url.search && !url.hash
        ? url.href : null;
    } catch {
      return null;
    }
  }

  function appendDesktopReveal(match, request) {
    const bridge = window.simpleOfficeDesktop;
    const id = match.ref;
    if (match.kind !== 'document' || typeof id !== 'string'
        || !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(id)
        || bridge?.desktop !== true || typeof bridge.revealDocument !== 'function') return;
    const button = el('button', {type: 'button', class: 'btn btn-outline-secondary'},
      text('Im Dateimanager anzeigen', 'Show in file manager'));
    button.addEventListener('click', async () => {
      if (request !== previewRequest || button.disabled) return;
      button.disabled = true;
      previewFeedback.textContent = '';
      try {
        await bridge.revealDocument(id);
      } catch {
        if (request === previewRequest) {
          previewFeedback.textContent = text(
            'Datei ist hier nicht lokal verfügbar.', 'File is not available locally here.');
        }
      } finally {
        if (request === previewRequest) button.disabled = false;
      }
    });
    previewActions.append(button);
  }

  async function openPreview(match) {
    if (!preview) return;
    if (previewRequest) previewRequest.abort();
    const request = new AbortController();
    previewRequest = request;
    preview.hidden = false;
    preview.querySelector('[data-quick-preview-title]').textContent = match.label;
    preview.querySelector('[data-quick-preview-kind]').textContent = kindLabel(match.kind);
    resetPreviewContent();
    previewRows.append(el('p', {class: 'text-secondary'}, text('Wird geladen …', 'Loading …')));
    try {
      const params = new URLSearchParams({kind: match.kind, id: match.ref || ''});
      const response = await fetch(`${previewApi}?${params.toString()}`, {
        headers: {Accept: 'application/json'}, cache: 'no-store', signal: request.signal,
      });
      if (!response.ok) throw new Error(`preview ${response.status}`);
      const data = await response.json();
      if (request !== previewRequest) return;
      previewRows.replaceChildren();
      const fields = (data.rows || []).filter(([, value]) => value);
      fields.forEach(([label, value]) => {
        previewRows.append(el('dt', {class: 'col-sm-4'}, label));
        previewRows.append(el('dd', {class: 'col-sm-8 text-break'}, String(value)));
      });
      const open = el('a', {class: 'btn btn-primary', href: data.url || match.url}, text('Öffnen', 'Open'));
      open.addEventListener('click', () => recordRecent(match));
      const copyLink = el('button', {type: 'button', class: 'btn btn-outline-secondary'}, text('Link kopieren', 'Copy link'));
      copyLink.addEventListener('click', () => copyText(absoluteUrl(data.url || match.url), text('Link kopiert.', 'Link copied.')));
      previewActions.append(open);
      const readerUrl = match.kind === 'document' && localReaderUrl(data.reader_url);
      if (readerUrl) {
        const reader = el('a', {class: 'btn btn-outline-primary', href: readerUrl},
          text('Im Reader öffnen', 'Open in Reader'));
        reader.addEventListener('click', () => recordRecent(match));
        previewActions.append(reader);
      }
      appendDesktopReveal(match, request);
      previewActions.append(copyLink);
      if (fields.length) {
        const copy = el('button', {type: 'button', class: 'btn btn-outline-secondary'},
          text('Vorschau kopieren', 'Copy preview'));
        const value = [match.label, ...fields.map(([label, entry]) => `${label}: ${entry}`)].join('\n');
        copy.addEventListener('click', () => copyPreview(value, request));
        previewActions.append(copy);
      }
    } catch {
      if (request !== previewRequest) return;
      previewRows.replaceChildren();
      previewRows.append(el('p', {class: 'alert alert-warning mb-0'}, text('Vorschau nicht verfügbar.', 'Preview unavailable.')));
    }
  }
  function closePreview() {
    if (!preview) return;
    if (previewRequest) previewRequest.abort();
    previewRequest = null;
    preview.hidden = true;
    resetPreviewContent();
  }

  function renderCollection(container, items, emptyText) {
    const section = container.closest('section');
    container.replaceChildren();
    if (!items.length) {
      if (section) section.hidden = true;
      return;
    }
    if (section) section.hidden = false;
    items.forEach(item => {
      const link = el('a', {class: 'list-group-item list-group-item-action d-flex justify-content-between align-items-center gap-2', href: item.url});
      link.append(el('span', {class: 'text-break'}, item.label));
      link.append(el('span', {class: 'badge text-bg-light border'}, kindLabel(item.kind)));
      link.addEventListener('click', () => recordRecent(item));
      container.append(link);
    });
    if (emptyText && !items.length && feedback) feedback.textContent = emptyText;
  }
  let collectionRequest = null;
  let collectionGeneration = 0;
  function clearCollections() {
    collectionGeneration += 1;
    collectionRequest?.abort();
    collectionRequest = null;
    for (const selector of ['[data-quick-recents-list]', '[data-quick-favorites-list]']) {
      const container = root.querySelector(selector);
      if (container) renderCollection(container, []);
    }
  }
  function safeCollectionItem(item, expected) {
    const ref = collectionRef(item);
    if (!ref || !expected.has(refKey(ref)) || typeof item.label !== 'string' || !item.label.trim()
        || item.label.length > 1024 || typeof item.url !== 'string' || /[\\\u0000-\u001f]/.test(item.url)) return null;
    try {
      const url = new URL(item.url, window.location.origin);
      if (url.username || url.password) return null;
      if (ref.kind === 'link') {
        if (!['http:', 'https:'].includes(url.protocol)) return null;
      } else if (!item.url.startsWith('/') || item.url.startsWith('//') || url.origin !== window.location.origin) return null;
      return {...ref, label: item.label, url: item.url};
    } catch { return null; }
  }
  async function renderCollections() {
    clearCollections();
    if (!scopeValid || input.value.trim().length >= 2 || document.hidden) return;
    const refs = new Set([...collections.recents, ...collections.favorites].map(refKey));
    if (!refs.size) return;
    const generation = collectionGeneration;
    const request = new AbortController();
    collectionRequest = request;
    try {
      const params = new URLSearchParams();
      refs.forEach(ref => params.append('entry', ref));
      const response = await fetch(`${collectionApi}?${params.toString()}`, {
        headers: {Accept: 'application/json', 'X-Quick-Search-Scope': collectionScope},
        credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal: request.signal,
      });
      if (!response.ok) return;
      const data = await response.json();
      if (generation !== collectionGeneration || request !== collectionRequest || data.scope !== collectionScope
          || input.value.trim().length >= 2 || document.hidden || !Array.isArray(data.items)) return;
      const verified = new Map();
      for (const row of data.items.slice(0, 28)) {
        const item = safeCollectionItem(row, refs);
        if (item) verified.set(refKey(item), item);
      }
      for (const [selector, saved] of [['[data-quick-recents-list]', collections.recents],
                                      ['[data-quick-favorites-list]', collections.favorites]]) {
        const container = root.querySelector(selector);
        if (container) renderCollection(container, saved.map(ref => verified.get(refKey(ref))).filter(Boolean));
      }
    } catch {
      // No previously cached label or URL is rendered on a failed read.
    }
  }
  window.addEventListener?.('pagehide', clearCollections);
  window.addEventListener?.('pageshow', renderCollections);
  window.addEventListener?.('focus', renderCollections);
  document.addEventListener?.('visibilitychange', () => {
    if (document.hidden) clearCollections(); else renderCollections();
  });

  let requestId = 0;
  let controller = null;
  async function liveSearch(query) {
    const run = ++requestId;
    if (controller) controller.abort();
    controller = new AbortController();
    try {
      const params = new URLSearchParams({q: query});
      const response = await fetch(`${api}?${params.toString()}`, {
        headers: {Accept: 'application/json'}, cache: 'no-store', signal: controller.signal,
      });
      if (!response.ok) throw new Error(`search ${response.status}`);
      const data = await response.json();
      if (run !== requestId) return;
      list.replaceChildren();
      (data.matches || []).forEach(match => list.append(card(match)));
      list.hidden = false;
      if (emptyState) emptyState.hidden = (data.matches || []).length > 0;
      updateCounts();
      const visible = applyFilter(currentFilter());
      setActive(null);
      closePreview();
      if (feedback) feedback.textContent = text(
        `${visible} Treffer.`, `${visible} result${visible === 1 ? '' : 's'}.`);
    } catch (error) {
      if (error && error.name === 'AbortError') return;
      if (run !== requestId) return;
      if (feedback) feedback.textContent = text('Suche fehlgeschlagen.', 'Search failed.');
    }
  }

  let timer = 0;
  input.addEventListener('input', () => {
    window.clearTimeout(timer);
    requestId += 1;
    if (controller) controller.abort();
    setActive(null);
    closePreview();
    renderCollections();
    const query = input.value.trim();
    // An edited query invalidates its previous results, including server-rendered rows.
    list.replaceChildren();
    list.hidden = query.length < 2;
    if (emptyState) emptyState.hidden = true;
    if (emptyFilter) emptyFilter.hidden = true;
    root.querySelectorAll('[data-quick-filter]').forEach(button => {
      const selected = button.dataset.quickFilter === 'all';
      button.setAttribute('aria-pressed', String(selected));
      button.classList.toggle('btn-primary', selected);
      button.classList.toggle('btn-outline-secondary', !selected);
    });
    updateCounts();
    if (feedback) feedback.textContent = '';
    if (query.length < 2) return;
    timer = window.setTimeout(() => { liveSearch(query); }, 250);
  });

  root.querySelectorAll('[data-quick-filter]').forEach(button => button.addEventListener('click', () => {
    applyFilter(button.dataset.quickFilter);
    setActive(null);
  }));
  root.querySelector('[data-quick-preview-close]').addEventListener('click', closePreview);
  list.addEventListener('click', event => {
    const open = event.target.closest('[data-quick-open]');
    if (open) {
      const article = open.closest('[data-quick-match]');
      if (article) {
        recordRecent({kind: article.dataset.quickMatch, ref: article.dataset.quickRef || ''});
      }
    }
  });

  input.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      if (preview && !preview.hidden) { closePreview(); return; }
      input.value = '';
      input.dispatchEvent(new Event('input'));
      return;
    }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp' && event.key !== 'Enter') return;
    const cards = visibleCards();
    if (!cards.length) {
      if (event.key === 'Enter' && input.value.trim().length < 2 && !event.isComposing) event.preventDefault();
      return;
    }
    const active = list.querySelector('[data-quick-match].quick-card-active');
    const position = active ? cards.indexOf(active) : -1;
    // Without an explicit selection the server decides: unique jump or list.
    if (event.key === 'Enter' && position < 0) return;
    event.preventDefault();
    if (event.key === 'Enter') {
      const target = active;
      const link = target.querySelector('a[data-quick-open]');
      if (link) link.click();
      return;
    }
    const next = event.key === 'ArrowDown'
      ? cards[Math.min(cards.length - 1, position + 1)]
      : cards[Math.max(0, position < 0 ? cards.length - 1 : position - 1)];
    setActive(next || null);
  });

  // Enhance the authorized server-rendered rows in place. Do not fetch or
  // replace them on entry: an existing link may already have keyboard focus.
  if (preview) list.querySelectorAll('[data-quick-match]').forEach(row => {
    const button = row.querySelector('[data-quick-preview-open]');
    const link = row.querySelector('a[data-quick-open]');
    if (!button || !link || !row.dataset.quickRef) return;
    const match = {kind: row.dataset.quickMatch, ref: row.dataset.quickRef,
      label: link.textContent, url: link.getAttribute('href')};
    button.addEventListener('click', event => { event.stopPropagation(); openPreview(match); });
    button.hidden = false;
  });
  renderCollections();
})();
