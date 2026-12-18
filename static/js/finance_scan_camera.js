(() => {
  "use strict";
  const input = document.getElementById("scan-camera-photo");
  const button = document.getElementById("scan-camera-open");
  const preview = document.getElementById("scan-camera-image");
  const submit = document.getElementById("scan-camera-preview");
  if (!input || !button || !preview || !submit) return;
  let url = "";
  const reset = () => {
    if (url) URL.revokeObjectURL(url);
    url = "";
    preview.hidden = true;
    preview.removeAttribute("src");
  };
  const display = () => {
    reset();
    const photo = input.files?.[0];
    submit.disabled = !photo;
    if (photo) {
      url = URL.createObjectURL(photo);
      preview.src = url;
      preview.hidden = false;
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
