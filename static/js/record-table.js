"use strict";

const recordFieldSelections = new WeakMap();

for (const table of document.querySelectorAll("[data-record-view]")) {
    const form = table.querySelector("[data-record-default-form]");
    const preference = form.elements.namedItem("detail");
    const status = form.querySelector("[role=status]");
    const key = "simpleoffice.record-table.detail.v1." + table.dataset.recordView;
    function apply(value) {
        for (const row of table.querySelectorAll("details[data-record-level]")) {
            const wantsOpen = value === "detail";
            if (row.dataset?.recordLazy !== undefined) {
                if (!wantsOpen) delete row.dataset.recordPassive;
                else if (!row.open) row.dataset.recordPassive = "";
            }
            row.open = wantsOpen;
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
    configureRecordFields(table);
    form.querySelector("[data-record-apply]")?.addEventListener("click", () => {
        apply(preference.value === "detail" ? "detail" : "simple");
        status.textContent = form.dataset.applied;
    });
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

function configureRecordFields(table) {
    const panel = table.querySelector("[data-record-fields-panel]");
    if (!panel) return;
    const form = panel.querySelector("[data-record-fields-form]");
    const inputs = Array.from(form.querySelectorAll('input[name="detail_field"]'));
    const status = form.querySelector("[role=status]");
    const key = "simpleoffice.record-table.fields.v2." + table.dataset.recordView;
    const previousKey = "simpleoffice.record-table.fields.v1." + table.dataset.recordView;
    const defaults = inputs.filter(input => input.defaultChecked).map(input => input.value);

    function apply(fields) {
        const chosen = new Set(fields);
        recordFieldSelections.set(table, chosen);
        for (const input of inputs) input.checked = chosen.has(input.value);
        applyRecordFields(table, table);
    }

    function save(fields) {
        apply(fields);
        try {
            localStorage.setItem(key, JSON.stringify(fields));
            status.textContent = form.dataset.saved;
        } catch {
            status.textContent = form.dataset.unsaved;
        }
    }

    try {
        const current = localStorage.getItem(key);
        const stored = JSON.parse(current ?? localStorage.getItem(previousKey) ?? "null");
        if (Array.isArray(stored) && stored.every(value => typeof value === "string")) {
            const available = new Set(inputs.map(input => input.value));
            const chosen = stored.filter(value => available.has(value));
            // An option may disappear after an update or a change in table scope.
            // Keep surviving choices without rewriting the saved preference.
            if (chosen.length || !stored.length) {
                const addedDefaults = current == null
                    ? inputs.filter(input => input.defaultChecked && input.dataset?.recordNewField !== undefined)
                        .map(input => input.value)
                    : [];
                apply([...chosen, ...addedDefaults]);
            }
        }
    } catch {
        // Invalid or unavailable preferences leave the rendered default intact.
    }
    form.addEventListener("submit", (event) => {
        event.preventDefault();
        save(inputs.filter(input => input.checked).map(input => input.value));
    });
    form.querySelector("[data-record-fields-reset]").addEventListener("click", () => save(defaults));
    panel.hidden = false;
}

function appendRecordField(list, name, label, value) {
    const field = document.createElement("div");
    field.dataset.recordField = name;
    const key = document.createElement("dt");
    key.textContent = label;
    const val = document.createElement("dd");
    val.textContent = value;
    field.append(key, val);
    list.append(field);
}

// Lazy content joins the same saved selection without resetting the form.
function applyRecordFields(table, content) {
    const chosen = recordFieldSelections.get(table);
    if (!chosen) return;
    for (const field of content.querySelectorAll("[data-record-field]")) {
        field.hidden = !chosen.has(field.dataset.recordField);
    }
    for (const group of content.querySelectorAll("[data-record-fields-group]")) {
        group.hidden = Array.from(group.querySelectorAll("[data-record-field]")).every(field => field.hidden);
    }
}

// The saved detail level may open many rows. Opening them as a preset never
// fans out data requests; a user can load one row or reopen it manually.
function bindRecordDetail(disclosure, request, load) {
    request.hidden = false;
    disclosure.addEventListener("toggle", () => {
        if (!disclosure.open) {
            delete disclosure.dataset.recordPassive;
            return;
        }
        if (disclosure.dataset.recordPassive === undefined) load();
    });
    request.addEventListener("click", load);
}
