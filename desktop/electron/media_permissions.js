'use strict';

const DEVICES = new Map([['audio', 'microphone'], ['video', 'camera']]);

function installMediaPermissionPolicy(session, {platform, systemPreferences, isLocalUrl, isAppWindowContents}) {
  const pending = new Map();
  const documents = new WeakMap();

  function documentState(contents) {
    if (!documents.has(contents)) {
      const state = {generation: 0};
      // A local URL alone does not distinguish a reload or a new document.
      contents.on('did-start-navigation', details => {
        if (details.isMainFrame && !details.isSameDocument) state.generation++;
      });
      contents.on('render-process-gone', () => { state.generation++; });
      documents.set(contents, state);
    }
    return documents.get(contents);
  }

  function trusted(contents, details) {
    return Boolean(contents && !contents.isDestroyed() && details?.isMainFrame === true &&
      isLocalUrl(contents.getURL()) && isLocalUrl(details.requestingUrl));
  }

  // Camera/microphone are bound to the app main window: another local window
  // (e.g. opened via setWindowOpenHandler) never reaches the OS prompt.
  // Display capture keeps its separate path and is not bound here.
  function trustedForMedia(contents, details) {
    return trusted(contents, details) &&
      typeof isAppWindowContents === 'function' && isAppWindowContents(contents) === true;
  }

  async function ask(device) {
    const status = systemPreferences.getMediaAccessStatus(device);
    if (status === 'granted') return true;
    if (status !== 'not-determined') return false;
    if (!pending.has(device)) {
      pending.set(device, Promise.resolve()
        .then(() => systemPreferences.askForMediaAccess(device))
        .finally(() => pending.delete(device)));
    }
    return (await pending.get(device)) === true;
  }

  session.setPermissionCheckHandler((contents, permission, origin, details) => {
    if (!isLocalUrl(origin) || !trusted(contents, details)) return false;
    if (permission === 'display-capture') return true;
    if (permission !== 'media' || !trustedForMedia(contents, details)) return false;
    if (platform !== 'darwin') return true;
    const device = DEVICES.get(details.mediaType);
    // An unresolved check must proceed to the request handler, not grant media.
    try {
      return Boolean(device && systemPreferences.getMediaAccessStatus(device) === 'granted');
    } catch {
      return false;
    }
  });

  session.setPermissionRequestHandler((contents, permission, callback, details) => {
    async function decide() {
      if (!trusted(contents, details)) return false;
      if (permission === 'display-capture') return true;
      if (permission !== 'media' || !trustedForMedia(contents, details)) return false;
      if (platform !== 'darwin') return true;
      const types = details.mediaTypes;
      if (!Array.isArray(types) || !types.length || types.some(type => !DEVICES.has(type))) return false;
      const state = documentState(contents);
      const generation = state.generation;
      const stillTrusted = () => state.generation === generation && trustedForMedia(contents, details);
      for (const type of new Set(types)) {
        if (!stillTrusted() || !(await ask(DEVICES.get(type)))) return false;
      }
      return stillTrusted();
    }
    void decide().then(callback, () => callback(false));
  });
}

module.exports = {installMediaPermissionPolicy};
