"use strict";

(() => {
    const input = document.getElementById("location-scan-code");
    const select = document.getElementById("bulk-location");
    const choices = document.getElementById("bulk-location-choices");
    const status = document.getElementById("bulk-status");
    if (!input || !select || !choices || !status) return;
    const tx = (de, en) => window.SimpleOfficeI18n?.text(de, en)
        ?? (document.documentElement.lang === "de" ? de : en);
    let generation = 0;
    let currentRequest;
    let lookedUp = "";
    const key = "simpleoffice-library-location";

    function clearChoices() {
        choices.replaceChildren();
        choices.hidden = true;
    }

    function cancel() {
        ++generation;
        currentRequest?.abort();
        currentRequest = null;
        lookedUp = "";
        clearChoices();
    }

    function remember(value) {
        try {
            if (value) localStorage.setItem(key, value);
            else localStorage.removeItem(key);
        } catch { /* The active location remains valid for this page. */ }
    }

    function choose(locationId, path) {
        if (select.disabled || ![...select.options].some(option => option.value === locationId)) return false;
        select.value = locationId;
        remember(locationId);
        clearChoices();
        status.textContent = tx("Aktiver Lagerort: ", "Active location: ") + path;
        return true;
    }

    input.addEventListener("input", () => {
        cancel();
        if (select.disabled) return;
        select.value = "";
        remember("");
        status.textContent = input.value.trim() ? tx("Regalcode eingeben oder scannen und mit Enter bestätigen.", "Enter or scan a shelf code and confirm with Enter.") : "";
    });
    select.addEventListener("change", cancel);

    async function resolve() {
        if (select.disabled) {
            status.textContent = tx("Die laufende Scan-Sitzung bleibt am gewählten Lagerort. Beende sie, um den Ort zu wechseln.", "The current scan session stays at its selected location. Finish it to change location.");
            return;
        }
        const code = input.value.trim();
        if (code && code === lookedUp) return; // A keyboard scanner can send both Enter and blur.
        cancel();
        select.value = "";
        remember("");
        if (!code) return;
        lookedUp = code;
        const requestId = generation;
        currentRequest = new AbortController();
        status.textContent = tx("Regalcode wird geprüft …", "Checking shelf code …");
        try {
            const url = new URL(input.dataset.resolveUrl, window.location.href);
            if (url.origin !== window.location.origin) throw new Error("Invalid origin");
            url.searchParams.set("code", code);
            const response = await fetch(url, {
                headers: {Accept: "application/json"}, credentials: "same-origin", redirect: "error",
                cache: "no-store", signal: currentRequest.signal,
            });
            const result = await response.json();
            if (requestId !== generation || select.disabled) return;
            if (response.ok && result.found && choose(result.location.location_id, result.path)) return;
            if (response.status === 409 && result.status === "shared" && Array.isArray(result.choices)) {
                for (const candidate of result.choices) {
                    const button = document.createElement("button");
                    button.type = "button";
                    button.className = "btn btn-sm btn-outline-primary me-2 mb-1";
                    button.textContent = candidate.path;
                    button.addEventListener("click", () => {
                        if (requestId === generation) choose(candidate.location_id, candidate.path);
                    });
                    choices.append(button);
                }
                choices.hidden = false;
                status.textContent = tx("Dieser Code gehört zu mehreren Lagerorten. Bitte einen Lagerort wählen.", "This code belongs to multiple locations. Please choose one.");
            } else if (response.status === 409 && result.status === "inactive") {
                status.textContent = tx("Dieser Code ist inaktiv. Bitte einen aktiven Lagerort wählen.", "This code is inactive. Please choose an active location.");
            } else {
                status.textContent = tx("Regalcode nicht gefunden.", "Shelf code not found.");
            }
        } catch {
            if (requestId === generation) {
                status.textContent = tx("Regalcode konnte nicht geprüft werden.", "Could not check the shelf code.");
                lookedUp = "";
            }
        }
    }

    input.addEventListener("change", resolve);
    input.addEventListener("keydown", event => {
        if (event.key === "Enter") {
            event.preventDefault();
            resolve();
        }
    });
})();
