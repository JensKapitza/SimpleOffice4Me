'use strict';

async function chooseDisplayMedia(request, {getWindow, isLocalUrl, desktopCapturer, dialog, platform, locale = ''}) {
  const text = (de, en) => /^en(?:[-_]|$)/i.test(locale) ? en : de;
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
      type: 'question', title: text('Bildschirm teilen', 'Share screen'),
      message: text('Bildschirm oder Fenster auswählen', 'Select a screen or window'),
      detail: text('Die Auswahl wird nur für die aktuelle SimpleOffice-Freigabe verwendet.',
        'This choice applies only to the current SimpleOffice share.'),
      buttons: [...sources.map(source => source.name), text('Abbrechen', 'Cancel')],
      cancelId: sources.length, noLink: true
    });
    const video = sources[choice.response];
    if (!video || !stillCurrent()) return null;
    if (platform !== 'win32' || !request.audioRequested || !video.id.startsWith('screen:')) return {video};

    const consent = await dialog.showMessageBox(window, {
      type: 'question', title: text('Systemton teilen?', 'Share system audio?'),
      message: text('Nur Bild oder auch den gesamten Windows-Systemton teilen?',
        'Share video only, or all Windows system audio too?'),
      detail: text('Mit Systemton können Empfänger auch andere Programme und Benachrichtigungen hören. Das Mikrofon wird nicht freigegeben.',
        'System audio includes sound from other apps and notifications. It does not share your microphone.'),
      buttons: [text('Nur Bild', 'Video only'), text('Bild und gesamten Systemton teilen', 'Share video and all system audio'),
        text('Abbrechen', 'Cancel')],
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
