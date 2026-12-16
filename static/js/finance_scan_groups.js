(() => {
  'use strict';
  function validBounds(bounds) {
    return Array.isArray(bounds) && bounds.length === 4
      && bounds.every(value => Number.isFinite(value) && value >= 0 && value <= 1)
      && bounds[0] < bounds[2] && bounds[1] < bounds[3];
  }

  function buildGroups(entries) {
    if (!Array.isArray(entries) || entries.length > 200) return null;
    const groups = [];
    const used = new Set();
    for (const lines of entries) {
      if (!Array.isArray(lines) || lines.length < 2 || lines.length > 50) return null;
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

  if (typeof module !== 'undefined') module.exports = {buildGroups};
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
  const groups = [];

  function activeLines() {
    return candidates.filter(({input}) => input.checked && !input.disabled);
  }

  function refresh() {
    const assigned = new Set(groups.flat());
    for (const candidate of candidates) candidate.input.disabled = assigned.has(candidate);
    const available = activeLines().length;
    selected.disabled = available < 2 || available > 50 || groups.length >= 200;
    undo.disabled = groups.length === 0;
    download.disabled = groups.length === 0;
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
