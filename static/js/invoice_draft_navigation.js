/* Explicit save/discard/stay choice for leaving the invoice editor. */
(() => {
  "use strict";
  const form = document.getElementById("invoice-form");
  const back = document.getElementById("invoice-back");
  const dialog = document.getElementById("invoice-leave-dialog");
  if (!form || !back || !dialog || typeof dialog.showModal !== "function") return;
  const save = form.querySelector('button[value="save_draft"]');
  const saveChoice = dialog.querySelector('[data-leave="save"]');
  back.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || form.dataset.soDirty !== "1") return;
    event.preventDefault();
    saveChoice.disabled = !save || save.disabled;
    dialog.showModal();
  });
  saveChoice.addEventListener("click", () => {
    dialog.close();
    if (save && !save.disabled) form.requestSubmit(save);
  });
  dialog.querySelector('[data-leave="discard"]').addEventListener("click", () => {
    dialog.close();
    form.dispatchEvent(new Event("simpleoffice:form-discarded", {bubbles: true}));
    window.location.assign(back.href);
  });
  dialog.querySelector('[data-leave="stay"]').addEventListener("click", () => dialog.close());
})();
