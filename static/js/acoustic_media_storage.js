/* Fast acoustic receive storage. No network or implicit import. */
(() => {
  'use strict';
  const fast = window.AcousticMediaFastCodec;
  if (!fast) return;
  const hexId = id => [...id].map(b => b.toString(16).padStart(2, '0')).join('');

  // Only v2 entries are protected by this origin-scoped lease. Never sweep
  // legacy entries: another tab running older code may still own one.
  async function acquireStorageLease(key, sweep) {
    const locks = navigator.locks;
    if (!locks?.request) return null;
    try {
      await locks.request(key, {ifAvailable: true}, async lock => {
        if (lock) await sweep();
      });
    } catch { /* Recovery is best effort; a failed sweep must not prevent reception. */ }
    let unlock, request;
    const hold = new Promise(resolve => { unlock = resolve; });
    try {
      const acquired = await new Promise((resolve, reject) => {
        request = locks.request(key, {mode: 'shared', ifAvailable: true}, lock => {
          resolve(Boolean(lock));
          if (lock) return hold;
        });
        request.catch(reject);
      });
      if (!acquired) return null;
    } catch { return null; }
    return async () => { unlock(); await request; };
  }

  async function acquireOpfsLease(dir) {
    if (!dir.entries) return null;
    return acquireStorageLease('acoustic-fast-opfs-v2', async () => {
      for await (const [name, entry] of dir.entries()) {
        if (entry.kind !== 'file' || !/^acoustic-fast-v2-[0-9a-f]{16}-[0-9a-f]{32}\.bin$/.test(name)) continue;
        try { await dir.removeEntry(name); }
        catch { console.warn('Acoustic media temporary storage could not be removed.'); }
      }
    });
  }

  async function openSink(meta) {
    const name = 'acoustic-fast-' + hexId(meta.id);
    let releaseOpfs = null;
    try {
      if (navigator.storage?.getDirectory) {
        const dir = await navigator.storage.getDirectory();
        releaseOpfs = await acquireOpfsLease(dir);
        const prefix = releaseOpfs ? 'acoustic-fast-v2-' + hexId(meta.id) : name;
        const filename = prefix + '-' + hexId(crypto.getRandomValues(new Uint8Array(16))) + '.bin';
        const handle = await dir.getFileHandle(filename, {create: true});
        let writable;
        try { writable = await handle.createWritable(); }
        catch (error) { await dir.removeEntry(filename); throw error; }
        let tail = Promise.resolve(), closing = null, committed = false, verifiedFile = null;
        const enqueue = action => {
          if (closing) return Promise.reject(Error('storage-closed'));
          const pending = tail.then(action);
          tail = pending.catch(() => {});
          return pending;
        };
        return {
          kind: 'opfs',
          write(_index, bytes, offset) {
            const snapshot = bytes.slice();
            return enqueue(async () => {
              if (committed) throw Error('storage-closed');
              await writable.write({type: 'write', position: offset, data: snapshot});
            });
          },
          verify(hash) {
            return enqueue(async () => {
              if (committed) throw Error('storage-closed');
              if (closing) return false;
              await writable.close();
              committed = true;
              if (closing) return false;
              const file = await handle.getFile(), sha = new fast.Sha256(), step = 1024 * 1024;
              if (closing || file.size !== meta.size) return false;
              for (let at = 0; at < file.size; at += step) {
                const end = Math.min(file.size, at + step);
                const bytes = new Uint8Array(await file.slice(at, end).arrayBuffer());
                if (closing || bytes.length !== end - at) return false;
                sha.update(bytes);
              }
              if (!sha.digest().every((b, i) => b === hash[i])) return false;
              verifiedFile = file;
              return true;
            });
          },
          toBlob(mime) {
            return enqueue(() => {
              if (!verifiedFile) throw Error('digest');
              return new Blob([verifiedFile], {type: mime});
            });
          },
          close() {
            if (!closing) closing = tail.then(async () => {
              try { if (!committed) await writable.abort(); }
              finally {
                verifiedFile = null;
                try { await dir.removeEntry(filename); }
                finally { await releaseOpfs?.(); }
              }
            });
            return closing;
          },
        };
      }
    } catch { /* Fall through to IndexedDB. */
      await releaseOpfs?.();
    }
    let db = null, releaseIdb = null;
    try {
      if (window.indexedDB) {
        // A transfer ID comes from the sender; use a local random namespace
        // so concurrent receptions cannot overwrite or delete each other's chunks.
        const randomId = hexId(crypto.getRandomValues(new Uint8Array(16)));
        db = await new Promise((resolve, reject) => {
          const req = indexedDB.open('acoustic-media-fast', 1);
          let abandoned = false;
          req.onblocked = () => { abandoned = true; reject(Error('storage-blocked')); };
          req.onupgradeneeded = () => {
            if (abandoned) req.transaction.abort();
            else req.result.createObjectStore('chunks');
          };
          req.onsuccess = () => {
            if (abandoned) req.result.close();
            else resolve(req.result);
          };
          req.onerror = () => reject(req.error);
        });
        let closing = null, verifiedBlob = null, revision = 0;
        const transact = (mode, action) => new Promise((resolve, reject) => {
          const tx = db.transaction('chunks', mode);
          const req = action(tx.objectStore('chunks'));
          // Request success is not a committed transaction.
          tx.oncomplete = () => resolve(req.result);
          tx.onabort = () => reject(tx.error || Error('storage-transaction'));
        });
        // Only this reserved namespace is swept; legacy clients never write it.
        const managed = 'acoustic-fast-idb-v2:';
        releaseIdb = await acquireStorageLease('acoustic-fast-idb-v2', () =>
          transact('readwrite', store => store.delete(IDBKeyRange.bound(managed, managed + '\uffff'))));
        const prefix = (releaseIdb ? managed + hexId(meta.id) : name) + ':' + randomId + ':';
        const get = index => closing ? Promise.reject(Error('storage-closed'))
          : transact('readonly', store => store.get(prefix + index));
        return {
          kind: 'idb',
          async write(index, bytes) {
            if (closing) throw Error('storage-closed');
            verifiedBlob = null;
            revision++;
            await transact('readwrite', store => store.put(bytes.slice(), prefix + index));
          },
          async verify(hash) {
            if (closing) throw Error('storage-closed');
            verifiedBlob = null;
            const checkedRevision = ++revision;
            const sha = new fast.Sha256(), parts = [];
            const batchLimit = 256 * 1024;
            let batch = [], batchBytes = 0, total = 0;
            const flushBatch = () => {
              if (!batch.length) return;
              parts.push(new Blob(batch));
              batch = [];
              batchBytes = 0;
            };
            for (let i = 0; i < meta.count; i++) {
              const bytes = await get(i);
              if (closing || checkedRevision !== revision) return false;
              const expected = Math.min(fast.CHUNK - (i === 0 ? fast.META_FAST : 0), meta.size - total);
              if (!(bytes instanceof Uint8Array) || expected <= 0 || bytes.length !== expected) return false;
              sha.update(bytes);
              batch.push(bytes);
              batchBytes += bytes.length;
              if (batchBytes >= batchLimit) flushBatch();
              total += bytes.length;
            }
            if (closing || checkedRevision !== revision || total !== meta.size || !sha.digest().every((b, i) => b === hash[i])) return false;
            // Publish the exact checked snapshot, not a second read of mutable storage.
            flushBatch();
            verifiedBlob = new Blob(parts);
            return true;
          },
          async toBlob(mime) {
            if (closing) throw Error('storage-closed');
            if (!verifiedBlob) throw Error('digest');
            return new Blob([verifiedBlob], {type: mime});
          },
          async close() {
            // The delete transaction follows all earlier writes on this store.
            // No later operation may use this sink once closing begins.
            if (!closing) closing = transact('readwrite', store =>
              store.delete(IDBKeyRange.bound(prefix, prefix + '\uffff'))).finally(async () => {
                verifiedBlob = null;
                try { db.close(); }
                finally { await releaseIdb?.(); }
              });
            return closing;
          },
        };
      }
    } catch { /* Fall through to memory. */
      try { db?.close(); }
      finally { await releaseIdb?.(); }
    }
    const parts = new Map();
    // Keep the nonpersistent fallback small; persistent sinks retain the wire limit.
    if (meta.size > 16 * 1024 * 1024) throw Error('storage-memory-limit');
    let closed = false, verified = false;
    const requireOpen = () => { if (closed) throw Error('storage-closed'); };
    return {
      kind: 'memory',
      async write(index, bytes) {
        requireOpen();
        verified = false;
        parts.set(index, bytes.slice());
      },
      async verify(hash) {
        requireOpen();
        verified = false;
        if (parts.size !== meta.count) return false;
        const sha = new fast.Sha256();
        let total = 0;
        for (let i = 0; i < meta.count; i++) {
          const bytes = parts.get(i);
          const expected = Math.min(fast.CHUNK - (i === 0 ? fast.META_FAST : 0), meta.size - total);
          if (!(bytes instanceof Uint8Array) || expected <= 0 || bytes.length !== expected) return false;
          sha.update(bytes);
          total += bytes.length;
        }
        verified = total === meta.size && sha.digest().every((b, i) => b === hash[i]);
        return verified;
      },
      async toBlob(mime) {
        requireOpen();
        if (!verified) throw Error('digest');
        return new Blob([...parts.keys()].sort((a, b) => a - b).map(i => parts.get(i)), {type: mime});
      },
      async close() { closed = true; verified = false; parts.clear(); },
    };
  }

  window.AcousticMediaStorage = Object.freeze({openSink});
})();
