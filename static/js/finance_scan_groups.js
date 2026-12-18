(() => {
  'use strict';
  function validBounds(bounds) {
    return Array.isArray(bounds) && bounds.length === 4
      && bounds.every(value => Number.isFinite(value) && value >= 0 && value <= 1)
      && bounds[0] < bounds[2] && bounds[1] < bounds[3];
  }

  function buildGroups(entries) {
    if (!Array.isArray(entries) || entries.length > 40) return null;
    const groups = [];
    const used = new Set();
    for (const lines of entries) {
      if (!Array.isArray(lines) || lines.length < 2 || lines.length > 20) return null;
      const clean = [];
      for (const line of lines) {
        if (!validBounds(line)) return null;
        const key = line.join(',');
        if (used.has(key)) return null;
        used.add(key);
        clean.push([...line]);
      }
      clean.sort((a, b) => a[1] - b[1] || a[0] - b[0]);
      const bounds = [Math.min(...clean.map(r => r[0])), Math.min(...clean.map(r => r[1])),
        Math.max(...clean.map(r => r[2])), Math.max(...clean.map(r => r[3]))];
      groups.push({kind: 'booking_group', bounds, lines: clean});
    }
    return {version: 1, groups};
  }

  function buildStatement(values) {
    const input = values || {};
    const asValues = (value, count) => {
      const parts = (value || '').trim().split(/\s+/);
      if (parts.length !== count || !parts.every(part => /^\d{1,3}(?:[.,]\d{1,2})?$/.test(part))) return null;
      const coords = parts.map(part => Number(part.replace(',', '.')) / 100);
      return coords.every(coord => coord <= 1) ? coords : null;
    };
    const booking_band = asValues(input.booking_band, 2);
    const folio = asValues(input.folio, 4);
    if (!booking_band || booking_band[0] >= booking_band[1] || !validBounds(folio)) return null;
    const columns = {};
    for (const key of ['date', 'number', 'counterparty', 'counterparty_account', 'purpose', 'amount', 'debit', 'credit']) {
      if (!input[key]?.trim()) continue;
      const value = asValues(input[key], 2);
      if (!value || value[0] >= value[1]) return null;
      columns[key] = value;
    }
    if (!columns.date || (columns.amount ? columns.debit || columns.credit : !columns.debit || !columns.credit)) return null;
    const ordered = Object.values(columns).sort((a, b) => a[0] - b[0]);
    if (ordered.some((column, i) => i > 0 && ordered[i-1][1] > column[0])) return null;
    const statement = {booking_band, columns, folio};
    for (const key of ['opening', 'closing']) {
      if (!input[key]?.trim()) continue;
      const bounds = asValues(input[key], 4);
      if (!validBounds(bounds)) return null;
      statement[key] = bounds;
    }
    if (['folio', 'opening', 'closing'].some(key => statement[key]
        && !(statement[key][3] <= booking_band[0] || statement[key][1] >= booking_band[1]))) return null;
    return statement;
  }

  function buildLayout(entries, rawRegions, statement = null) {
    const data = buildGroups(entries);
    const allowed = new Set(['folio', 'identity', 'balance', 'booking_table']);
    if (!data || !Array.isArray(rawRegions) || rawRegions.length > 24) return null;
    const regions = [];
    for (const region of rawRegions) {
      if (!region || !allowed.has(region.kind) || !validBounds(region.bounds)) return null;
      regions.push({kind: region.kind, bounds: [...region.bounds]});
    }
    if (statement) return {version: 2, groups: data.groups, regions, statement};
    return regions.length || data.groups.length ? {...data, regions} : null;
  }

  if (typeof module !== 'undefined') module.exports = {buildGroups, buildLayout, buildStatement};
  if (typeof document === 'undefined') return;
  const editor = document.querySelector('[data-scan-group-editor]');
  if (!editor) return;
  const selected = editor.querySelector('[data-scan-merge]');
  const undo = editor.querySelector('[data-scan-undo]');
  const download = editor.querySelector('[data-scan-export]');
  const list = editor.querySelector('[data-scan-confirmed]');
  const overlay = document.querySelector('[data-scan-selected-overlay]');
  const width = Number(editor.dataset.imageWidth);
  const height = Number(editor.dataset.imageHeight);
  const candidates = [...editor.querySelectorAll('[data-scan-line]')].flatMap(input => {
    try {
      const bounds = JSON.parse(input.dataset.bounds);
      return validBounds(bounds) ? [{input, bounds}] : [];
    } catch (error) {
      return [];
    }
  });
  const regions = [...editor.querySelectorAll('[data-scan-layout-region]')].flatMap(node => {
    try {
      return [{kind: node.dataset.kind, bounds: JSON.parse(node.dataset.bounds)}];
    } catch (error) {
      return [];
    }
  });
  const form = editor.querySelector('[data-scan-save]');
  const save = form?.querySelector('[data-scan-save-button]');
  const groups = [];
  const statementMode = form?.querySelector('[data-statement-mode]');
  const fields = form ? [...form.querySelectorAll('[data-statement-field]')] : [];
  const statementHint = form?.querySelector('[data-statement-hint]');
  function currentLayout() {
    const statement = statementMode?.checked
      ? buildStatement(Object.fromEntries(fields.map(field => [field.dataset.statementField, field.value])))
      : null;
    if (statementHint) statementHint.hidden = !statementMode?.checked || Boolean(statement);
    if (statementMode?.checked && !statement) return null;
    return buildLayout(groups.map(group => group.map(line => line.bounds)), regions, statement);
  }
  const preview = document.getElementById('scan-page-preview');
  const matchStatus = document.querySelector('[data-scan-match-status]');
  const matchOverlays = [...document.querySelectorAll('[data-scan-match-overlay]')];
  for (const link of document.querySelectorAll('[data-scan-show-match]')) {
    link.addEventListener('click', event => {
      const match = matchOverlays.find(layer => layer.dataset.scanMatchOverlay === link.dataset.scanShowMatch);
      if (!match || !preview || !matchStatus) return;
      event.preventDefault();
      for (const layer of matchOverlays) layer.setAttribute('display', layer === match ? 'inline' : 'none');
      matchStatus.textContent = link.dataset.scanMatchDescription;
      preview.focus();
      preview.scrollIntoView({block: 'start'});
    });
  }

  function activeLines() {
    return candidates.filter(({input}) => input.checked && !input.disabled);
  }

  function refresh() {
    const assigned = new Set(groups.flat());
    for (const candidate of candidates) candidate.input.disabled = assigned.has(candidate);
    const available = activeLines().length;
    selected.disabled = available < 2 || available > 20 || groups.length >= 40;
    undo.disabled = groups.length === 0;
    download.disabled = groups.length === 0;
    if (save && form) {
      const existing = Boolean(form.elements.folder_id.value);
      const create = Boolean(form.elements.new_folder.value.trim());
      save.disabled = existing === create || !currentLayout();
    }
    list.replaceChildren();
    overlay.replaceChildren();
    groups.forEach((lines, index) => {
      const entry = document.createElement('li');
      entry.textContent = editor.dataset.groupLabel + ' ' + (index + 1) + ': '
        + lines.length + ' ' + editor.dataset.linesLabel;
      list.append(entry);
      if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) return;
      for (const {bounds: [x1, y1, x2, y2]} of lines) {
        const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
        rect.setAttribute('x', String(x1 * width));
        rect.setAttribute('y', String(y1 * height));
        rect.setAttribute('width', String((x2 - x1) * width));
        rect.setAttribute('height', String((y2 - y1) * height));
        rect.setAttribute('fill', '#5a348b');
        rect.setAttribute('fill-opacity', '0.2');
        rect.setAttribute('stroke', '#5a348b');
        rect.setAttribute('stroke-width', '3');
        overlay.append(rect);
      }
    });
  }

  selected.addEventListener('click', () => {
    const lines = activeLines();
    if (!buildGroups([...groups, lines].map(group => group.map(line => line.bounds)))) return;
    for (const {input} of lines) input.checked = false;
    groups.push(lines);
    refresh();
  });
  undo.addEventListener('click', () => {groups.pop(); refresh();});
  editor.addEventListener('change', refresh);
  form?.elements.new_folder.addEventListener('input', refresh);
  fields.forEach(field => field.addEventListener('input', refresh));
  form?.addEventListener('submit', event => {
    const payload = currentLayout();
    if (!save || save.disabled || !payload) {
      event.preventDefault();
      return;
    }
    const option = form.elements.folder_id.selectedOptions[0];
    form.elements.expected_version.value = option?.dataset.version || '0';
    form.elements.layout.value = JSON.stringify(payload);
    save.disabled = true;
  });
  download.addEventListener('click', () => {
    const payload = buildGroups(groups.map(group => group.map(line => line.bounds)));
    if (!payload || !payload.groups.length) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], {type: 'application/json'}));
    const a = document.createElement('a');
    a.href = url;
    a.download = 'kontoauszug-bereichsgruppen.json';
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  refresh();
})();
