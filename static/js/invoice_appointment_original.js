/* Read-only original appointment context, deliberately outside invoice fields. */
(function (root) {
  function build(document, original, labels) {
    if (!original) return null;
    const details = document.createElement('details');
    details.className = 'small mt-2 mb-2 px-2';
    details.setAttribute('data-appointment-original', '');
    const summary = document.createElement('summary');
    summary.textContent = labels.summary;
    const hint = document.createElement('p');
    hint.textContent = labels.hint;
    const list = document.createElement('dl');
    list.className = 'mb-0';
    for (const key of ['title', 'description', 'location', 'start', 'end']) {
      const term = document.createElement('dt');
      term.textContent = labels[key];
      const value = document.createElement('dd');
      value.className = 'text-break';
      value.style.whiteSpace = 'pre-wrap';
      value.textContent = original[key] == null ? labels.missing : original[key] === '' ? labels.empty : original[key];
      value.setAttribute('translate', 'no');
      list.append(term, value);
    }
    details.append(summary, hint, list);
    return details;
  }
  function restoreSelected(document, body, items, labels, unavailableText) {
    if (!body) return;
    const byId = new Map();
    for (const item of items) {
      // An ambiguous server response must never attach another original.
      byId.set(item.source_id, byId.has(item.source_id) ? null : item.original);
    }
    for (const row of body.querySelectorAll('tr')) {
      if (row.querySelector('[name="line_source_type"]').value !== 'calendar_event') continue;
      const prior = row.querySelector('[data-appointment-original]');
      if (prior?.contains(document.activeElement)) row.querySelector('.line-description').focus();
      prior?.remove();
      const original = byId.get(row.querySelector('[name="line_source_id"]').value);
      let display = build(document, original, labels);
      if (!display) {
        display = document.createElement('p');
        display.className = 'small text-secondary mt-1 mb-2';
        display.setAttribute('data-appointment-original', '');
        display.textContent = unavailableText;
      }
      row.firstElementChild.append(display);
    }
  }
  function bindPicker({document, trigger, panel, target, status, labels, originalLabels,
                       endpoint, fetcher, isSelected, add, draftBody}) {
    let generation = 0;
    async function reload(showPicker = true) {
      const current = ++generation;
      // Do not discard focused result controls without returning focus, or
      // move focus from unrelated invoice fields during an asynchronous fetch.
      restoreSelected(document, draftBody, [], originalLabels, labels.loading);
      if (showPicker) {
        if (target.contains(document.activeElement)) trigger.focus();
        panel.hidden = false;
        trigger.setAttribute('aria-expanded', 'true');
        trigger.textContent = labels.reload;
        target.replaceChildren();
        target.setAttribute('aria-busy', 'true');
        status.textContent = labels.loading;
      }
      try {
        const response = await fetcher(endpoint, {headers: {Accept: 'application/json'}, cache: 'no-store'});
        if (current !== generation) return;
        if (!response.ok) {
          restoreSelected(document, draftBody, [], originalLabels, labels.originalUnavailable);
          if (showPicker) status.textContent = response.status === 403 ? labels.denied : response.status === 409 ? labels.changed : labels.error;
          return;
        }
        const data = await response.json();
        if (current !== generation) return;
        if (!Array.isArray(data?.items) || !data.items.every(item =>
          item && item.source_type === 'calendar_event' && typeof item.source_id === 'string'
          && item.source_id && typeof item.event_start === 'string')) {
          throw new Error('Invalid appointment selection');
        }
        restoreSelected(document, draftBody, data.items, originalLabels, labels.originalUnavailable);
        if (!showPicker) return;
        if (!data.items.length) {
          status.textContent = labels.none;
          return;
        }
        const seen = new Set();
        const choices = [];
        for (const item of data.items) {
          if (seen.has(item.source_id) || isSelected(item)) continue;
          seen.add(item.source_id);
          const container = document.createElement('div');
          const button = document.createElement('button');
          button.type = 'button';
          button.className = 'list-group-item list-group-item-action';
          button.textContent = `${item.event_start.slice(0, 16)} · ${item.appointment_type || labels.appointment} · ${item.description} · ${item.net_price} ${item.currency} ${labels.net}`;
          container.append(button);
          const original = build(document, item.original, originalLabels);
          if (original) container.append(original);
          else {
            const unavailable = document.createElement('p');
            unavailable.className = 'small text-secondary mt-1 mb-2';
            unavailable.textContent = labels.originalUnavailable;
            container.append(unavailable);
          }
          choices.push({container, button});
          button.addEventListener('click', () => {
            if (current !== generation || !target.contains(container)) return;
            const ownedFocus = container.contains(document.activeElement);
            const alreadySelected = isSelected(item);
            if (!alreadySelected) add(item);
            const position = choices.findIndex(choice => choice.container === container);
            choices.splice(position, 1);
            container.remove();
            status.textContent = alreadySelected ? (choices.length ? labels.ready : labels.allSelected) : labels.added;
            if (ownedFocus) (choices[position]?.button || choices[position - 1]?.button || trigger).focus();
          });
          target.append(container);
        }
        status.textContent = choices.length ? labels.ready : labels.allSelected;
      } catch {
        if (current === generation) {
          restoreSelected(document, draftBody, [], originalLabels, labels.originalUnavailable);
          if (showPicker) {
            target.replaceChildren();
            status.textContent = labels.error;
          }
        }
      } finally {
        if (current === generation && showPicker) target.setAttribute('aria-busy', 'false');
      }
    }
    trigger.addEventListener('click', () => reload(true));
    draftBody?.addEventListener('invoice-draft-restored', () => reload(false));
  }
  const api = {build, bindPicker, restoreSelected};
  if (typeof module !== 'undefined') module.exports = api;
  else root.InvoiceAppointmentOriginal = api;
})(typeof globalThis === 'undefined' ? this : globalThis);
