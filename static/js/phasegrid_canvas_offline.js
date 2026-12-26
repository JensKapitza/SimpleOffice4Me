/* Local file picker for the CVB1 bundle helper; downloads require a click. */
(() => {
  'use strict';
  const input = document.querySelector('#canvas-input'), results = document.querySelector('#canvas-results');
  const status = document.querySelector('#canvas-state'), cancel = document.querySelector('#canvas-cancel');
  const maxBytes = 16 * 1024 * 1024 + 128 * 1024;
  const en = document.documentElement?.lang === 'en';
  let urls = [], revision = 0;
  function clear() {
    results.replaceChildren();
    for (const url of urls) URL.revokeObjectURL(url);
    urls = [];
  }
  function setBusy(busy) {
    input.disabled = busy;
    if (cancel) { cancel.hidden = !busy; cancel.disabled = !busy; }
  }
  function reset(message = '', focus = false) {
    revision++;
    clear();
    input.value = '';
    setBusy(false);
    status.textContent = message;
    if (focus) input.focus?.();
  }
  // Native button handles Enter/Space without a separate keyboard handler.
  cancel?.addEventListener('click', () => {
    if (!input.disabled || cancel.hidden) return;
    reset(en ? 'Verification cancelled. No files were exported.'
      : 'Prüfung abgebrochen. Es wurde keine Datei ausgegeben.', true);
  });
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
    const url = URL.createObjectURL(bytes instanceof Blob ? bytes : new Blob([bytes], {type:'application/octet-stream'}));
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
    if (!file) { setBusy(false); status.textContent = ''; return; }
    setBusy(true);
    status.textContent = en ? 'Checking archive …' : 'Archiv wird geprüft …';
    let lastPercent = -1, lastUpdate = 0, hasProgress = false;
    const mib = bytes => (bytes / (1024*1024)).toFixed(1).replace('.', en ? '.' : ',');
    function progress(processed,total) {
      if (current !== revision) return;
      hasProgress = true;
      // Use completed hashing work, not reads in flight. A final 100% is
      // reserved for the successful, independently digest-verified result.
      const percent = Math.min(99,Math.floor(100*processed/total)), now = Date.now();
      if (lastPercent < 0 || processed === total || (percent-lastPercent >= 5 && now-lastUpdate >= 400)) {
        status.textContent = en
          ? `Checking archive … ${mib(processed)} / ${mib(total)} MiB · ${percent}%`
          : `Archiv wird geprüft … ${mib(processed)} / ${mib(total)} MiB · ${percent} %`;
        lastPercent = percent; lastUpdate = now;
      }
    }
    try {
      let entries;
      if (globalThis.SimpleOfficeArchive?.unpackFile) {
        entries = await globalThis.SimpleOfficeArchive.unpackFile(file, file.name, () => current === revision, progress);
      } else {
        if (file.size > maxBytes) throw new Error('size');
        const bytes = new Uint8Array(await file.arrayBuffer());
        if (current !== revision) return;
        entries = await (globalThis.SimpleOfficeArchive
          ? globalThis.SimpleOfficeArchive.unpack(bytes, file.name) : SimpleOfficePhaseGridCanvas.unpack(bytes));
      }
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
      const verified = en
        ? `${entries.length} ${entries.length === 1 ? 'file' : 'files'} verified.`
        : hasProgress && entries.length === 1 ? '1 Datei erfolgreich geprüft.' : entries.length + ' Dateien erfolgreich geprüft.';
      status.textContent = hasProgress ? (en ? '100% · ' : '100 % · ') + verified : verified;
    } catch (error) {
      if (current !== revision) return;
      clear();
      if (error?.code === 'archive-size-unsupported') {
        status.textContent = en
          ? 'Large archives require a single uncompressed PhaseGrid file up to 150 MiB. Use a compatible decoder otherwise. No files were exported.'
          : 'Große Archive benötigen eine einzelne unkomprimierte PhaseGrid-Datei bis 150 MiB. Verwende sonst einen kompatiblen Entpacker. Es wurde keine Datei ausgegeben.';
      } else {
        status.textContent = en
          ? 'Invalid or damaged archive. No files were exported.'
          : 'Ungültiges oder beschädigtes Archiv. Es wurde keine Datei ausgegeben.';
      }
    } finally { if (current === revision) setBusy(false); }
  });
  window.addEventListener('pagehide', () => reset());
})();
