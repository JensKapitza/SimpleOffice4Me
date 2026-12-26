'use strict';

async function chooseDisplayMedia(request, {getWindow, isLocalUrl, desktopCapturer, dialog, platform, locale = ''}) {
  const text = (de, en) => /^en(?:[-_]|$)/i.test(locale) ? en : de;
  const window = getWindow();
  if (request?.userGesture !== true || request.videoRequested !== true || !window || window.isDestroyed()) return null;
  const contents = window.webContents;
  if (!contents || contents.isDestroyed() || !request.frame || request.frame !== contents.mainFrame || !isLocalUrl(request.securityOrigin) || !isLocalUrl(contents.getURL())) return null;

  let invalidated = false;
  const invalidate = () => { invalidated = true; };
  const stillCurrent = () => {
    try {
      return !invalidated && getWindow() === window && !window.isDestroyed() && !contents.isDestroyed()
        && request.frame === contents.mainFrame && isLocalUrl(contents.getURL());
    } catch (_) { return false; }
  };
  contents.on('did-start-navigation', invalidate);
  contents.on('render-process-gone', invalidate);
  try {
    if (!stillCurrent()) return null;
    const rawSources = await desktopCapturer.getSources({
      types: ['screen', 'window'], thumbnailSize: {width: 0, height: 0}
    });
    const sources = Array.isArray(rawSources) ? rawSources.filter(source => typeof source?.id === 'string'
      && /^(screen|window):/.test(source.id) && typeof source.name === 'string') : [];
    if (!sources.length || !stillCurrent()) return null;
    const choice = await dialog.showMessageBox(window, {
      type: 'question', title: text('Bildschirm teilen', 'Share screen'),
      message: text('Bildschirm oder Fenster auswählen', 'Select a screen or window'),
      detail: text('Die Auswahl wird nur für die aktuelle SimpleOffice-Freigabe verwendet.',
        'This choice applies only to the current SimpleOffice share.'),
      buttons: [...sources.map(source => source.name), text('Abbrechen', 'Cancel')],
      defaultId: sources.length, cancelId: sources.length, noLink: true
    });
    if (!Number.isInteger(choice?.response) || choice.response < 0 || choice.response >= sources.length) return null;
    const video = sources[choice.response];
    if (!video || !stillCurrent()) return null;
    if (platform !== 'win32' || request.audioRequested !== true || !video.id.startsWith('screen:')) return {video};

    const consent = await dialog.showMessageBox(window, {
      type: 'question', title: text('Systemton teilen?', 'Share system audio?'),
      message: text('Nur Bild oder auch den gesamten Windows-Systemton teilen?',
        'Share video only, or all Windows system audio too?'),
      detail: text('Systemton enthält auch andere Programme und Benachrichtigungen. Das Mikrofon wird nicht separat geöffnet; bereits im Systemton hörbare Mikrofonwiedergabe kann enthalten sein.',
        'System audio includes other apps and notifications. The microphone is not opened separately; mic monitoring already audible in system audio can be included.'),
      buttons: [text('Nur Bild', 'Video only'), text('Bild und gesamten Systemton teilen', 'Share video and all system audio'),
        text('Abbrechen', 'Cancel')],
      defaultId: 0, cancelId: 2, noLink: true
    });
    if (!stillCurrent()) return null;
    if (consent?.response === 0) return {video};
    return consent?.response === 1 ? {video, audio: 'loopback'} : null;
  } finally {
    contents.removeListener('did-start-navigation', invalidate);
    contents.removeListener('render-process-gone', invalidate);
  }
}

// A single pending native chooser is permitted; cancellation never falls back to another source.
function createDisplayMediaHandler(context, onSelectionError = () => {}) {
  let inFlight = false;
  const finish = (callback, streams) => {
    try { callback(streams); } catch (_) { /* request no longer active */ }
  };
  return async (request, callback) => {
    if (inFlight) { finish(callback, null); return; }
    inFlight = true;
    let streams = null;
    try {
      streams = await chooseDisplayMedia(request, context);
    } catch (_) {
      try { onSelectionError(); } catch (_) { /* diagnostic cannot grant capture */ }
    } finally { inFlight = false; }
    finish(callback, streams);
  };
}

module.exports = {chooseDisplayMedia, createDisplayMediaHandler};
