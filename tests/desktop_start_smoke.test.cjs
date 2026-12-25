'use strict';

const test = require('node:test');
const {stopWindowsBackend, createBackendQuitHandler} = require('../desktop/electron/backend_shutdown');
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const {Inspector} = require('../desktop/ci/inspector.cjs');
const {assertPage, assertRuntime, fatalOutput, installFaultObservers, listenerClosed, prepareProfile, selectProcesses, smokeEnvironment, waitUntil} = require('../desktop/ci/smoke-windows.cjs');

test('Windows capability preflight avoids slow CIM process queries', () => {
  const script = fs.readFileSync(path.join(__dirname, '..', 'desktop', 'ci', 'windows-capabilities.ps1'), 'utf8');
  assert.doesNotMatch(script, /Get-CimInstance|Win32_Process/);
  assert.match(script, /Get-Process -Id \$PID -ErrorAction Stop/);
  assert.match(script, /ProcessQuery = \(\$self\.Id -eq \$PID -and -not \$self\.HasExited\)/);
});

test('listener cleanup requires a refused TCP connection rather than a failed HTTP request', async (t) => {
  const server = net.createServer(socket => socket.end());
  t.after(() => server.close());
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const url = `http://127.0.0.1:${server.address().port}/`;
  assert.equal(await listenerClosed(url), false);
  await new Promise(resolve => server.close(resolve));
  assert.equal(await listenerClosed(url), true);
  await assert.rejects(listenerClosed('http://example.com:80/'));
});

test('process tracking follows external descendants and retains orphans without confusing reused PIDs', () => {
  const pkg = path.resolve('package');
  const main = {ProcessId: 1, ParentProcessId: 0, CreationDate: 'start-1', ExecutablePath: path.join(pkg, 'app.exe')};
  const child = {ProcessId: 2, ParentProcessId: 1, CreationDate: 'start-2', ExecutablePath: '/outside/helper.exe'};
  const grandchild = {ProcessId: 3, ParentProcessId: 2, CreationDate: 'start-3', ExecutablePath: '/outside/worker.exe'};
  const unrelated = {ProcessId: 4, ParentProcessId: 0, CreationDate: 'start-4', ExecutablePath: pkg + '-other/app.exe'};
  const tracked = selectProcesses([grandchild, child, unrelated, main], pkg, []);
  assert.deepEqual(new Set(tracked.map(p => p.ProcessId)), new Set([1, 2, 3]));
  assert.deepEqual(selectProcesses([grandchild], pkg, tracked), [grandchild]);
  assert.deepEqual(selectProcesses([{...grandchild, CreationDate: 'new-process'}], pkg, tracked), []);
});

test('profile disables persisted reporting and isolates document storage', (t) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'smoke-profile-'));
  t.after(() => fs.rmSync(root, {recursive: true, force: true}));
  prepareProfile(root);
  const settings = JSON.parse(fs.readFileSync(path.join(root, 'documents', 'SimpleOffice4Me', '.simpleoffice-meta', 'settings.json')));
  assert.equal(settings.integrations.error_reporting_enabled, false);
  assert.equal(settings.server.host, '127.0.0.1');
});

test('isolated environment removes inherited injection and reporting configuration', () => {
  const env = smokeEnvironment('/isolated', {PATH: '/bin', SystemRoot: 'C:\\Windows',
    NODE_OPTIONS: '--require=untrusted', ELECTRON_RUN_AS_NODE: '1', PYTHONPATH: 'private',
    SIMPLEOFFICE_DOCUMENT_ROOT: '/real-data', SIMPLEOFFICE_ERROR_REPORT_URL: 'https://external.example'});
  assert.equal(env.PATH, '/bin');
  assert.equal(env.SystemRoot, 'C:\\Windows');
  assert.equal(env.NODE_OPTIONS, undefined);
  assert.equal(env.ELECTRON_RUN_AS_NODE, undefined);
  assert.equal(env.SIMPLEOFFICE_DOCUMENT_ROOT, undefined);
  assert.equal(env.SIMPLEOFFICE_ERROR_REPORT_URL, undefined);
  assert.equal(env.PYTHONPATH, '');
  assert.equal(env.SIMPLEOFFICE_ERROR_REPORTING, '0');
  assert.equal(env.APPDATA, path.join('/isolated', 'appData'));
});

