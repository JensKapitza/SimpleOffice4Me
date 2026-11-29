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
  const controls = picker.querySelector("[data-calendar-filter-controls]");
  const filter = picker.querySelector("#managed-calendar-filter");
  const filterStatus = picker.querySelector("#managed-calendar-filter-status");
  const clear = picker.querySelector("[data-managed-calendars-clear]");
  const rows = Array.from(picker.querySelectorAll("[data-managed-calendar-row]"), row => ({
    row, input: row.querySelector("[data-managed-calendar]"),
  })).filter(({input}) => input);
  const fold = value => value.normalize("NFC").toLocaleLowerCase(english ? "en" : "de");
  let nativeReady = false;
  function updateFilter() {
    if (!filter || !filterStatus) return;
    const query = fold(filter.value.trim());
    let matched = 0;
    let outside = 0;
    for (const {row, input} of rows) {
      const match = fold(input.dataset.calendarLabel || "").includes(query);
      if (match) matched++;
      if (!match && input.checked) outside++;
      // Keep selected rows visible and removable, even outside the search.
      row.hidden = !match && !input.checked;
    }
    filterStatus.textContent = !query ? "" : text(
      `${matched} Treffer. ${outside} weitere ausgewählte Kalender bleiben sichtbar.`,
      `${matched} matches. ${outside} other selected calendars remain visible.`);
  }
  function update() {
    const count = picker.querySelectorAll("[data-managed-calendar]:checked").length;
    button.disabled = !nativeReady || count === 0 || count > maximum;
    if (clear) clear.disabled = count === 0;
    updateFilter();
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
  if (controls && filter && clear && filterStatus) {
    controls.hidden = false;
    filter.addEventListener("input", updateFilter);
    clear.addEventListener("click", () => {
      for (const {input} of rows) input.checked = false;
      update();
      filter.focus();
    });
  }
  picker.addEventListener("change", update);
  window.addEventListener("simpleoffice:device-sync-ready", () => { nativeReady = true; update(); });
  window.addEventListener("pageshow", update);
  update();
})();
