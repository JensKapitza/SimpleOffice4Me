'use strict';

// A frozen Windows onefile backend must extract its payload before serving HTTP.
// Keep the application deadline below the unchanged 90-second packaged smoke gate.
function backendStartupTimeout(packaged, platform) {
  return packaged && platform === 'win32' ? 75000 : 30000;
}

async function waitForBackend({getBackend, url, packaged, platform,
  now = Date.now, request = fetch, delay = ms => new Promise(resolve => setTimeout(resolve, ms))}) {
  const started = now();
  const timeoutMs = backendStartupTimeout(packaged, platform);
  let lastHttpError = null;
  while (now() - started < timeoutMs) {
    const backend = getBackend();
    if (!backend || backend.exitCode !== null) {
      throw new Error('Python-Backend konnte nicht gestartet werden.');
    }
    try {
      const response = await request(url, {redirect: 'manual', signal: AbortSignal.timeout(1200)});
      // The app may redirect to sign-in. A client/server error is not readiness.
      if ((response.status >= 200 && response.status < 300) ||
          [301, 302, 303, 307, 308].includes(response.status)) return;
      lastHttpError = response.status >= 400 && response.status <= 599 ? response.status : null;
    } catch (_) {
      // Server is still starting.
    }
    await delay(200);
  }
  const detail = lastHttpError === null ? '' : ` Letzte HTTP-Antwort: ${lastHttpError}.`;
  throw new Error(`Python-Backend wurde nicht innerhalb des Startlimits bereit.${detail}`);
}

module.exports = {backendStartupTimeout, waitForBackend};
