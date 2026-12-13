/* Explicit, local SPG1 download with no network or archive-provided path. */
(() => {
  'use strict';
  const file = document.getElementById('phasegrid-file'), status = document.getElementById('phasegrid-state');
  const save = document.getElementById('phasegrid-save');
  const MAX = 16 * 1024 * 1024 + 42;
  let url;
  function reset() {
    save.hidden = true;
    save.removeAttribute('href');
    if (url) URL.revokeObjectURL(url);
    url = undefined;
  }
  file.addEventListener('change', async () => {
    reset();
    const picked = file.files[0];
    if (!picked) { status.textContent = ''; return; }
    file.disabled = true;
    status.textContent = 'Archiv wird geprüft …';
    try {
      if (picked.size > MAX) throw new Error('archive too large');
      const original = await globalThis.SimpleOfficePhaseGrid.unpack(new Uint8Array(await picked.arrayBuffer()));
      // File name is a convenience inferred from the user's selected archive name; SPG1 embeds no path.
      const candidate = picked.name.replace(/\.phasegrid$/i, '').trim();
      const safe = candidate && candidate.length <= 180 && !/[\\/:*?"<>|\p{Cc}\p{Cf}]/u.test(candidate) &&
        !/^(?:con|nul|prn|aux|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³]) *(?:\.|$)/i.test(candidate) &&
        !candidate.endsWith('.') ? candidate : 'original.bin';
      url = URL.createObjectURL(new Blob([original], {type:'application/octet-stream'}));
      save.download = safe;
      save.href = url;
      save.hidden = false;
      status.textContent = 'Original erfolgreich geprüft.';
    } catch {
      status.textContent = 'Ungültiges oder beschädigtes PhaseGrid-Archiv. Es wurde nichts gespeichert.';
    } finally { file.disabled = false; }
  });
  window.addEventListener('pagehide', reset);
})();
