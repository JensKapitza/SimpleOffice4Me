/* Upload ZIP by streaming FormData, with CSRF header before the multipart is parsed. */
(() => {
  "use strict";
  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.matches("[data-amazon-zip-preview]")) return;
    const file = form.querySelector('input[name="orders"]')?.files?.[0];
    if (!file || !/\.zip$/i.test(file.name)) return;
    const csrf = form.querySelector('input[name="_csrf_token"]')?.value;
    if (!csrf || !window.fetch) return;
    event.preventDefault();
    if (form.dataset.uploading === "1") return;
    const action = new URL(form.action, window.location.href);
    if (action.origin !== window.location.origin) return;
    const status = form.querySelector("[data-amazon-zip-status]");
    const submit = form.querySelector('button[type="submit"]');
    form.dataset.uploading = "1";
    form.setAttribute("aria-busy", "true");
    if (submit) submit.disabled = true;
    if (status) status.textContent = form.dataset.zipBusy;
    try {
      const response = await fetch(action, {
        method: "POST", body: new FormData(form), credentials: "same-origin",
        headers: { "X-CSRF-Token": csrf, "Accept": "text/html" },
      });
      if (response.redirected) {
        const destination = new URL(response.url);
        if (destination.origin === window.location.origin) window.location.assign(destination.href);
        else if (status) status.textContent = form.dataset.zipError;
        return;
      }
      const type = response.headers.get("content-type") || "";
      const body = await response.text();
      if (type.includes("text/html")) {
        const parsed = new DOMParser().parseFromString(body, "text/html");
        const incoming = parsed.querySelector("main#main-content");
        const current = form.closest("main#main-content");
        if (incoming && current) {
          const replacement = document.importNode(incoming, true);
          replacement.querySelectorAll("script").forEach((script) => script.remove());
          current.replaceWith(replacement);
          const heading = replacement.querySelector("h1");
          if (heading) {
            heading.setAttribute("tabindex", "-1");
            heading.focus();
          }
          return;
        }
      }
      if (status) status.textContent = response.status === 413 && type.includes("text/plain")
        ? body.trim() : form.dataset.zipError;
    } catch (_) {
      if (status) status.textContent = form.dataset.zipError;
    } finally {
      if (form.isConnected) {
        delete form.dataset.uploading;
        form.removeAttribute("aria-busy");
        if (submit) submit.disabled = false;
      }
    }
  });
})();
