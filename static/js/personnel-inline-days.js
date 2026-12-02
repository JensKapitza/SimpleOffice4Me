"use strict";

for (const panel of document.querySelectorAll("[data-personnel-days]")) {
    const disclosure = panel.closest("details");
    const view = panel.closest("[data-record-view]");
    const fieldLabels = JSON.parse(panel.dataset.fieldLabels || "{}");
    const status = panel.querySelector("[data-days-status]");
    const list = panel.querySelector("[data-days-list]");
    const retry = panel.querySelector("[data-days-retry]");
    const request = panel.querySelector("[data-record-load]");
    let loading = false;
    let loaded = false;

    function duration(value, signed = false) {
        const abs = Math.abs(value);
        return (value < 0 ? "-" : signed && value > 0 ? "+" : "") +
            Math.floor(abs / 60) + ":" + String(abs % 60).padStart(2, "0") + " h";
    }

    function dayEntry(day) {
        const item = document.createElement("li");
        const detail = document.createElement("details");
        const summary = document.createElement("summary");
        const body = document.createElement("dl");
        detail.className = "record-table-disclosure";
        summary.textContent = `${day.date} · ${duration(day.work)} gearbeitet`;
        for (const [name, value] of [
            ["contract", duration(day.contract)],
            ["target", duration(day.target)],
            ["balance", duration(day.balance, true)],
            ["pause", duration(day.break) + " / " + duration(day.required_break)],
            ["absence", day.absence ? "Ja" : "Nein"],
            ["open", day.open ? "Ja" : "Nein"],
            ["flex", Number.isInteger(day.flex) ? duration(day.flex, true) : "Noch nicht gebucht"],
        ]) {
            appendRecordField(body, name, fieldLabels[name] || name, value);
        }
        detail.append(summary, body);
        item.append(detail);
        return item;
    }

    async function load() {
        if (!disclosure.open || loading || loaded) return;
        loading = true;
        retry.hidden = true;
        request.hidden = true;
        status.textContent = "Tageswerte werden geladen …";
        try {
            const url = new URL(panel.dataset.url, window.location.href);
            if (url.origin !== window.location.origin) throw new Error("Invalid origin");
            const response = await fetch(url, {
                credentials: "same-origin", redirect: "error", cache: "no-store",
                headers: {Accept: "application/json"},
            });
            if (!response.ok) throw new Error("Days unavailable");
            const {days, start, end} = await response.json();
            if (!Array.isArray(days) || days.length > 366) throw new Error("Invalid days");
            const rows = document.createDocumentFragment();
            rows.append(...days.map(dayEntry));
            applyRecordFields(view, rows);
            list.replaceChildren(rows);
            status.textContent = `${days.length} Tage · ${start} bis ${end}`;
            loaded = true;
        } catch {
            status.textContent = "Tageswerte konnten nicht geladen werden.";
            retry.hidden = false;
        } finally {
            loading = false;
        }
    }

    bindRecordDetail(disclosure, request, load);
    retry.addEventListener("click", load);
}
