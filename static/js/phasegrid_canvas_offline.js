/* Local file picker for the CVB1 bundle helper; downloads require a click. */
(() => {
  'use strict';
  const input = document.querySelector('#canvas-input'), results = document.querySelector('#canvas-results');
  const status = document.querySelector('#canvas-state'), maxBytes = 16 * 1024 * 1024 + 128 * 1024;
  let urls = [];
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
    clear();
    const file = input.files[0];
    if (!file) { status.textContent = ''; return; }
    input.disabled = true;
    status.textContent = 'Archiv wird geprüft …';
    try {
      if (file.size > maxBytes) throw new Error('size');
      const entries = await SimpleOfficePhaseGridCanvas.unpack(new Uint8Array(await file.arrayBuffer()));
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
      clear();
      status.textContent = 'Ungültiges oder beschädigtes Archiv. Es wurde keine Datei ausgegeben.';
    } finally { input.disabled = false; }
  });
  window.addEventListener('pagehide', clear);
})();
