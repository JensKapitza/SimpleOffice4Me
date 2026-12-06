(() => {
  "use strict";
  const panel = document.querySelector("[data-usb-scanner-test]");
  if (!panel) return;
  const input = panel.querySelector("[data-usb-test-input]");
  const kind = panel.querySelector("[data-usb-test-kind]");
  const output = panel.querySelector("[data-usb-test-status]");
  const compare = (suffix = "") => {
    const expected = kind.value === "ean" ? panel.dataset.expectedEan : panel.dataset.expectedBox;
    const actual = input.value;
    const message = !actual ? panel.dataset.empty : actual === expected ? panel.dataset.match : panel.dataset.mismatch;
    output.textContent = suffix ? message + " " + suffix : message;
  };
  kind.addEventListener("change", () => {
    for (const label of panel.querySelectorAll("[data-usb-test-label]")) {
      label.hidden = label.dataset.usbTestLabel !== kind.value;
    }
    input.value = output.textContent = "";
  });
  input.addEventListener("input", () => { output.textContent = ""; });
  input.addEventListener("keydown", event => {
    if (event.key === "Enter") {
      event.preventDefault();
      compare(panel.dataset.enter);
    } else if (event.key === "Tab" && !event.shiftKey && input.value) {
      compare(panel.dataset.tab);
    }
  });
  panel.querySelector("[data-usb-test-compare]").addEventListener("click", () => compare());
})();
