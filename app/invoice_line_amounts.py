"""Finite decimal amounts for invoice lines and shared money parsing."""
from collections import defaultdict
from decimal import Decimal, DecimalException, ROUND_HALF_UP, localcontext
import re
from typing import Any

MONEY = Decimal("0.01")
QTY = Decimal("0.001")


def _finite_decimal(value: Any, field: str) -> Decimal:
    try:
        number = Decimal(str(value or "0").strip().replace(",", "."))
    except DecimalException as exc:
        raise ValueError(f"invalid {field}") from exc
    if not number.is_finite():
        raise ValueError(f"invalid {field}")
    return number


def _quantized(number: Decimal, unit: Decimal, field: str) -> Decimal:
    try:
        return number.quantize(unit, rounding=ROUND_HALF_UP)
    except DecimalException as exc:
        raise ValueError(f"invalid {field}") from exc


def money(value: Any, field: str = "amount") -> Decimal:
    return _quantized(_finite_decimal(value, field), MONEY, field)


def quantity(value: Any) -> Decimal:
    return _rounded_quantity(_finite_decimal(value, "quantity"))


def _rounded_quantity(number: Decimal) -> Decimal:
    if number <= 0:
        raise ValueError("quantity must be greater than zero")
    rounded = _quantized(number, QTY, "quantity").normalize()
    if rounded <= 0:
        raise ValueError("quantity must be greater than zero after rounding")
    return rounded


def format_line_discount(rebate: Decimal) -> str:
    """Store the exact discount without context-dependent Decimal.normalize()."""
    if not rebate:
        return "0"
    text = format(rebate, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _line_decimal(value: Any, field: str) -> Decimal:
    text = str(value if value is not None else "").strip().replace(",", ".")
    # Match the preview's bounded decimal representation, before doing arithmetic.
    if len(text) > 64:
        raise ValueError(f"invalid {field}")
    match = re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE]([+-]?[0-9]+))?", text)
    if not match or abs(int(match.group(1) or "0")) > 32:
        raise ValueError(f"invalid {field}")
    return _finite_decimal(text, field)


def _line_rebate(discount: Any, line_number: int) -> Decimal:
    field = f"invoice line {line_number}: discount percent"
    rebate = _line_decimal("0" if discount is None or discount == "" else discount, field)
    if rebate < 0 or rebate > 100:
        raise ValueError(f"invoice line {line_number}: discount must be between 0 and 100 percent")
    if len(format_line_discount(rebate)) > 64:
        raise ValueError(f"invalid {field}")
    return rebate


def calculate_line_amounts(qty, price, vat, discount, line_number):
    """Keep the existing per-line rounding; reject non-finite/out-of-range input."""
    units = _rounded_quantity(_line_decimal(qty, "quantity"))
    net_price = _quantized(_line_decimal(price, "net unit price"), MONEY, "net unit price")
    raw_vat = _line_decimal(vat, "VAT rate")
    if raw_vat < 0:
        raise ValueError("VAT rate must not be negative")
    vat_rate = _quantized(raw_vat, MONEY, "VAT rate").copy_abs()
    rebate = _line_rebate(discount, line_number)
    try:
        with localcontext() as ctx:
            # Three quantized operands plus the bounded discount scale (at most
            # 96 fractional digits) fit without premature intermediate rounding.
            ctx.prec = 3 * ctx.prec + 100
            net = (net_price * units * (Decimal("1") - rebate / Decimal("100"))).quantize(MONEY, rounding=ROUND_HALF_UP)
            tax = (net * vat_rate / Decimal("100")).quantize(MONEY, rounding=ROUND_HALF_UP)
            gross = net + tax
        # Validate each final amount at the original storage precision.
        net, tax, gross = (value.quantize(MONEY, rounding=ROUND_HALF_UP) for value in (net, tax, gross))
    except DecimalException as exc:
        raise ValueError(f"invoice line {line_number}: amount out of range") from exc
    return units, net_price, vat_rate, rebate, net, tax, gross


def invoice_totals(lines: list[dict[str, Any]]) -> dict[str, Any]:
    """Sum rounded lines exactly, then validate the stored monetary precision."""
    try:
        with localcontext() as ctx:
            # Each line already fits the caller's precision. Allow extra digits
            # for the sum of all lines and for net + tax before cancellation.
            ctx.prec += len(str(max(1, len(lines)))) + 1
            net = tax = Decimal("0")
            grouped = defaultdict(lambda: (Decimal("0"), Decimal("0")))
            for line in lines:
                rate = Decimal(line["vat_rate"])
                line_net, line_tax = Decimal(line["net_total"]), Decimal(line["tax_total"])
                net += line_net
                tax += line_tax
                basis, amount = grouped[rate]
                grouped[rate] = (basis + line_net, amount + line_tax)
            gross = net + tax
        # Back in the normal context: reject amounts that cannot be stored.
        groups = {format(rate, "f"): {"basis": f"{basis.quantize(MONEY):.2f}",
                                      "tax": f"{amount.quantize(MONEY):.2f}"}
                  for rate, (basis, amount) in grouped.items()}
        gross_text = f"{gross.quantize(MONEY):.2f}"
        return {"net": f"{net.quantize(MONEY):.2f}", "tax": f"{tax.quantize(MONEY):.2f}",
                "gross": gross_text, "due": gross_text, "vat_groups": groups}
    except DecimalException as exc:
        raise ValueError("invoice total out of range") from exc
