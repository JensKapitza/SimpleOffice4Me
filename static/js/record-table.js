"use strict";

for (const table of document.querySelectorAll("[data-record-view]")) {
    const form = table.querySelector("[data-record-default-form]");
    const preference = form.elements.namedItem("detail");
    const status = form.querySelector("[role=status]");
    const key = "simpleoffice.record-table.detail.v1." + table.dataset.recordView;
    function apply(value) {
        for (const row of table.querySelectorAll("details[data-record-level]")) {
            row.open = value === "detail";
        }
    }
    try {
        const value = localStorage.getItem(key);
        if (value === "detail" || value === "simple") {
            preference.value = value;
            apply(value);
        }
    } catch {
        // A blocked storage backend must not disable native row disclosure.
    }
    form.hidden = false;
    form.addEventListener("submit", (event) => {
        event.preventDefault();
        const value = preference.value === "detail" ? "detail" : "simple";
        apply(value);
        try {
            localStorage.setItem(key, value);
            status.textContent = form.dataset.saved;
        } catch {
            status.textContent = form.dataset.unsaved;
        }
    });
}
