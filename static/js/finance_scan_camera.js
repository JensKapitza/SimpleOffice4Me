(() => {
  "use strict";
  const input = document.getElementById("scan-camera-photo");
  const button = document.getElementById("scan-camera-open");
  const preview = document.getElementById("scan-camera-image");
  const submit = document.getElementById("scan-camera-preview");
  const status = document.getElementById("scan-camera-status");
  if (!input || !button || !preview || !submit || !status) return;
  const maxBytes = Number(status.dataset.maxBytes);
  const maxPixels = Number(status.dataset.maxPixels);
  let url = "";
  let revision = 0;
  const reset = () => {
    revision++;
    if (url) URL.revokeObjectURL(url);
    url = "";
    preview.hidden = true;
    preview.removeAttribute("src");
    submit.disabled = true;
    status.textContent = "";
  };
  const display = async () => {
    reset();
    const current = revision;
    const photo = input.files?.[0];
    if (!photo) return;
    if (maxBytes > 0 && photo.size > maxBytes) {
      status.textContent = status.dataset.tooLarge;
      return;
    }
    try {
      url = URL.createObjectURL(photo);
      preview.src = url;
      if (typeof preview.decode === "function") await preview.decode();
      if (current !== revision) return;
      if (maxPixels > 0 && preview.naturalWidth * preview.naturalHeight > maxPixels) {
        reset();
        status.textContent = status.dataset.tooLarge;
        return;
      }
      preview.hidden = false;
      submit.disabled = false;
    } catch (_) {
      if (current !== revision) return;
      reset();
      status.textContent = status.dataset.unreadable;
    }
  };
  button.addEventListener("click", () => input.click());
  input.addEventListener("change", display);
  window.addEventListener("pagehide", event => { if (!event.persisted) reset(); });
  document.getElementById("scan-camera-label")?.setAttribute("hidden", "");
  input.required = false;
  input.hidden = true;
  button.hidden = false;
  display();
})();
