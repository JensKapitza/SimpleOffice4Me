'use strict';

async function chooseDisplayMedia(request, {getWindow, isLocalUrl, desktopCapturer, dialog, platform}) {
  const window = getWindow();
  if (!request.userGesture || !request.videoRequested || !window || window.isDestroyed()) return null;
  const contents = window.webContents;
  if (!request.frame || request.frame !== contents.mainFrame || !isLocalUrl(request.securityOrigin)) return null;

  let invalidated = false;
  const invalidate = () => { invalidated = true; };
  const stillCurrent = () => (
    !invalidated && getWindow() === window && !window.isDestroyed() && !contents.isDestroyed()
    && request.frame === contents.mainFrame && isLocalUrl(contents.getURL())
  );
  contents.on('did-start-navigation', invalidate);
  contents.on('render-process-gone', invalidate);
  try {
    if (!stillCurrent()) return null;
    const sources = await desktopCapturer.getSources({
      types: ['screen', 'window'], thumbnailSize: {width: 0, height: 0}
    });
    if (!sources.length || !stillCurrent()) return null;
    const choice = await dialog.showMessageBox(window, {
      type: 'question', title: 'Bildschirm teilen', message: 'Bildschirm oder Fenster auswählen',
      detail: 'Die Auswahl wird nur für die aktuelle SimpleOffice-Freigabe verwendet.',
      buttons: [...sources.map(source => source.name), 'Abbrechen'],
      cancelId: sources.length, noLink: true
    });
    const video = sources[choice.response];
    if (!video || !stillCurrent()) return null;
    if (platform !== 'win32' || !request.audioRequested || !video.id.startsWith('screen:')) return {video};

    const consent = await dialog.showMessageBox(window, {
      type: 'question', title: 'Systemton teilen?',
      message: 'Nur Bild oder auch den gesamten Windows-Systemton teilen?',
      detail: 'Mit Systemton können Empfänger auch andere Programme und Benachrichtigungen hören. Das Mikrofon wird nicht freigegeben.',
      buttons: ['Nur Bild', 'Bild und gesamten Systemton teilen', 'Abbrechen'],
      defaultId: 0, cancelId: 2, noLink: true
    });
    if (!stillCurrent()) return null;
    if (consent.response === 0) return {video};
    return consent.response === 1 ? {video, audio: 'loopback'} : null;
  } finally {
    contents.removeListener('did-start-navigation', invalidate);
    contents.removeListener('render-process-gone', invalidate);
  }
}

module.exports = {chooseDisplayMedia};
