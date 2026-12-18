/* Save only the language. Reload the current page locally after success. */
(() => {
  document.addEventListener("submit", async event => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.matches("[data-interface-language-change]")) return;
    const pending = form.querySelector("[data-interface-language-pending]");
    const hasOtherEdits = Array.from(document.querySelectorAll('form[data-so-dirty="1"]'))
      .some(dirtyForm => dirtyForm !== form);
    if (pending) pending.hidden = !hasOtherEdits;
    if (hasOtherEdits) {
      event.preventDefault();
      return;
    }
    if (typeof window.fetch !== "function") return;
    event.preventDefault();
    if (form.getAttribute("aria-busy") === "true") return;
    const message = form.querySelector("[data-interface-language-error]");
    if (message) message.hidden = true;
    form.setAttribute("aria-busy", "true");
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
      window.location.reload();
    } catch {
      if (message) message.hidden = false;
    } finally {
      form.removeAttribute("aria-busy");
    }
  });
})();
