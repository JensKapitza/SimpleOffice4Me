'use strict';

// One explicit recovery opportunity per window; never replay form actions or loop.
function createRendererRecovery({available, prompt, reload}) {
  let offered = false;
  return async reason => {
    if (offered || !['crashed', 'oom', 'abnormal-exit'].includes(reason)) return false;
    try {
      if (!available()) return false;
      offered = true;
      if (!(await prompt()) || !available()) return false;
      await reload();
      return true;
    } catch {
      return false;
    }
  };
}

module.exports = {createRendererRecovery};
