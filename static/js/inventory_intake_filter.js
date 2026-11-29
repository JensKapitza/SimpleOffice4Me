(() => {
  "use strict";
  const controls = document.getElementById("intake-draft-filter");
  const list = document.getElementById("intake-draft-cards");
  if (!controls || !list) return;
  const query = document.getElementById("intake-draft-search");
  const state = document.getElementById("intake-draft-state");
  const reset = controls.querySelector("[data-intake-reset-filter]");
  const status = controls.querySelector("[data-intake-filter-status]");
  if (!query || !state || !reset || !status) return;

  const fold = value => (value || "").normalize("NFKC").toLocaleLowerCase("de");
  const code = value => fold(value).replace(/[\s-]+/g, "");
  const text = (card, selector) => card.querySelector(selector)?.textContent;
  const cards = Array.from(list.querySelectorAll("article[data-intake-draft-state]"), card => ({
    card,
    kind: card.dataset.intakeDraftState,
    title: fold(text(card, "[data-intake-card-title]")),
    barcode: code(text(card, "[data-intake-card-barcode]")),
  }));

  function render() {
    let visible = 0;
    const raw = fold(query.value).trim();
    const digits = code(raw);
    const words = raw ? raw.split(/\s+/) : [];
    for (const {card, kind, title, barcode} of cards) {
      const matchState = !state.value || (state.value === "open" ? kind !== "confirmed" : kind === state.value);
      const matchText = (digits && barcode.includes(digits)) || words.every(word => title.includes(word));
      card.hidden = !(matchState && matchText);
      if (!card.hidden) visible++;
    }
    status.textContent = visible ? `${visible} von ${cards.length} Entwürfen angezeigt.`
      : "Keine Entwürfe passen zur Suche oder zum Filter.";
    reset.disabled = !query.value && !state.value;
  }

  function clear() { query.value = ""; state.value = ""; render(); }
  query.addEventListener("input", render);
  state.addEventListener("change", render);
  reset.addEventListener("click", () => { clear(); query.focus(); });
  window.addEventListener("hashchange", () => {
    const item = cards.find(({card}) => "#" + card.id === window.location.hash)?.card;
    if (item?.hidden) { clear(); item.scrollIntoView(); }
  });
  window.addEventListener("pageshow", render);
  controls.hidden = false;
  render();
})();
