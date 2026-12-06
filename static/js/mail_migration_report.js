(() => {
  'use strict';
  const filter = document.getElementById('imap-migration-filter');
  const attentionOnly = document.getElementById('imap-migration-attention-only');
  const tbody = document.getElementById('imap-migration-rows');
  const noAttention = document.getElementById('imap-migration-no-attention');
  if (filter && attentionOnly && tbody && noAttention) {
    const matches = Array.from(tbody.querySelectorAll('tr[data-count-match]'));
    if (matches.length) {
      const updateView = () => {
        for (const row of matches) row.hidden = attentionOnly.checked;
        noAttention.hidden = !attentionOnly.checked || matches.length !== tbody.rows.length;
      };
      attentionOnly.addEventListener('change', updateView);
      updateView();
      filter.hidden = false;
    }
  }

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
