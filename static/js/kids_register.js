(() => {
  "use strict";
  const root = document.querySelector("[data-kids-register]");
  if (!root) return;

  const products = [...root.querySelectorAll("[data-register-add]")];
  const rows = [...root.querySelectorAll("[data-register-row]")];
  const [finish, clear, next] = ["finish", "clear", "next"].map(
    (action) => root.querySelector("[data-register-" + action + "]")
  );
  const fieldset = root.querySelector("[data-register-controls]");
  const shortcuts = root.querySelector("[data-register-shortcuts]");
  const number = root.querySelector("[data-register-number]");
  const status = root.querySelector("[data-register-status]");
  const total = root.querySelector("[data-register-total]");
  const lang = root.dataset.language === "en" ? "en" : "de";
  const copy = lang === "en"
    ? { empty: "Empty receipt", open: "Open receipt", full: "Receipt has 12 items", closed: "Receipt finished" }
    : { empty: "Bon ist leer", open: "Bon ist offen", full: "Bon hat 12 Artikel", closed: "Bon abgeschlossen" };
  const money = new Intl.NumberFormat(lang === "en" ? "en-IE" : "de-DE", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });
  const price = products.map((button) => Number(button.dataset.registerAdd));
  const counts = products.map(() => 0);
  let receipt = 1;
  let closed = false;
  let keyboard = false;
  const maxItems = 12;
  const count = () => counts.reduce((sum, quantity) => sum + quantity, 0);

  function render() {
    const quantity = count();
    rows.forEach((row, i) => {
      row.hidden = !counts[i];
      row.querySelector("[data-register-quantity]").textContent = String(counts[i]);
      row.querySelector("[data-register-line-total]").textContent = money.format(counts[i] * price[i]);
    });
    number.textContent = String(receipt);
    total.textContent = money.format(counts.reduce((sum, value, i) => sum + value * price[i], 0));
    status.textContent = closed ? copy.closed : quantity >= maxItems ? copy.full : quantity ? copy.open : copy.empty;
    const unavailable = closed || quantity >= maxItems;
    products.forEach((button) => button.setAttribute("aria-disabled", String(unavailable)));
    finish.disabled = clear.disabled = closed || !quantity;
    next.disabled = !closed;
    shortcuts.hidden = !keyboard;
    products.forEach((button) => {
      button.querySelector("[data-register-key]").hidden = !keyboard;
      if (keyboard) button.setAttribute("aria-keyshortcuts", button.dataset.registerKeyCode);
      else button.removeAttribute("aria-keyshortcuts");
    });
  }

  function add(i) {
    if (closed || count() >= maxItems) return;
    counts[i] += 1;
    render();
  }

  products.forEach((button, i) => button.addEventListener("click", () => add(i)));
  fieldset.addEventListener("keydown", (event) => {
    if (!keyboard || closed || event.defaultPrevented || event.repeat || event.isComposing ||
        event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
        event.target.matches("input:not([type=radio]), textarea, select, [contenteditable]")) return;
    const index = products.findIndex((button) => button.dataset.registerKeyCode === event.key);
    if (index < 0) return;
    event.preventDefault();
    add(index);
  });
  root.querySelectorAll("[data-register-mode]").forEach((input) => {
    input.addEventListener("change", () => {
      if (!input.checked) return;
      keyboard = input.value === "keyboard";
      render();
    });
  });
  clear.addEventListener("click", () => {
    if (closed || !count()) return;
    counts.fill(0);
    render();
    products[0].focus();
  });
  finish.addEventListener("click", () => {
    if (closed || !count()) return;
    closed = true;
    render();
    next.focus();
  });
  next.addEventListener("click", () => {
    if (!closed) return;
    receipt += 1;
    counts.fill(0);
    closed = false;
    render();
    products[0].focus();
  });
  // Browsers may restore radio state from history; preserve that visible choice.
  keyboard = root.querySelector('[data-register-mode][value="keyboard"]').checked;
  render();
  fieldset.disabled = false;
})();
