'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {execFileSync, spawn, spawnSync} = require('node:child_process');
const {setTimeout: delay} = require('node:timers/promises');
const {Inspector} = require('./inspector.cjs');
const {listenerClosed} = require('./smoke-windows.cjs'); // Portable loopback TCP probe.

async function waitFor(probe, timeout, label) {
  const end = performance.now() + timeout;
  let remaining;
  while ((remaining = end - performance.now()) >= 1) {
    const value = await probe(Math.floor(remaining));
    if (value) return value;
    await delay(200);
  }
  throw new Error(`Timed out: ${label}`);
}

async function evaluateForStage(inspector, stage, expression) {
  try {
    return await inspector.evaluate(expression);
  } catch (error) {
    throw new Error(`${stage}: ${error.message}`, {cause: error});
  }
}

function windowReadinessProbe(readWindow, reportRetry) {
  let retried = false;
  return async remaining => {
    const budget = Math.min(10000, remaining);
    try {
      return await readWindow(budget);
    } catch (error) {
      // Only a read-only window query can be repeated, and only once.
      if (!retried && budget < remaining && error.message === 'Inspector timeout: Runtime.evaluate') {
        retried = true;
        reportRetry(error);
        return null;
      }
      throw new Error(`window readiness evaluation: ${error.message}`, {cause: error});
    }
  };
}

async function withSmokeCleanup(run, cleanup, reportCleanupFailure) {
  let failed = false;
  try {
    return await run();
  } catch (error) {
    failed = true;
    throw error;
  } finally {
    try {
      await cleanup();
    } catch (error) {
      if (!failed) throw error;
      try { await reportCleanupFailure(); } catch {
        // A secondary reporting failure must not replace the original smoke failure.
      }
    }
  }
}

async function quitPackagedApp(inspector, getExit, isClosed, backendUrl, wait, probe) {
  await evaluateForStage(inspector, 'normal quit evaluation', 'setTimeout(() => __miniSmokeElectron.app.quit(), 100); true');
  inspector.close();
  const exit = await wait(getExit, 20000, 'normal Electron exit');
  await wait(isClosed, 5000, 'Electron stdout/stderr drained');
  assert.equal(exit.code, 0, `Unexpected Electron exit: ${JSON.stringify(exit)}`);
  await wait(() => probe(backendUrl), 15000, 'backend listener closed');
}

