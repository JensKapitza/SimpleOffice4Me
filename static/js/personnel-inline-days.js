"use strict";

for (const panel of document.querySelectorAll("[data-personnel-days]")) {
    const disclosure = panel.closest("details");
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
        for (const [label, value] of [
            ["Vertragssoll", duration(day.contract)],
            ["Anwesenheitssoll", duration(day.target)],
            ["Tagessaldo", duration(day.balance, true)],
            ["Pause / erforderlich", duration(day.break) + " / " + duration(day.required_break)],
            ["Abwesenheit berücksichtigt", day.absence ? "Ja" : "Nein"],
            ["Offene Stempelfolge", day.open ? "Ja" : "Nein"],
            ["Gebucht im Gleitzeitkonto", Number.isInteger(day.flex) ? duration(day.flex, true) : "Noch nicht gebucht"],
        ]) {
            const key = document.createElement("dt");
            key.textContent = label;
            const val = document.createElement("dd");
            val.textContent = value;
            body.append(key, val);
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
            list.replaceChildren(...days.map(dayEntry));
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
