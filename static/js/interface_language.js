/* Save only the language. Reload the current page locally after success. */
(() => {
  const savedWhileEditing = new WeakSet();
  const hasOtherForm = (form, selector) => Array.from(document.querySelectorAll(selector))
    .some(otherForm => otherForm !== form);
  const hasOtherEdits = form => hasOtherForm(form, 'form[data-so-dirty="1"]');
  const hasActiveSave = form => hasOtherForm(form, 'form[data-so-async-save="1"]');
  let dirtySubmitRevision = 0;
  // The existing form guard may clear its dirty flag on submit, before an
  // asynchronous save has actually completed. Notice that submit first.
  document.addEventListener("submit", event => {
    const form = event.target;
    if (form instanceof HTMLFormElement && form.dataset.soDirty === "1"
        && !form.matches("[data-interface-language-change]")) dirtySubmitRevision++;
  }, true);
  document.addEventListener("submit", async event => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.matches("[data-interface-language-change]")) return;
    const pending = form.querySelector("[data-interface-language-pending]");
    const saved = form.querySelector("[data-interface-language-saved-with-edits]");
    const savingHint = form.querySelector("[data-interface-language-saving]");
    const dirty = hasOtherEdits(form);
    const saving = hasActiveSave(form);
    if (pending) pending.hidden = !dirty || saving || savedWhileEditing.has(form);
    if (savingHint) savingHint.hidden = !saving || savedWhileEditing.has(form);
    if (saved) saved.hidden = !savedWhileEditing.has(form);
    if (dirty || saving) {
      event.preventDefault();
      return;
    }
    if (typeof window.fetch !== "function") return;
    event.preventDefault();
    if (form.getAttribute("aria-busy") === "true") return;
    const message = form.querySelector("[data-interface-language-error]");
    if (message) message.hidden = true;
    form.setAttribute("aria-busy", "true");
    const revisionAtRequest = dirtySubmitRevision;
    try {
      const response = await window.fetch(form.action, {
        method: "POST",
        body: new URLSearchParams(new FormData(form)),
        mode: "same-origin",
        credentials: "same-origin",
        redirect: "error",
        headers: {"X-SimpleOffice-Language-Reload": "1"},
      });
      if (response.status !== 204) throw new Error("language preference was not saved");
      if (hasOtherEdits(form) || hasActiveSave(form) || dirtySubmitRevision !== revisionAtRequest) {
        savedWhileEditing.add(form);
        if (pending) pending.hidden = true;
        if (savingHint) savingHint.hidden = true;
        if (saved) saved.hidden = false;
        return;
      }
      window.location.reload();
    } catch {
      if (message) message.hidden = false;
    } finally {
      form.removeAttribute("aria-busy");
    }
  });
})();
