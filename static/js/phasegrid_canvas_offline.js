/* Local file picker for the CVB1 bundle helper; downloads require a click. */
(() => {
  'use strict';
  const input = document.querySelector('#canvas-input'), results = document.querySelector('#canvas-results');
  const status = document.querySelector('#canvas-state'), maxBytes = 16 * 1024 * 1024 + 128 * 1024;
  let urls = [], revision = 0;
  function clear() {
    results.replaceChildren();
    for (const url of urls) URL.revokeObjectURL(url);
    urls = [];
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
    status.textContent = 'Archiv wird geprüft …';
    try {
      if (file.size > maxBytes) throw new Error('size');
      const bytes = new Uint8Array(await file.arrayBuffer());
      if (current !== revision) return;
      const entries = await SimpleOfficePhaseGridCanvas.unpack(bytes);
      if (current !== revision) return;
      for (const entry of entries) {
        const li = document.createElement('li');
        li.append(link(entry.name, entry.name, entry.content, 'canvas-file'));
        if (entry.metadata.length) {
          li.append(' · ', link('Metadaten speichern', entry.name + '.metadata', entry.metadata, 'canvas-meta'));
        }
        results.append(li);
      }
      status.textContent = entries.length + ' Dateien erfolgreich geprüft.';
    } catch (error) {
      if (current !== revision) return;
      clear();
      status.textContent = 'Ungültiges oder beschädigtes Archiv. Es wurde keine Datei ausgegeben.';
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
