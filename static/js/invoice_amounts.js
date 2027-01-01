/* Invoice preview: match the server's decimal, per-position ROUND_HALF_UP. */
const InvoiceAmounts = (() => {
  "use strict";
  const power = n => 10n ** BigInt(n);
  // Python Decimal uses 28 significant digits for quantized stored values.
  const limit = power(28);
  const fits = value => value > -limit && value < limit;
  function decimal(value, boundCanonical = false) {
    const raw = value ?? "";
    const text = String(boundCanonical && raw === "" ? "0" : raw).trim().replace(",", ".");
    if (text.length > 64) return null;
    const match = /^([+-]?)(?:(\d+)(?:\.(\d*))?|\.(\d+))(?:e([+-]?\d+))?$/i.exec(text);
    if (!match) return null;
    const fraction = match[3] ?? match[4] ?? "";
    const exponent = Number(match[5] || 0);
    if (!Number.isInteger(exponent) || Math.abs(exponent) > 32) return null;
    let coefficient = BigInt((match[2] || "0") + fraction) * (match[1] === "-" ? -1n : 1n);
    let scale = fraction.length - exponent;
    if (boundCanonical) {
      // Saved discounts use plain decimal notation; reopening must stay valid.
      while (scale > 0 && coefficient % 10n === 0n) { coefficient /= 10n; scale--; }
      if (scale > 0 && Math.max(String(coefficient).length + 1, scale + 2) > 64) return null;
    }
    return scale < 0 ? [coefficient * power(-scale), 1n] : [coefficient, power(scale)];
  }
  function halfUp(n, d) {
    const sign = n < 0n ? -1n : 1n;
    const absolute = n * sign;
    return sign * ((absolute * 2n + d) / (2n * d));
  }
  function calculate(quantity, price, vat, discount) {
    const q = decimal(quantity), p = decimal(price), v = decimal(vat), d = decimal(discount, true);
    if (!q || !p || !v || !d || q[0] <= 0n || v[0] < 0n || d[0] < 0n || d[0] > 100n * d[1]) return null;
    const milli = halfUp(q[0] * 1000n, q[1]);
    if (milli <= 0n) return null;
    const cents = halfUp(p[0] * 100n, p[1]);
    const vatBasisPoints = halfUp(v[0] * 100n, v[1]);
    if (![milli, cents, vatBasisPoints].every(fits)) return null;
    const net = halfUp(milli * cents * (100n * d[1] - d[0]), 100000n * d[1]);
    const tax = halfUp(net * vatBasisPoints, 10000n);
    if (![net, tax, net + tax].every(fits)) return null;
    return {net, tax, vatBasisPoints};
  }
  function line(...args) {
    const amount = calculate(...args);
    return amount ? {net: amount.net, tax: amount.tax} : null;
  }
  function format(cents, currency) {
    const code = /^[A-Z]{3}$/.test(currency) ? currency : "EUR";
    const negative = cents < 0n, absolute = negative ? -cents : cents;
    const whole = absolute / 100n;
    const signed = negative ? (whole === 0n ? -0 : -whole) : whole;
    const fraction = String(absolute % 100n).padStart(2, "0");
    return new Intl.NumberFormat("de-DE", {style: "currency", currency: code,
      minimumFractionDigits: 2, maximumFractionDigits: 2}).formatToParts(signed)
      .map(part => part.type === "fraction" ? fraction : part.value).join("");
  }
  function render(body, doc, currencyInput) {
    const code = String(currencyInput?.value || "EUR").trim().toUpperCase();
    let net = 0n, tax = 0n, valid = true;
    const groups = new Map();
    for (const row of body.querySelectorAll("tr")) {
      const value = selector => row.querySelector(selector)?.value || "";
      const amount = calculate(value(".line-qty"), value(".line-net"), value(".line-vat"), value(".line-discount"));
      row.querySelector(".line-total").textContent = amount ? format(amount.net, code) : "—";
      if (amount) {
        net += amount.net; tax += amount.tax;
        const group = groups.get(amount.vatBasisPoints) || {net: 0n, tax: 0n};
        group.net += amount.net; group.tax += amount.tax;
        groups.set(amount.vatBasisPoints, group);
      } else valid = false;
    }
    valid = valid && [net, tax, net + tax].every(fits) &&
      [...groups.values()].every(group => [group.net, group.tax].every(fits));
    doc.getElementById("empty-lines").hidden = body.children.length > 0;
    for (const [id, cents] of [["sum-net", net], ["sum-tax", tax], ["sum-gross", net + tax]]) {
      doc.getElementById(id).textContent = valid ? format(cents, code) : "—";
    }
  }
  return {line, format, render};
})();
if (typeof module !== "undefined") module.exports = InvoiceAmounts;
