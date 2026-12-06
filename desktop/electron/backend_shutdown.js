'use strict';

const {execFile} = require('node:child_process');
const {promisify} = require('node:util');

async function stopWindowsBackend(pid, run = promisify(execFile)) {
  if (!Number.isInteger(pid) || pid <= 0) throw new Error('Invalid backend process ID');
  // The frozen backend is a console bootloader with a second Python process.
  // Do not wait for the bootloader to exit before stopping its entire tree:
  // its PID may no longer identify the surviving Python process at that point.
  await run('taskkill.exe', ['/pid', String(pid), '/t', '/f'], {
    windowsHide: true, timeout: 10000
  });
}

function createBackendQuitHandler({hasBackend, markQuitting, stopBackend, quit, fail}) {
  let pending = false;
  let finished = false;
  return event => {
    if (finished) return;
    if (pending) {
      event.preventDefault();
      return;
    }
    markQuitting();
    if (!hasBackend()) {
      finished = true;
      return;
    }
    event.preventDefault();
    pending = true;
    // Keep every subsequent quit request blocked until the same shutdown settles,
    // even if the child has already emitted exit while taskkill is still running.
    stopBackend().then(() => {
      finished = true;
      quit();
    }, error => {
      finished = true;
      fail(error);
    });
  };
}

module.exports = {stopWindowsBackend, createBackendQuitHandler};
