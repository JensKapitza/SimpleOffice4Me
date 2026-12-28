/* Sequential bounded upload transport. Only the server's verified offset advances progress. */
((scope) => {
  'use strict';
  const MAX_CHUNK = 8 * 1024 * 1024;
  const HASH_SLICE = 1024 * 1024;
  const ID = /^[A-Za-z0-9_-]{20,128}$/;
  const DIGEST = /^[0-9a-f]{64}$/;
  const PROFILE = /^[0-9a-f]{32}$/;
  const hex = bytes => Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
  const yieldTask = () => new Promise(resolve => setTimeout(resolve, 0));
  const fail = code => Object.assign(new Error(code), {code});

  function validResume(record, size, hash, source, documentMode = false, folderMode = false) {
    return record && ID.test(record.upload_id || '') && DIGEST.test(record.sha256 || '') && record.total_bytes === size &&
      record.sha256 === hash && (folderMode ? record.folder_context === source : documentMode ? record.filename === source && typeof source === 'string' && source.length > 0
        : PROFILE.test(source || '') && record.source_profile_id === source);
  }

  function verifiedStatus(value, expectedId, total, documentMode = false) {
    if (documentMode && expectedId && value && value.upload_id === expectedId && value.total_bytes === total &&
        value.offset === total && ['committed', 'confirmation_required'].includes(value.state)) return value;
    if (!value || !ID.test(value.upload_id || '') || (expectedId && value.upload_id !== expectedId)
        || value.total_bytes !== total || !Number.isSafeInteger(value.offset) || value.offset < 0
        || value.offset > total || !Number.isSafeInteger(value.chunk_bytes)
        || value.chunk_bytes < 1 || value.chunk_bytes > MAX_CHUNK
        || (value.offset !== total && value.offset % value.chunk_bytes !== 0)
        || !['open', 'ready'].includes(value.state) || ((value.state === 'ready') !== (value.offset === total))) throw fail('invalid_status');
    return value;
  }

  function createStagedUpload(options) {
    const base = new URL(options.base, options.origin);
    if (base.origin !== new URL(options.origin).origin) throw fail('invalid_origin');
    const transport = options.fetch || scope.fetch.bind(scope);
    const Sha256 = options.Sha256 || scope.SimpleOfficeStreamHash?.Sha256;
    if (!Sha256) throw fail('hash_unavailable');
    const folderMode = options.purpose === 'folder-file';
    const documentMode = folderMode || options.purpose === 'document-file';
    const sourceHeaders = source => folderMode ? {'Upload-Folder-Context': source} : documentMode ? {'Upload-Filename': encodeURIComponent(source)} : {'Upload-Source-Profile': source};
    const report = options.report || (() => {});
    const checkpoint = options.checkpoint || (() => {});
    let running = null, active = null, record = null, selected = null, selectedHash = null;
    let paused = false, cancelled = false, phase = 'idle';

    function announce(state, extra = {}) {
      phase = state;
      report({phase: state, record, ...extra});
    }
    function checkStop() {
      if (cancelled) throw fail('cancelled');
      if (paused) throw fail('paused');
    }
    async function read(file, offset, end) {
      checkStop();
      let bytes;
      try {
        bytes = new Uint8Array(await file.slice(offset, end).arrayBuffer());
      } catch (_) {
        checkStop();
        throw fail('file_unreadable');
      }
      checkStop();
      if (bytes.length !== end - offset) throw fail('file_changed');
      return bytes;
    }
    async function hashFile(file) {
      const digest = new Sha256();
      for (let offset = 0; offset < file.size; offset += HASH_SLICE) {
        const bytes = await read(file, offset, Math.min(offset + HASH_SLICE, file.size));
        digest.update(bytes);
        announce('hashing', {loaded: offset + bytes.length, total: file.size});
        await yieldTask();
        checkStop();
      }
      return hex(digest.digest());
    }
    function hashChunk(bytes) {
      // Incremental implementation also works on ordinary HTTP LAN (WebCrypto
      // is restricted to secure contexts); no whole-file buffer or new provider.
      const hash = new Sha256();
      hash.update(bytes);
      return hex(hash.digest());
    }
    function endpoint(id, suffix = '') {
      if (!ID.test(id)) throw fail('invalid_id');
      return new URL(base.href.replace(/\/$/, '') + '/' + id + suffix);
    }
    async function request(url, init, {stoppable = true, allowError = false} = {}) {
      if (new URL(url, options.origin).origin !== base.origin) throw fail('invalid_origin');
      if (stoppable) checkStop();
      const controller = new AbortController();
      active = controller;
      try {
        const response = await transport(url, {
          credentials: 'same-origin', redirect: 'error', cache: 'no-store', ...init,
          headers: {'X-CSRF-Token': options.csrf, ...init.headers}, signal: controller.signal,
        });
        if (!response.ok && !allowError) throw fail('http_' + response.status);
        return response;
      } finally {
        if (active === controller) active = null;
      }
    }
    function remember(value, hash, source) {
      record = {upload_id: value.upload_id, offset: value.offset, total_bytes: value.total_bytes,
        chunk_bytes: value.chunk_bytes || record?.chunk_bytes, sha256: hash,
        ...(folderMode ? {folder_context: source, retained_metadata: value.retained_metadata === true || record?.retained_metadata === true} : documentMode ? {filename: source} : {source_profile_id: source})};
      checkpoint({...record});
    }
    async function run(file, source, resume) {
      try {
        if (!Number.isSafeInteger(file.size) || file.size <= 0 || (folderMode ? typeof source !== 'string' || source !== options.folderContext || options.folderDescriptor?.filename !== file.name : documentMode ? typeof source !== 'string' || source !== file.name || !source : !PROFILE.test(source || ''))) throw fail('invalid_selection');
        if (selected !== file || !selectedHash) {
          selected = file;
          selectedHash = null;
          announce('hashing', {loaded: 0, total: file.size});
          selectedHash = await hashFile(file);
        }
        checkStop();
        const previous = resume || record;
        let status;
        if (previous) {
          if (!validResume(previous, file.size, selectedHash, source, documentMode, folderMode)) throw fail('resume_mismatch');
          record = {...previous};
          // The server might have committed an in-flight chunk after a lost reply.
          status = verifiedStatus(await (await request(endpoint(previous.upload_id),
            {method: 'GET', headers: {'Accept': 'application/json', ...sourceHeaders(source)}})).json(), previous.upload_id, file.size, documentMode);
        } else {
          status = verifiedStatus(await (await request(base, {method: 'POST',
            headers: {'Content-Type': 'application/json', 'Accept': 'application/json'},
            body: JSON.stringify({purpose: folderMode ? 'folder-file' : documentMode ? 'document-file' : 'amazon-zip', total_bytes: file.size,
              sha256: selectedHash, ...(folderMode ? {descriptor: options.folderDescriptor, preview_tags: options.folderOverrides?.tags || '', preview_state: options.folderOverrides?.state || ''} : documentMode ? {filename: source} : {source_profile_id: source})})})).json(), null, file.size);
          if (status.offset !== 0) throw fail('invalid_status');
        }
        remember(status, selectedHash, source);
        announce('uploading', {loaded: record.offset, total: file.size});
        while (record.offset < file.size) {
          checkStop();
          const offset = record.offset, end = Math.min(file.size, offset + record.chunk_bytes);
          const bytes = await read(file, offset, end);
          const digest = hashChunk(bytes);
          announce('sending_chunk', {loaded: offset, total: file.size, chunkBytes: bytes.length});
          const next = verifiedStatus(await (await request(endpoint(record.upload_id), {
            method: 'PUT', headers: {'Content-Type': 'application/octet-stream',
              'Accept': 'application/json', ...sourceHeaders(source), 'Upload-Offset': String(offset), 'Upload-Chunk-SHA256': digest},
            body: bytes,
          })).json(), record.upload_id, file.size);
          if (next.offset !== end || next.chunk_bytes !== record.chunk_bytes) throw fail('invalid_ack');
          remember(next, selectedHash, source);
          announce('uploading', {loaded: record.offset, total: file.size});
          checkStop();
        }
        checkStop();
        announce('processing', {loaded: file.size, total: file.size});
        const response = await request(endpoint(record.upload_id, '/finalize'), {
          method: 'POST', headers: {'Accept': documentMode ? 'application/json' : 'text/html', ...sourceHeaders(source)}, body: null,
        }, {stoppable: false, allowError: true});
        if (documentMode) {
          if (!response.ok) throw fail('http_' + response.status);
          const receipt = await response.json();
          if (!receipt || !/^[0-9a-f]{32}$|^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(receipt.document_id || '')
              || typeof receipt.replayed !== 'boolean') throw fail('invalid_finalize');
          const retainedMetadata = folderMode && record?.retained_metadata === true;
          record = null;
          checkpoint(null);
          announce('complete', {loaded: file.size, total: file.size});
          return {state: 'complete', documentId: receipt.document_id, replayed: receipt.replayed, ...(folderMode ? {retainedMetadata} : {})};
        }
        if (!response.ok) {
          if (response.headers?.get('X-Upload-Consumed') === '1') {
            const html = await response.text();
            record = null;
            checkpoint(null);
            announce('preview_rejected', {code: 'http_' + response.status});
            return {state: 'preview_rejected', html};
          }
          throw fail('http_' + response.status);
        }
        if (response.headers?.get('X-Upload-Consumed') !== '1') throw fail('invalid_finalize');
        const html = await response.text();
        record = null;
        checkpoint(null);
        announce('complete', {loaded: file.size, total: file.size});
        return {state: 'complete', html};
      } catch (error) {
        // A transport failure is never interpreted as a rejected chunk. Resume
        // obtains GET status before selecting any new offset.
        if (cancelled) return {state: 'cancelling'};
        const code = error.code || 'network';
        if (phase === 'processing') {
          announce('processing_failed', {code});
          return {state: 'processing_failed', code, record};
        }
        announce('paused', {code: paused ? 'paused' : code});
        return {state: 'paused', code: paused ? 'paused' : code, record};
      }
    }
    function start(file, source, resume = null) {
      if (running) return running;
      paused = cancelled = false;
      running = run(file, source, resume).finally(() => { running = null; });
      return running;
    }
    function pause() {
      if (!running || phase === 'processing') return false;
      paused = true;
      active?.abort();
      return true;
    }
    async function cancel(saved = null, source = '') {
      if (phase === 'processing') return false;
      if (!record && saved) {
        if (!validResume(saved, saved.total_bytes, saved.sha256, source, documentMode, folderMode)
            || !Number.isSafeInteger(saved.total_bytes) || saved.total_bytes <= 0) return false;
        record = {...saved};
      }
      cancelled = true;
      active?.abort();
      if (running) await running;
      if (record) {
        try {
          await request(endpoint(record.upload_id), {method: 'DELETE', headers: {'Accept': 'application/json', ...sourceHeaders(folderMode ? record.folder_context : documentMode ? record.filename : record.source_profile_id)}},
            {stoppable: false});
        } catch (error) {
          if (error.code !== 'http_404') {
            announce('cancel_pending', {code: error.code || 'network'});
            return false;
          }
        }
      }
      record = null;
      selected = null;
      selectedHash = null;
      checkpoint(null);
      announce('cancelled');
      return true;
    }
    return Object.freeze({start, pause, cancel, current: () => ({phase, record})});
  }

  const api = Object.freeze({createStagedUpload, verifiedStatus, MAX_CHUNK});
  if (typeof module === 'object' && module.exports) module.exports = api;
  else scope.SimpleOfficeStagedUpload = api;
})(typeof window === 'undefined' ? globalThis : window);
