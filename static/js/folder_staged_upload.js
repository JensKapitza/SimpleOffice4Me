/* One resumable oversized file within the existing folder-import cursor. */
((scope) => {
  'use strict';
  const contextFor = (file, checkpoint) => {
    const modified = file.lastModified;
    const descriptor = {
      client_import_id: checkpoint.importId,
      relative_path: (file.webkitRelativePath || file.name).replace(/\\/g, '/'),
      filename: file.name,
      source_identity: checkpoint.sourceIdentity || '',
      source_modified_ms: Number.isSafeInteger(modified) && modified >= -62135596800000 && modified <= 253402300799999 ? modified : null,
    };
    const bytes = new TextEncoder().encode(JSON.stringify(descriptor));
    const context = scope.btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_');
    if (context.length > 8192) throw new Error('folder_context_too_large');
    return {descriptor, context};
  };
  const stageSelection = (file, isFolder, maximum, canStage) => Boolean(isFolder && canStage && file.size > 0 &&
      2048 + scope.SimpleOfficeDocumentUpload.uploadEntryBytes(file, file.webkitRelativePath || file.name) > Math.min(maximum, 8 * 1024 * 1024));
  function createFolderFileUpload(options) {
    const {file, checkpoint, index} = options;
    const {descriptor, context} = contextFor(file, checkpoint);
    // One active file checkpoint per original batch cursor; restarting the
    // entire folder can replay earlier completed files idempotently as before.
    const key = 'simpleoffice.folder-stage.v1:' + checkpoint.importId + ':' + index;
    const storage = options.storage || scope.sessionStorage;
    const saved = JSON.parse(storage.getItem(key) || 'null');
    const client = (options.createClient || scope.SimpleOfficeStagedUpload.createStagedUpload)({
      base: options.base, origin: options.origin, csrf: options.csrf, purpose: 'folder-file',
      folderDescriptor: descriptor, folderContext: context, folderOverrides: checkpoint.previewOverrides,
      checkpoint: value => value ? storage.setItem(key, JSON.stringify(value)) : storage.removeItem(key),
      report: options.report,
    });
    async function start() {
      const result = await client.start(file, context, saved);
      // A verified 404 means this temporary stage cannot be resumed. The next
      // deliberate click creates a new stage within the SAME folder import ID;
      // an existing committed original is adopted only by server proof.
      if (result.code === 'http_404') storage.removeItem(key);
      return result;
    }
    return Object.freeze({start, pause: () => client.pause()});
  }
  const api = Object.freeze({contextFor, stageSelection, createFolderFileUpload});
  if (typeof module === 'object' && module.exports) module.exports = api;
  else scope.SimpleOfficeFolderStage = api;
})(typeof window === 'undefined' ? globalThis : window);
