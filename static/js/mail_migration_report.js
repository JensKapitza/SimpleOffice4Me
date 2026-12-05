(() => {
  'use strict';
  const data = document.getElementById('imap-migration-report-data');
  const button = document.getElementById('imap-migration-report-download');
  if (!data || !button || typeof URL.createObjectURL !== 'function') return;
  button.addEventListener('click', () => {
    const blob = new Blob([data.textContent], { type: 'application/json;charset=utf-8' });
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = objectUrl;
    link.download = 'imap-migration-inventory.json';
    document.body.append(link);
    try {
      link.click();
    } finally {
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
    }
  });
  button.hidden = false;
})();