async function main() {
  assert.equal(process.platform, 'darwin');
  const expectedArch = process.argv[3] ?? 'x64';
  assert.ok(['x64', 'arm64'].includes(expectedArch), 'Invalid macOS smoke architecture');
  assert.equal(process.arch, expectedArch);
  const contents = path.join(process.argv[2], 'Contents');
  const executable = fs.realpathSync(path.join(contents, 'MacOS/SimpleOffice4Me'));
  const info = path.join(contents, 'Info.plist');
  for (const key of ['NSMicrophoneUsageDescription', 'NSCameraUsageDescription']) {
    const purpose = execFileSync('/usr/bin/plutil', ['-extract', key, 'raw', '-o', '-', info], {encoding: 'utf8'});
    assert.ok(purpose.trim(), `Packaged macOS app is missing ${key}`);
  }
  const codesign = spawnSync('/usr/bin/codesign', ['-d', '-vv', executable], {encoding: 'utf8'});
  if (codesign.error) throw codesign.error;
  if (codesign.status === 0 && /flags=.*\bruntime\b/.test(codesign.stderr)) {
    const entitlements = execFileSync('/usr/bin/codesign', ['-d', '--entitlements', '-', '--xml', executable], {encoding: 'utf8'});
    for (const device of ['camera', 'audio-input']) {
      const expected = `<key>com.apple.security.device.${device}</key>`;
      assert.ok(entitlements.split(expected)[1]?.trimStart().startsWith('<true/>'),
        `Hardened macOS app lacks the ${device} entitlement`);
    }
  }
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'simpleoffice-macos-smoke-'));
  for (const name of ['userData', 'sessionData', 'documents']) fs.mkdirSync(path.join(root, name));
  const child = spawn(executable, ['--inspect-brk=127.0.0.1:0', '--enable-logging=stderr',
    `--user-data-dir=${path.join(root, 'userData')}`], {
    cwd: root, env: {...process.env, PYTHONHOME: '', PYTHONPATH: '', PATH: '/usr/bin:/bin:/usr/sbin:/sbin'},
    stdio: ['ignore', 'pipe', 'pipe'], detached: true,
  });
  let socket;
  let output = '';
  let exit = null;
  let closed = false;
  let backendUrl;
  let launchError;
  child.on('error', error => { launchError = error; });
  child.on('exit', (code, signal) => { exit = {code, signal}; });
  child.on('close', () => { closed = true; });
  for (const stream of [child.stdout, child.stderr]) {
    stream.on('data', chunk => { output = (output + chunk.toString()).slice(-65536); });
  }
  await withSmokeCleanup(async () => {
    const endpoint = await waitFor(() => {
      if (launchError) throw launchError;
      assert.ok(!exit, 'Packaged Electron quit before its inspector was ready');
      return output.match(/ws:\/\/127\.0\.0\.1:\d+\/[\w-]+/)?.[0];
    }, 20000, 'loopback inspector');
    socket = await Inspector.connect(endpoint);
    await socket.send('Runtime.enable');
    await socket.send('Debugger.enable');
    await socket.send('Debugger.setBreakpointByUrl', {urlRegex: String.raw`app\.asar[/\\]main\.js$`, lineNumber: 0});
    await socket.send('Runtime.runIfWaitingForDebugger');
    let frame;
    for (let attempt = 0; attempt < 10; attempt++) {
      const paused = await socket.waitFor('Debugger.paused');
      const current = paused.callFrames[0];
      const parsed = socket.events.find(event => event.method === 'Debugger.scriptParsed'
        && event.params.scriptId === current.location.scriptId);
      if (/app\.asar[/\\]main\.js$/.test(current.url || parsed?.params.url || '')) {
        frame = current;
        break;
      }
      await socket.send('Debugger.resume');
    }
    assert.ok(frame, 'Packaged Electron never reached its real main entry');
    await socket.evaluate(`(() => {
      const electron = require('electron');
      if (electron.app.isReady() || !electron.app.isPackaged || process.arch !== ${JSON.stringify(expectedArch)}) throw Error('Wrong runtime');
      globalThis.__miniSmokeElectron = electron;
      const root = ${JSON.stringify(root)};
      for (const name of ['userData', 'sessionData', 'documents']) {
        electron.app.setPath(name, require('node:path').join(root, name));
      }
      return true;
    })()`, frame.callFrameId);
    await socket.send('Debugger.resume');
    const readWindow = windowReadinessProbe(timeout => socket.evaluate(`(() => {
        const {app, BrowserWindow} = __miniSmokeElectron;
        return {executable: process.execPath, windows: app.isReady()
          ? BrowserWindow.getAllWindows().map(w => ({url: w.webContents.getURL(), loading: w.webContents.isLoading()}))
          : []};
    })()`, undefined, timeout), () => console.warn('Read-only window probe timed out once; retrying within startup deadline'));
    await waitFor(async remaining => {
      assert.ok(!exit, 'Packaged Electron quit during startup');
      const info = await readWindow(remaining);
      if (!info) return false;
      assert.equal(fs.realpathSync(info.executable), executable);
      const window = info.windows.find(w => /^http:\/\/127\.0\.0\.1:\d+\//.test(w.url) && !w.loading);
      if (!window) return false;
      const response = await fetch(window.url, {redirect: 'manual', signal: AbortSignal.timeout(3000)});
      assert.equal(response.status, 200);
      assert.match(await response.text(), /SimpleOffice4Me/);
      assert.match(response.headers.get('content-type'), /charset=utf-8/i);
      backendUrl = window.url;
      return true;
    }, 90000, 'native application window and bundled Python');
    await quitPackagedApp(socket, () => exit, () => closed, backendUrl, waitFor, listenerClosed);
    socket = null;
    console.log('macOS DMG smoke: packaged window and bundled backend served the application over loopback and shut down normally');
  }, async () => {
    socket?.close();
    // Forced cleanup is only a fallback after a failed smoke test, never the success path.
    if (child.pid && !exit) {
      try { process.kill(-child.pid, 'SIGTERM'); } catch (error) { if (error.code !== 'ESRCH') throw error; }
      await delay(500);
      if (!exit) {
        try { process.kill(-child.pid, 'SIGKILL'); } catch (error) { if (error.code !== 'ESRCH') throw error; }
      }
    }
    if (child.pid && !closed) await waitFor(() => closed, 5000, 'cleanup stdout/stderr drained');
    fs.rmSync(root, {recursive: true, force: true});
  }, () => console.error('macOS DMG smoke: cleanup also failed'));
}

module.exports = {evaluateForStage, quitPackagedApp, windowReadinessProbe, withSmokeCleanup};
if (require.main === module) main().catch(error => { console.error(error.message); process.exitCode = 1; });
