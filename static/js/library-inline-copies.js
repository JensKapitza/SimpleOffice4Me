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
    const withPhotos = panel.hasAttribute("data-copy-photos");
    const en = withPhotos && document.documentElement.lang === "en";
    const conditionEnglish = new Map([
        ["new", "New"], ["used", "Used"], ["defective", "Defective"],
        ["in_repair", "Under repair"], ["retired", "Retired"],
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
        item.dataset.copyObject = copy.object_id;
        header.textContent = `#${copy.display_id || "?"} · ${copy.location || (en ? "Unassigned" : "Nicht zugeordnet")}`;
        const condition = (en ? conditionEnglish : conditionNames).get(copy.condition);
        body.textContent = en ? `Condition: ${condition || "Not recorded"}` : `Zustand: ${condition || "Nicht erfasst"}`;
        body.className = "mb-1";
        link.href = localUrl(panel.dataset.detailUrl.replace(emptyId, copy.object_id)).href;
        link.textContent = en ? "Open inventory record" : "Inventareintrag öffnen";
        detail.append(header, body);
        if (withPhotos && typeof copy.photo_url === "string") {
            const photoUrl = localUrl(copy.photo_url);
            detail.addEventListener("toggle", function showPhoto() {
                if (!detail.open) return;
                detail.removeEventListener("toggle", showPhoto);
                const image = document.createElement("img");
                image.alt = en ? `Inventory photo #${copy.display_id}` : `Inventarfoto #${copy.display_id}`;
                image.width = 160;
                image.className = "img-thumbnail d-block mb-1";
                image.decoding = "async";
                image.addEventListener("error", () => {
                    const status = document.createElement("p");
                    status.className = "mb-1";
                    status.textContent = en ? "Photo unavailable." : "Foto nicht verfügbar.";
                    image.replaceWith(status);
                }, {once: true});
                image.src = photoUrl.href;
                link.before(image);
            });
        }
        detail.append(link);
        item.append(detail);
        return item;
    }

    async function loadCopies() {
        if (loaded || pending || !disclosure.open || panel.hidden) return;
        pending = true;
        retry.hidden = true;
        request.hidden = true;
        status.textContent = en ? "Loading copies …" : "Exemplare werden geladen …";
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
            if (withPhotos && rows.length === 0) {
                status.textContent = en ? "No individually tracked copies." : "Keine einzeln erfassten Exemplare.";
            } else {
                status.textContent = en ? (rows.length === 1 ? "1 copy" : `${rows.length} copies`) :
                    (rows.length === 1 ? "1 Exemplar" : `${rows.length} Exemplare`);
            }
            loaded = true;
        } catch {
            status.textContent = en ? "Could not load copies." : "Exemplare konnten nicht geladen werden.";
            retry.hidden = false;
        } finally {
            pending = false;
        }
    }
    bindRecordDetail(disclosure, request, loadCopies);
    retry.addEventListener("click", loadCopies);
}