test('HTTP readiness rejects error pages, wrong encoding and unrelated servers', () => {
  assertPage(200, 'text/html; charset=utf-8', '<title>SimpleOffice4Me</title>');
  for (const args of [[500, 'text/html; charset=utf-8', 'SimpleOffice4Me'],
    [302, 'text/html; charset=utf-8', 'SimpleOffice4Me'],
    [200, 'text/html; charset=windows-1252', 'SimpleOffice4Me'],
    [200, 'text/html; charset=utf-8', 'another app']]) {
    assert.throws(() => assertPage(...args));
  }
});

test('runtime identity rejects development mode, wrong ASAR, paths and unhandled errors', () => {
  const root = path.resolve('isolated');
  const executable = path.resolve('package', 'SimpleOffice4Me.exe');
  const info = {packaged: true, executable,
    appPath: path.join(path.dirname(executable), 'resources', 'app.asar'), errors: [],
    paths: Object.fromEntries(['userData', 'sessionData', 'documents'].map(n => [n, path.join(root, n)]))};
  assertRuntime(info, executable, root);
  for (const patch of [{packaged: false}, {appPath: path.resolve('main.js')},
    {errors: ['unhandled rejection']}, {paths: {...info.paths, documents: '/real-documents'}}]) {
    assert.throws(() => assertRuntime({...info, ...patch}, executable, root));
  }
});

test('module failures and Python startup tracebacks are fatal', () => {
  for (const text of ["Cannot find module './lan_proxy'", 'MODULE_NOT_FOUND',
    'UnhandledPromiseRejectionWarning', 'A JavaScript error occurred in the main process',
    'Traceback (most recent call last)', 'Python backend start failed']) {
    assert.match(text, fatalOutput);
  }
  assert.doesNotMatch('Debugger listening on ws://127.0.0.1:1234/abc', fatalOutput);
});

test('bounded polling fails rather than accepting a startup timeout or process leak', async () => {
  await assert.rejects(waitUntil(() => false, 1, 'backend still alive'), /Timeout: backend still alive/);
  await assert.rejects(waitUntil(() => { throw new Error('process query failed'); }, 1, 'cleanup'), /process query failed/);
});

test('real Node inspector pauses before entry, evaluates module scope, and detaches for exit', {timeout: 20000}, async (t) => {
  // This executes a real Node process, not Electron or a Windows package.
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'smoke-inspector-test-'));
  const entry = path.join(root, 'entry.cjs');
  const marker = path.join(root, 'started');
  // Publish the marker only after writing the complete value. A direct write
  // creates an empty file first, which the parent could observe while polling.
  fs.writeFileSync(entry, `
    const fs = require('node:fs');
    const marker = ${JSON.stringify(marker)};
    fs.writeFileSync(marker + '.pending', globalThis.preMainValue);
    fs.renameSync(marker + '.pending', marker);
    setInterval(() => {}, 1000);
  `);
  const child = spawn(process.execPath, ['--inspect-brk=127.0.0.1:0', entry], {stdio: ['ignore', 'pipe', 'pipe']});
  let inspector, output = '', exit;
  child.stderr.on('data', chunk => { output += chunk.toString(); });
  child.on('exit', (code, signal) => { exit = {code, signal}; });
  t.after(async () => {
    inspector?.close();
    if (!exit) { child.kill(); await waitUntil(() => exit, 5000, 'fixture cleanup'); }
    fs.rmSync(root, {recursive: true, force: true});
  });
  const url = await waitUntil(() => output.match(/ws:\/\/127\.0\.0\.1:\d+\/[\w-]+/)?.[0], 5000, 'fixture inspector');
  inspector = await Inspector.connect(url);
  await inspector.send('Runtime.enable');
  await inspector.send('Debugger.enable');
  await inspector.send('Runtime.runIfWaitingForDebugger');
  const paused = await inspector.waitFor('Debugger.paused');
  assert.equal(fs.existsSync(marker), false, 'entry must not have run yet');
  const value = await inspector.evaluate("globalThis.preMainValue = 'isolated'; typeof require", paused.callFrames[0].callFrameId);
  assert.equal(value, 'function');
  await inspector.send('Debugger.resume');
  await waitUntil(() => fs.existsSync(marker), 5000, 'fixture entry');
  assert.equal(fs.readFileSync(marker, 'utf8'), 'isolated');
  await assert.rejects(inspector.evaluate("(() => { throw new Error('intentional smoke failure'); })()"), /intentional smoke failure/);
  await assert.rejects(inspector.send('Unknown.method'), /wasn't found/);
  await assert.rejects(inspector.waitFor('nonexistent', 10), /event timeout/);
  await inspector.evaluate('setTimeout(() => process.exit(0), 100); true');
  inspector.close();
  inspector = null;
  await waitUntil(() => exit, 5000, 'fixture normal exit');
  assert.equal(exit.code, 0);
});

