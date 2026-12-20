/* Local file picker for the CVB1 bundle helper; downloads require a click. */
(() => {
  'use strict';
  const input = document.querySelector('#canvas-input'), results = document.querySelector('#canvas-results');
  const status = document.querySelector('#canvas-state'), maxBytes = 16 * 1024 * 1024 + 128 * 1024;
  const en = document.documentElement?.lang === 'en';
  let urls = [], revision = 0;
  function clear() {
    results.replaceChildren();
    for (const url of urls) URL.revokeObjectURL(url);
    urls = [];
  }
  // Match the bundle decoder's normalized comparison without changing originals.
  const nameKey = name => name.normalize('NFC').toLowerCase();
  function metadataName(name, used) {
    const base = name + '.metadata';
    let candidate = base, suffix = 2;
    while (used.has(nameKey(candidate))) candidate = base + '-' + suffix++;
    used.add(nameKey(candidate));
    return candidate;
  }
  function link(label, name, bytes, className) {
    const a = document.createElement('a');
    const url = URL.createObjectURL(new Blob([bytes], {type:'application/octet-stream'}));
    urls.push(url);
    a.href = url;
    a.download = name;
    a.className = className;
    a.textContent = label;
    return a;
  }
  input.addEventListener('change', async () => {
    const current = ++revision;
    clear();
    const file = input.files[0];
    if (!file) { input.disabled = false; status.textContent = ''; return; }
    input.disabled = true;
    status.textContent = en ? 'Checking archive …' : 'Archiv wird geprüft …';
    try {
      if (file.size > maxBytes) throw new Error('size');
      const bytes = new Uint8Array(await file.arrayBuffer());
      if (current !== revision) return;
      const entries = await (globalThis.SimpleOfficeArchive
        ? globalThis.SimpleOfficeArchive.unpack(bytes, file.name) : SimpleOfficePhaseGridCanvas.unpack(bytes));
      if (current !== revision) return;
      const usedNames = new Set(entries.map(entry => nameKey(entry.name)));
      for (const entry of entries) {
        const li = document.createElement('li');
        li.append(link(entry.name, entry.name, entry.content, 'canvas-file'));
        if (entry.metadata.length) {
          li.append(' · ', link(en ? 'Save metadata' : 'Metadaten speichern', metadataName(entry.name, usedNames), entry.metadata, 'canvas-meta'));
        }
        results.append(li);
      }
      status.textContent = en
        ? `${entries.length} ${entries.length === 1 ? 'file' : 'files'} verified.`
        : entries.length + ' Dateien erfolgreich geprüft.';
    } catch (error) {
      if (current !== revision) return;
      clear();
      status.textContent = en
        ? 'Invalid or damaged archive. No files were exported.'
        : 'Ungültiges oder beschädigtes Archiv. Es wurde keine Datei ausgegeben.';
    } finally { if (current === revision) input.disabled = false; }
  });
  window.addEventListener('pagehide', () => {
    revision++;
    clear();
    input.value = '';
    input.disabled = false;
    status.textContent = '';
  });
})();
