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
  // Capture stores ISBN-10 as ISBN-13. Only a complete, valid ISBN-10
  // adds an exact alias; ordinary title and partial barcode search stay unchanged.
  function isbn13Alias(value) {
    if (!/^\d{9}[\dx]$/.test(value)) return "";
    let sum = 0;
    for (let i = 0; i < 10; i++) sum += (10 - i) * (value[i] === "x" ? 10 : Number(value[i]));
    if (sum % 11 !== 0) return "";
    const prefix = "978" + value.slice(0, 9);
    let checksum = 0;
    for (let i = 0; i < 12; i++) checksum += Number(prefix[i]) * (i % 2 ? 3 : 1);
    return prefix + (10 - checksum % 10) % 10;
  }
  const text = (card, selector) => card.querySelector(selector)?.textContent;
  const currentCards = () => Array.from(list.querySelectorAll("article[data-intake-draft-state]"), card => ({
    card,
    kind: card.dataset.intakeDraftState,
    title: fold(text(card, "[data-intake-card-title]")),
    barcode: code(text(card, "[data-intake-card-barcode]")),
  }));

  function render() {
    const cards = currentCards();
    let visible = 0;
    const raw = fold(query.value).trim();
    const digits = code(raw);
    const alias = isbn13Alias(digits);
    const words = raw ? raw.split(/\s+/) : [];
    for (const {card, kind, title, barcode} of cards) {
      const matchState = !state.value || (state.value === "open" ? kind !== "confirmed" : kind === state.value);
      const matchText = (digits && barcode.includes(digits)) || (alias && barcode === alias)
        || words.every(word => title.includes(word));
      card.hidden = !(matchState && matchText);
      if (!card.hidden) visible++;
    }
    status.textContent = visible ? `${visible} von ${cards.length} Entwürfen angezeigt.`
      : "Keine Entwürfe passen zur Suche oder zum Filter.";
    reset.disabled = !query.value && !state.value;
  }

  function clear() { query.value = ""; state.value = ""; render(); }
  list.addEventListener("intake:open-card", event => {
    if (event.target.parentElement === list && event.target.hidden) clear();
  });
  query.addEventListener("input", render);
  state.addEventListener("change", render);
  list.addEventListener("intake:cards-changed", render);
  reset.addEventListener("click", () => { clear(); query.focus(); });
  function revealLinkedDraft() {
    const item = currentCards().find(({card}) => "#" + card.id === window.location.hash)?.card;
    if (item?.hidden) { clear(); item.scrollIntoView(); }
  }
  function restoreView() {
    render();
    // A reload or history restore can start with the new draft's fragment
    // already set and reflected form values, without dispatching hashchange.
    revealLinkedDraft();
  }
  window.addEventListener("hashchange", revealLinkedDraft);
  window.addEventListener("pageshow", restoreView);
  controls.hidden = false;
  restoreView();
})();
