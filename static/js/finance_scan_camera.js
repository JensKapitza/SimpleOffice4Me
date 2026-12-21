(() => {
  "use strict";
  const input = document.getElementById("scan-camera-photo");
  const button = document.getElementById("scan-camera-open");
  const preview = document.getElementById("scan-camera-image");
  const submit = document.getElementById("scan-camera-preview");
  const status = document.getElementById("scan-camera-status");
  if (!input || !button || !preview || !submit || !status) return;
  if (typeof window.createImageBitmap !== "function") return;
  const maxBytes = Number(status.dataset.maxBytes);
  const maxPixels = Number(status.dataset.maxPixels);
  let revision = 0;
  const reset = () => {
    revision++;
    preview.hidden = true;
    preview.width = preview.height = 1;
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
    let bitmap;
    try {
      const header = new Uint8Array(await photo.slice(0, 3).arrayBuffer());
      if (current !== revision) return;
      if (header[0] !== 255 || header[1] !== 216 || header[2] !== 255) {
        status.textContent = status.dataset.unreadable;
        return;
      }
      bitmap = await window.createImageBitmap(photo.slice(0, photo.size, "image/jpeg"));
      if (current !== revision) return;
      if (maxPixels > 0 && bitmap.width * bitmap.height > maxPixels) {
        reset();
        status.textContent = status.dataset.tooLarge;
        return;
      }
      const paint = preview.getContext("2d");
      if (!paint) throw new Error("Cannot draw the photo preview");
      const scale = Math.min(1, 1600 / Math.max(bitmap.width, bitmap.height));
      preview.width = Math.max(1, Math.round(bitmap.width * scale));
      preview.height = Math.max(1, Math.round(bitmap.height * scale));
      paint.drawImage(bitmap, 0, 0, preview.width, preview.height);
      preview.hidden = false;
      submit.disabled = false;
    } catch (_) {
      if (current !== revision) return;
      reset();
      status.textContent = status.dataset.unreadable;
    } finally {
      bitmap?.close();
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
