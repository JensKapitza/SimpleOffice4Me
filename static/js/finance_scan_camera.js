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
  const gallery = document.getElementById("scan-camera-file");
  const choose = document.getElementById("scan-camera-choose");
  const live = document.getElementById("scan-camera-live");
  const panel = document.getElementById("scan-camera-live-panel");
  const video = document.getElementById("scan-camera-video");
  const take = document.getElementById("scan-camera-take");
  const cancel = document.getElementById("scan-camera-cancel");
  let revision = 0;
  let activeInput = input;
  let photoReady = false;
  let cameraBusy = false;
  let controller = null;
  const updateSubmit = () => { submit.disabled = !photoReady || cameraBusy; };

  const reset = () => {
    revision++;
    preview.hidden = true;
    preview.width = preview.height = 1;
    photoReady = false;
    updateSubmit();
    status.textContent = "";
  };
  const display = async (moveFocus = false) => {
    reset();
    const current = revision;
    const photo = activeInput.files?.[0];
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
      photoReady = true;
      updateSubmit();
      if (moveFocus) submit.focus();
    } catch (_) {
      if (current !== revision) return;
      reset();
      status.textContent = status.dataset.unreadable;
    } finally {
      bitmap?.close();
    }
  };
  const selectInput = (source, moveFocus = false) => {
    if (!source.files?.[0]) {
      if (activeInput === source) display();
      return;
    }
    controller?.cancel();
    const other = source === input ? gallery : input;
    if (other) { other.removeAttribute("name"); other.value = ""; }
    source.name = "photo";
    activeInput = source;
    display(moveFocus);
  };
  button.addEventListener("click", () => { controller?.cancel(); input.click(); });
  input.addEventListener("change", () => selectInput(input));
  if (gallery && choose) {
    gallery.addEventListener("change", () => selectInput(gallery));
    choose.addEventListener("click", () => { controller?.cancel(); gallery.click(); });
    choose.hidden = false;
  }
  if (live && panel && video && take && cancel && window.SimpleOfficeCamera?.captureJpegFrame &&
      window.SimpleOfficeFinanceLiveCamera?.createLiveStillCapture && navigator.mediaDevices?.getUserMedia &&
      typeof DataTransfer === "function" && typeof File === "function") {
    controller = window.SimpleOfficeFinanceLiveCamera.createLiveStillCapture({
      camera: window.SimpleOfficeCamera, mediaDevices: navigator.mediaDevices, video, maxPixels, maxBytes,
      onState(state, error) {
        cameraBusy = ["opening", "ready", "capturing"].includes(state);
        panel.hidden = !cameraBusy;
        live.disabled = cameraBusy;
        take.disabled = state !== "ready";
        updateSubmit();
        if (state === "ready" && (document.activeElement === document.body || document.activeElement === live)) take.focus();
        if (state === "opening" || state === "ready" || state === "capturing") status.textContent = status.dataset[state];
        else if (state === "error") status.textContent = error === "NotAllowedError" ? status.dataset.denied
          : error === "QuotaExceededError" ? status.dataset.tooLarge : status.dataset.cameraError;
        else status.textContent = "";
      },
      onPhoto(blob) {
        const transfer = new DataTransfer();
        transfer.items.add(new File([blob], "statement-photo.jpg", {type: "image/jpeg"}));
        input.files = transfer.files;
        if (!input.files?.[0]) throw new Error("Camera photo could not be selected");
        // New selection is visible and must still pass the existing JPEG/pixel checks.
        selectInput(input, true);
      },
    });
    live.addEventListener("click", () => controller.open());
    take.addEventListener("click", () => controller.take());
    cancel.addEventListener("click", () => { controller.cancel(); live.focus(); });
    live.hidden = false;
  }
  button.closest("form")?.addEventListener("submit", event => {
    if (!photoReady || cameraBusy) event.preventDefault();
  });
  window.addEventListener("pagehide", () => {
    controller?.cancel();
    input.value = "";
    if (gallery) gallery.value = "";
    activeInput = input;
    input.name = "photo";
    gallery?.removeAttribute("name");
    reset();
  });
  document.getElementById("scan-camera-label")?.setAttribute("hidden", "");
  input.required = false;
  input.hidden = true;
  button.hidden = false;
  display();
})();
