/* Browser document-import progress; no changes to the server import contract. */
((scope) => {
  'use strict';

  function send(url, options, report = () => {}) {
    return new Promise((resolve, reject) => {
      const target = new URL(url, scope.location.href);
      if (target.origin !== scope.location.origin) {
        reject(new Error(options.errorMessage));
        return;
      }
      const request = new scope.XMLHttpRequest();
      const failed = () => reject(new Error(options.errorMessage));
      request.open(options.method, target.href);
      for (const [name, value] of Object.entries(options.headers || {})) {
        request.setRequestHeader(name, value);
      }
      request.upload.addEventListener('progress', event => report({
        phase: 'uploading', loaded: event.loaded, total: event.lengthComputable ? event.total : null,
      }));
      request.upload.addEventListener('load', () => report({phase: 'saving'}));
      request.addEventListener('load', () => {
        if (!request.status) { failed(); return; }
        resolve({
          ok: request.status >= 200 && request.status < 300,
          status: request.status,
          url: request.responseURL,
          redirected: Boolean(request.responseURL && request.responseURL !== target.href),
          headers: {get: name => request.getResponseHeader(name)},
          json: async () => JSON.parse(request.responseText),
          text: async () => request.responseText,
        });
      });
      for (const event of ['error', 'abort', 'timeout']) request.addEventListener(event, failed);
      report({phase: 'uploading'});
      request.send(options.body);
    });
  }

  function createProgress(root, labels) {
    const overall = root.querySelector('[data-import-total]');
    const confirmed = root.querySelector('[data-import-confirmed]');
    const active = root.querySelector('[data-import-active]');
    const current = root.querySelector('[data-import-current]');
    const phaseLabel = root.querySelector('[data-import-phase]');
    const transferred = root.querySelector('[data-import-transferred]');
    let totalFiles = 0, totalBytes = 0, byBytes = false;

    function update(files, bytes) {
      overall.max = byBytes ? totalBytes : (totalFiles || 1);
      overall.value = byBytes ? bytes : files;
      confirmed.textContent = `${files} / ${totalFiles} ${labels.files} · ${bytes} / ${totalBytes} ${labels.bytes}`;
    }
    function report({phase, loaded, total}) {
      active.hidden = false;
      phaseLabel.textContent = labels[phase];
      const known = ['uploading', 'verified', 'hashing'].includes(phase) && Number.isFinite(total) && total > 0 &&
        Number.isFinite(loaded) && loaded >= 0 && loaded <= total;
      if (known) {
        current.max = total;
        current.value = loaded;
        transferred.textContent = `${loaded} / ${total} ${labels.bytes}`;
      } else {
        current.removeAttribute('value');
        transferred.textContent = '';
      }
    }
    function start(files, bytes, completedFiles, completedBytes, hasEmptyFiles = false) {
      totalFiles = files;
      totalBytes = bytes;
      // A byte-only bar could reach 100% before a trailing empty file is acknowledged.
      byBytes = bytes > 0 && !hasEmptyFiles;
      root.hidden = false;
      update(completedFiles, completedBytes);
      report({phase: 'preparing'});
    }
    function finish() {
      active.hidden = true;
      current.removeAttribute('value');
      transferred.textContent = '';
    }
    function reset() {
      finish();
      root.hidden = true;
    }
    return {start, update, report, finish, reset};
  }

  // Mirror the portable segment checks in app/folder_import_validation.py.
  function invalidFolderSegment(segment, encoder) {
    const stem = segment.split('.', 1)[0].replace(/ +$/, '').toUpperCase();
    return !segment || /[.\p{White_Space}]$/u.test(segment) ||
      encoder.encode(segment).length > 255 || segment.normalize('NFC') !== segment ||
      /[\x00-\x1f\x7f\uD800-\uDFFF:<>"|?*]/u.test(segment) ||
      /^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9\u00b9\u00b2\u00b3])$/.test(stem);
  }

  // Default Unicode case folding, not contextual string lowercasing.
  // Per-code-point upper/lower covers expansions and final sigma; dotless I,
  // capital sharp S and Cherokee are exceptions. Unicode versions may differ
  // across browser/server runtimes; the server remains authoritative.
  function folderCaseKey(path) {
    if (/^[\x00-\x7f]*$/.test(path)) return path.toLowerCase();
    return path.replace(/[A-Z]|[^\x00-\x7f]/gu, char => {
      if (char === '\u0131') return char;
      if (char === '\u1e9e') return 'ss';
      if (/[\u13a0-\u13f5\u13f8-\u13fd\uab70-\uabbf]/u.test(char)) return char.toUpperCase();
      return char.toUpperCase().toLowerCase();
    });
  }

  // Check the entire browser selection before splitting it into HTTP batches.
  function folderSelectionProblem(selected) {
    const encoder = new TextEncoder();
    const files = new Set();
    const directories = new Map();
    for (const file of selected) {
      const path = (file.webkitRelativePath || file.name).replace(/\\/g, '/');
      if (encoder.encode(path).length > 4096) return 'pathTooLong';
      const segments = path.split('/');
      if (segments.length > 66 || segments.some(segment => invalidFolderSegment(segment, encoder))) {
        return 'invalidPath';
      }
      const key = folderCaseKey(path);
      if (files.has(key) || directories.has(key)) return 'pathConflict';
      files.add(key);
      let parent = path, parentKey = key;
      while (parent.includes('/')) {
        parent = parent.slice(0, parent.lastIndexOf('/'));
        parentKey = parentKey.slice(0, parentKey.lastIndexOf('/'));
        if (files.has(parentKey) ||
            (directories.has(parentKey) && directories.get(parentKey) !== parent)) {
          return 'pathConflict';
        }
        directories.set(parentKey, parent);
      }
    }
    return '';
  }

  function uploadEntryBytes(file, path) {
    return file.size + new TextEncoder().encode(path).length * 2 + 4096;
  }

  // Match the server's legacy multipart filename checks for both pickers.
  function invalidUploadName(name, encoder) {
    return name.replace(/\\/g, '/').split('/').some(segment =>
      !segment || /[ .]$/.test(segment) || encoder.encode(segment).length > 255 ||
      segment.normalize('NFC') !== segment || /[\x00-\x1f\uD800-\uDFFF:]/u.test(segment) ||
      /^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$/is.test(segment));
  }

  // Apply the same conservative request estimate before any batch can be sent.
  function uploadSelectionProblem(selected, isFolder, maxRequestBytes, canStage = false, folderTotalLimit = 0) {
    if (!Number.isSafeInteger(maxRequestBytes) || maxRequestBytes <= 0) return 'uploadLimitInvalid';
    const encoder = new TextEncoder();
    for (const file of selected) {
      if (invalidUploadName(file.name, encoder)) return 'invalidFilename';
      const path = isFolder ? file.webkitRelativePath || file.name : '';
      if (isFolder && canStage && folderTotalLimit > 0 && file.size > folderTotalLimit) return 'fileTooLarge';
      if (2048 + uploadEntryBytes(file, path) > maxRequestBytes && !(isFolder && canStage && file.size > 0)) return 'fileTooLarge';
    }
    return '';
  }

  const api = {send, createProgress, folderSelectionProblem, uploadEntryBytes, uploadSelectionProblem};
  if (typeof module === 'object' && module.exports) module.exports = api;
  else scope.SimpleOfficeDocumentUpload = api;
})(typeof window === 'undefined' ? globalThis : window);
