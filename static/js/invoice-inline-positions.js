"use strict";

for (const panel of document.querySelectorAll("[data-invoice-inline]")) {
    const disclosure = panel.closest("details");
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
        for (const [label, value, suffix] of [
            [panel.dataset.quantity, [item.quantity, item.unit].filter(Boolean).join(" "), ""],
            [panel.dataset.unitPrice, item.net_unit_price, currency],
            [panel.dataset.discount, item.discount_percent, "%"],
            [panel.dataset.vat, item.vat_rate, "%"],
            [panel.dataset.net, item.net_total, currency],
            [panel.dataset.gross, item.gross_total, currency],
        ]) {
            if (!value) continue;
            const key = document.createElement("dt");
            key.textContent = label;
            const val = document.createElement("dd");
            val.textContent = [value, suffix].filter(Boolean).join(" ");
            text.append(key, val);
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
            list.replaceChildren(...positions.map(item => positionEntry(item, currency)));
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
