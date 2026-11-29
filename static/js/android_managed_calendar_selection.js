(() => {
  "use strict";
  const page = document.getElementById("android-device-sources");
  const picker = page?.querySelector("[data-managed-calendar-picker]");
  const button = page?.querySelector('[data-managed-source="calendar"]');
  const state = page?.querySelector("#managed-calendar-selection");
  const maximum = Number(picker?.dataset.maxCalendars);
  if (!picker || !button || !state || !Number.isSafeInteger(maximum) || maximum < 1) return;
  const english = page.querySelector("[data-device-source-status]")?.dataset.english === "1";
  const text = (de, en) => english ? en : de;
  let nativeReady = false;
  function update() {
    const count = picker.querySelectorAll("[data-managed-calendar]:checked").length;
    button.disabled = !nativeReady || count === 0 || count > maximum;
    if (!picker.querySelector("[data-managed-calendar]")) {
      state.textContent = text("Keine Kalender verfügbar.", "No calendars available.");
    } else if (count === 0) {
      state.textContent = text("Wähle mindestens einen Kalender.", "Choose at least one calendar.");
    } else if (count > maximum) {
      state.textContent = text(
        `${count} gewählt. Wähle höchstens ${maximum} Kalender.`,
        `${count} selected. Choose at most ${maximum} calendars.`);
    } else {
      state.textContent = text(`${count} von höchstens ${maximum} gewählt.`, `${count} selected (up to ${maximum}).`);
    }
  }
  picker.addEventListener("change", update);
  window.addEventListener("simpleoffice:device-sync-ready", () => { nativeReady = true; update(); });
  window.addEventListener("pageshow", update);
  update();
})();