test('real child startup module failure and late shutdown rejection remain fatal in logs', {timeout: 10000}, async () => {
  for (const code of ["require('./nonexistent-smoke-module')",
    "setTimeout(() => Promise.reject(new Error('late shutdown failure')), 50); setTimeout(() => process.exit(0), 100)"]) {
    const child = spawn(process.execPath, ['-e', `(${installFaultObservers.toString()})({errors: []}); ${code}`],
      {stdio: ['ignore', 'pipe', 'pipe']});
    let output = '';
    child.stderr.on('data', chunk => { output += chunk.toString(); });
    await new Promise((resolve, reject) => { child.once('close', resolve); child.once('error', reject); });
    assert.match(output, fatalOutput);
    assert.match(output, /SIMPLEOFFICE_SMOKE_UNHANDLED/);
  }
});

test('Windows shutdown targets the complete backend tree and waits for taskkill', async () => {
  let finish;
  let finished = false;
  const pending = stopWindowsBackend(1234, (command, args, options) => {
    assert.equal(command, 'taskkill.exe');
    assert.deepEqual(args, ['/pid', '1234', '/t', '/f']);
    assert.equal(options.windowsHide, true);
    assert.equal(options.timeout, 10000);
    return new Promise(resolve => { finish = resolve; });
  }).then(() => { finished = true; });
  await Promise.resolve();
  assert.equal(finished, false);
  finish();
  await pending;
  assert.equal(finished, true);
});

test('Windows shutdown rejects a failed tree termination or invalid PID', async () => {
  const failure = new Error('taskkill failed');
  await assert.rejects(stopWindowsBackend(1234, async () => { throw failure; }), failure);
  await assert.rejects(stopWindowsBackend(undefined, () => assert.fail('must not launch taskkill')), /Invalid backend process ID/);
});

function quitRequest(handler) {
  let prevented = false;
  handler({preventDefault: () => { prevented = true; }});
  return prevented;
}

test('repeated quit requests remain blocked until the backend tree has stopped', async () => {
  let active = true;
  let stopCalls = 0;
  let markCalls = 0;
  let quitCalls = 0;
  let finish;
  const stop = new Promise(resolve => { finish = resolve; });
  const handler = createBackendQuitHandler({
    hasBackend: () => active,
    markQuitting: () => { markCalls++; },
    stopBackend: () => { stopCalls++; return stop; },
    quit: () => { quitCalls++; },
    fail: error => assert.fail(String(error))
  });
  assert.equal(quitRequest(handler), true);
  assert.equal(quitRequest(handler), true);
  active = false;
  assert.equal(quitRequest(handler), true);
  assert.equal(stopCalls, 1);
  assert.equal(markCalls, 1);
  assert.equal(quitCalls, 0);
  finish();
  await stop;
  assert.equal(quitCalls, 1);
  assert.equal(quitRequest(handler), false);
});

test('a failed shutdown reports the error once and does not request normal quit', async () => {
  const failure = new Error('tree termination failed');
  let reject;
  let failures = [];
  let stopCalls = 0;
  const stop = new Promise((_resolve, rejectStop) => { reject = rejectStop; });
  const handler = createBackendQuitHandler({
    hasBackend: () => true,
    markQuitting: () => {},
    stopBackend: () => { stopCalls++; return stop; },
    quit: () => assert.fail('normal quit must not be requested'),
    fail: error => { failures.push(error); }
  });
  assert.equal(quitRequest(handler), true);
  assert.equal(quitRequest(handler), true);
  reject(failure);
  await assert.rejects(stop, failure);
  assert.deepEqual(failures, [failure]);
  assert.equal(stopCalls, 1);
});

test('quit without a backend does not start a shutdown', () => {
  let marks = 0;
  const handler = createBackendQuitHandler({
    hasBackend: () => false,
    markQuitting: () => { marks++; },
    stopBackend: () => assert.fail('no backend to stop'),
    quit: () => assert.fail('no replacement quit request needed'),
    fail: error => assert.fail(String(error))
  });
  assert.equal(quitRequest(handler), false);
  assert.equal(quitRequest(handler), false);
  assert.equal(marks, 1);
});

