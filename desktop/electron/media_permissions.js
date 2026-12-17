'use strict';

const DEVICES = new Map([['audio', 'microphone'], ['video', 'camera']]);

function installMediaPermissionPolicy(session, {platform, systemPreferences, isLocalUrl, getAppWindow}) {
  const pending = new Map();

  function isAppWindow(contents) {
    const window = getAppWindow();
    return Boolean(window && !window.isDestroyed() && contents === window.webContents);
  }

  function trusted(contents, details) {
    return Boolean(contents && !contents.isDestroyed() && details?.isMainFrame === true &&
      isLocalUrl(contents.getURL()) && isLocalUrl(details.requestingUrl));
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
    if (permission !== 'media') return false;
    if (platform !== 'darwin') return true;
    if (!isAppWindow(contents)) return false;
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
      if (permission !== 'media') return false;
      if (platform !== 'darwin') return true;
      if (!isAppWindow(contents)) return false;
      const types = details.mediaTypes;
      if (!Array.isArray(types) || !types.length || types.some(type => !DEVICES.has(type))) return false;
      for (const type of new Set(types)) {
        if (!isAppWindow(contents) || !trusted(contents, details) || !(await ask(DEVICES.get(type)))) return false;
      }
      return isAppWindow(contents) && trusted(contents, details);
    }
    void decide().then(callback, () => callback(false));
  });
}

module.exports = {installMediaPermissionPolicy};
