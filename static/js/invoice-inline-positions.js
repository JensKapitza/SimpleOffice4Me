"use strict";

for (const panel of document.querySelectorAll("[data-invoice-inline]")) {
    const disclosure = panel.closest("details");
    const view = panel.closest("[data-record-view]");
    const status = panel.querySelector("[data-position-status]");
    const list = panel.querySelector("[data-position-list]");
    const retry = panel.querySelector("[data-position-retry]");
    const request = panel.querySelector("[data-record-load]");
    let loading = false;
    let loaded = false;

    function positionEntry(item, currency) {
        const node = document.createElement("li");
        const detail = document.createElement("details");
        const summary = document.createElement("summary");
        const text = document.createElement("dl");
        detail.className = "record-table-disclosure";
        summary.textContent = `${item.number}. ${item.description}`;
        for (const [name, value, suffix] of [
            ["quantity", [item.quantity, item.unit].filter(Boolean).join(" "), ""],
            ["unitPrice", item.net_unit_price, currency],
            ["discount", item.discount_percent, "%"],
            ["vat", item.vat_rate, "%"],
            ["net", item.net_total, currency],
            ["gross", item.gross_total, currency],
        ]) {
            if (!value) continue;
            const field = document.createElement("div");
            field.dataset.recordField = name;
            const key = document.createElement("dt");
            key.textContent = panel.dataset[name];
            const val = document.createElement("dd");
            val.textContent = [value, suffix].filter(Boolean).join(" ");
            field.append(key, val);
            text.append(field);
        }
        detail.append(summary, text);
        node.append(detail);
        return node;
    }

    async function load() {
        if (!disclosure.open || loading || loaded) return;
        loading = true;
        retry.hidden = true;
        request.hidden = true;
        status.textContent = panel.dataset.loading;
        try {
            const url = new URL(panel.dataset.url, window.location.href);
            if (url.origin !== window.location.origin) throw new Error("Invalid origin");
            const response = await fetch(url, {
                credentials: "same-origin", redirect: "error", cache: "no-store",
                headers: {Accept: "application/json"},
            });
            if (!response.ok) throw new Error("Invoice positions unavailable");
            const {positions, truncated, currency} = await response.json();
            if (!Array.isArray(positions) || positions.length > 100) throw new Error("Invalid positions");
            const rows = document.createDocumentFragment();
            rows.append(...positions.map(item => positionEntry(item, currency)));
            applyRecordFields(view, rows);
            list.replaceChildren(rows);
            status.textContent = positions.length ? `${panel.dataset.count} ${positions.length}` : panel.dataset.empty;
            if (truncated) status.textContent += " " + panel.dataset.truncated;
            loaded = true;
        } catch {
            status.textContent = panel.dataset.error;
            retry.hidden = false;
        } finally {
            loading = false;
        }
    }

    bindRecordDetail(disclosure, request, load);
    retry.addEventListener("click", load);
}