const {quitPackagedApp} = require('../desktop/ci/smoke-macos.cjs');

test('macOS smoke requests normal quit, disconnects debugger, drains streams and checks backend', async () => {
  const stages = [];
  const inspector = {
    evaluate: async expression => { assert.match(expression, /__miniSmokeElectron\.app\.quit\(\)/); stages.push('quit'); },
    close: () => stages.push('disconnect')
  };
  const wait = async (probe, _timeout, label) => { stages.push(label); return probe(); };
  await quitPackagedApp(inspector, () => ({code: 0, signal: null}), () => true,
    'http://127.0.0.1:1234/', wait, async url => { assert.equal(url, 'http://127.0.0.1:1234/'); return true; });
  assert.deepEqual(stages, ['quit', 'disconnect', 'normal Electron exit', 'Electron stdout/stderr drained', 'backend listener closed']);
});

test('macOS smoke rejects abnormal exit and a surviving backend listener', async () => {
  const inspector = {evaluate: async () => true, close() {}};
  const wait = async (probe, _timeout, label) => { const result = await probe(); if (!result) throw new Error(label); return result; };
  await assert.rejects(quitPackagedApp(inspector, () => ({code: 1}), () => true,
    'http://127.0.0.1:1234/', wait, () => assert.fail('must not pass abnormal exit')), /Unexpected Electron exit/);
  await assert.rejects(quitPackagedApp(inspector, () => ({code: 0}), () => true,
    'http://127.0.0.1:1234/', wait, async () => false), /backend listener closed/);
});

const {backendStartupTimeout, waitForBackend: waitForApplicationBackend} = require('../desktop/electron/backend_startup');

test('only packaged Windows receives the bounded cold-start budget', () => {
  assert.equal(backendStartupTimeout(true, 'win32'), 75000);
  for (const [packaged, platform] of [[false, 'win32'], [true, 'linux'], [true, 'darwin']]) {
    assert.equal(backendStartupTimeout(packaged, platform), 30000);
  }
});

test('packaged Windows survives delayed extraction but still requires HTTP readiness', async () => {
  let elapsed = 0;
  const options = {getBackend: () => ({exitCode: null}), url: 'http://127.0.0.1:1234',
    packaged: true, platform: 'win32', now: () => elapsed,
    delay: async ms => { elapsed += ms; }, request: async () => ({status: elapsed < 55000 ? 503 : 200})};
  await waitForApplicationBackend(options);
  assert.equal(elapsed, 55000);
  elapsed = 0;
  await assert.rejects(waitForApplicationBackend({...options, request: async () => ({status: 503})}), /Startlimits/);
  assert.equal(elapsed, 75000);
  elapsed = 0;
  await assert.rejects(waitForApplicationBackend({...options, packaged: false}), /Startlimits/);
  assert.equal(elapsed, 30000);
  elapsed = 0;
  await assert.rejects(waitForApplicationBackend({...options, getBackend: () => ({exitCode: 1})}), /nicht gestartet/);
  assert.equal(elapsed, 0);
});

test('Linux desktop loading treats HTTP errors as not ready and retains sign-in redirect', async () => {
  for (const [status, ready] of [[200, true], [302, true], [403, false], [404, false], [429, false], [500, false], [503, false]]) {
    let elapsed = 0;
    const pending = waitForApplicationBackend({
      getBackend: () => ({exitCode: null}), url: 'http://127.0.0.1:1234',
      packaged: true, platform: 'linux', now: () => elapsed,
      delay: async ms => { elapsed += ms; }, request: async () => ({status}),
    });
    if (ready) {
      await pending;
      assert.equal(elapsed, 0);
    } else {
      await assert.rejects(pending, new RegExp(`Startlimits.*HTTP-Antwort: ${status}`));
      assert.equal(elapsed, 30000);
    }
  }
});

