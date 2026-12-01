"use strict";

for (const panel of document.querySelectorAll("[data-book-copy-inline]")) {
    const disclosure = panel.closest("details");
    const status = panel.querySelector("[data-copy-status]");
    const list = panel.querySelector("[data-copy-list]");
    const retry = panel.querySelector("[data-copy-retry]");
    const request = panel.querySelector("[data-record-load]");
    const emptyId = "00000000-0000-0000-0000-000000000000";
    const validId = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/;
    const conditionNames = new Map([
        ["new", "Neu"], ["used", "Gebraucht"], ["defective", "Defekt"],
        ["in_repair", "In Reparatur"], ["retired", "Ausgesondert"],
    ]);
    let loaded = false;
    let pending = false;

    function localUrl(path) {
        const url = new URL(path, window.location.href);
        if (url.origin !== window.location.origin) throw new Error("Invalid origin");
        return url;
    }

    function copyRow(copy) {
        if (!copy || typeof copy.object_id !== "string" || !validId.test(copy.object_id)) {
            throw new Error("Invalid copy");
        }
        const item = document.createElement("li");
        const detail = document.createElement("details");
        const header = document.createElement("summary");
        const body = document.createElement("p");
        const link = document.createElement("a");
        detail.className = "record-table-disclosure";
        header.textContent = `#${copy.display_id || "?"} · ${copy.location || "Nicht zugeordnet"}`;
        body.textContent = `Zustand: ${conditionNames.get(copy.condition) || "Nicht erfasst"}`;
        body.className = "mb-1";
        link.href = localUrl(panel.dataset.detailUrl.replace(emptyId, copy.object_id)).href;
        link.textContent = "Inventareintrag öffnen";
        detail.append(header, body, link);
        item.append(detail);
        return item;
    }

    async function loadCopies() {
        if (loaded || pending || !disclosure.open) return;
        pending = true;
        retry.hidden = true;
        request.hidden = true;
        status.textContent = "Exemplare werden geladen …";
        try {
            const response = await fetch(localUrl(panel.dataset.copiesUrl), {
                headers: {Accept: "application/json"},
                credentials: "same-origin",
                redirect: "error",
                cache: "no-store",
            });
            if (!response.ok) throw new Error("Could not load copies");
            const result = await response.json();
            if (!result.ok || !Array.isArray(result.copies) || result.copies.length > 500 ||
                result.count !== result.copies.length) throw new Error("Invalid copies");
            const rows = result.copies.map(copyRow);
            list.replaceChildren(...rows);
            status.textContent = rows.length === 1 ? "1 Exemplar" : `${rows.length} Exemplare`;
            loaded = true;
        } catch {
            status.textContent = "Exemplare konnten nicht geladen werden.";
            retry.hidden = false;
        } finally {
            pending = false;
        }
    }
    bindRecordDetail(disclosure, request, loadCopies);
    retry.addEventListener("click", loadCopies);
}