test('desktop readiness polls an actual loopback HTTP error before accepting a login redirect', async () => {
  const http = require('node:http');
  const seen = [];
  let persistentFailure = false;
  const server = http.createServer((request, response) => {
    const status = persistentFailure ? 404 : [404, 429, 302][seen.length];
    seen.push([request.url, status]);
    response.writeHead(status || 500, {
      Connection: 'close',
      ...(status === 302 ? {Location: '/auth/login'} : {}),
    });
    response.end('synthetic private response body');
  });
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  try {
    let elapsed = 0;
    const url = `http://127.0.0.1:${server.address().port}/`;
    const options = {
      getBackend: () => ({exitCode: null}), url, packaged: true, platform: 'linux',
      now: () => elapsed, delay: async ms => { elapsed += ms; },
    };
    await waitForApplicationBackend(options);
    assert.deepEqual(seen, [['/', 404], ['/', 429], ['/', 302]]);
    assert.equal(elapsed, 400);
    persistentFailure = true;
    elapsed = 0;
    await assert.rejects(waitForApplicationBackend({...options, delay: async () => { elapsed = 30000; }}),
      error => /Startlimits.*HTTP-Antwort: 404/.test(error.message) &&
        !error.message.includes(url) && !error.message.includes('synthetic private response body'));
    assert.deepEqual(seen.at(-1), ['/', 404]);
  } finally {
    await new Promise(resolve => {
      server.close(resolve);
      server.closeAllConnections();
    });
  }
});

test('macOS smoke distinguishes readiness from quit inspector failures', async () => {
  const {evaluateForStage} = require('../desktop/ci/smoke-macos.cjs');
  const cause = new Error('Inspector timeout: Runtime.evaluate');
  const inspector = {evaluate: async () => { throw cause; }};
  await assert.rejects(evaluateForStage(inspector, 'window readiness evaluation', 'true'),
    error => error.cause === cause && error.message === 'window readiness evaluation: ' + cause.message);
  await assert.rejects(quitPackagedApp(inspector, () => assert.fail('unexpected exit check'),
    () => assert.fail('unexpected stream check'), 'http://127.0.0.1:1/',
    () => assert.fail('unexpected wait'), () => assert.fail('unexpected probe')),
    error => error.cause === cause && error.message === 'normal quit evaluation: ' + cause.message);
});

test('macOS smoke preserves the primary failure if cleanup or reporting fails', async () => {
  const {withSmokeCleanup} = require('../desktop/ci/smoke-macos.cjs');
  const primary = new Error('startup failed'), cleanup = new Error('cleanup failed');
  const run = async () => { throw primary; };
  const dispose = async () => { throw cleanup; };
  let reports = 0;
  await assert.rejects(withSmokeCleanup(run, dispose, async () => {
    reports++;
    throw new Error('report failed');
  }), error => error === primary);
  assert.equal(reports, 1);
  await assert.rejects(withSmokeCleanup(async () => true, dispose,
    () => assert.fail('unexpected secondary report')), error => error === cleanup);
  let cleaned = false;
  assert.equal(await withSmokeCleanup(async () => 42, async () => { cleaned = true; },
    () => assert.fail('unexpected secondary report')), 42);
  assert.equal(cleaned, true);
});

const {windowReadinessProbe} = require('../desktop/ci/smoke-macos.cjs');

test('macOS retries one read-only readiness timeout within the existing deadline', async () => {
  const checks = [];
  const request = async (timeout) => {
    checks.push(timeout);
    if (checks.length === 1) throw new Error('Inspector timeout: Runtime.evaluate');
    return {windows: ['verified by caller']};
  };
  const warnings = [];
  const probe = windowReadinessProbe(request, error => warnings.push(error.message));
  assert.equal(await probe(80000), null);
  assert.deepEqual(await probe(2250), {windows: ['verified by caller']});
  assert.deepEqual(checks, [10000, 2250]);
  assert.equal(warnings.length, 1);
});

test('macOS readiness still fails on repeated timeout, final budget and other errors', async () => {
  const timeoutError = new Error('Inspector timeout: Runtime.evaluate');
  const repeated = windowReadinessProbe(async () => { throw timeoutError; }, () => {});
  assert.equal(await repeated(50000), null);
  await assert.rejects(repeated(39200), /window readiness evaluation: Inspector timeout/);
  const final = windowReadinessProbe(async () => { throw timeoutError; }, () => assert.fail('must not retry'));
  await assert.rejects(final(8000), /window readiness evaluation: Inspector timeout/);
  const disconnected = windowReadinessProbe(async () => { throw new Error('Inspector disconnected'); }, () => assert.fail('must not retry'));
  await assert.rejects(disconnected(50000), /window readiness evaluation: Inspector disconnected/);
});
