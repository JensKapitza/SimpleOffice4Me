"""Finite decimal amounts for invoice lines and shared money parsing."""
from decimal import Decimal, DecimalException, ROUND_HALF_UP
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
    number = _finite_decimal(value, "quantity")
    if number <= 0:
        raise ValueError("quantity must be greater than zero")
    rounded = _quantized(number, QTY, "quantity").normalize()
    if rounded <= 0:
        raise ValueError("quantity must be greater than zero after rounding")
    return rounded


def calculate_line_amounts(qty, price, vat, discount, line_number):
    """Keep the existing per-line rounding; reject non-finite/out-of-range input."""
    units = quantity(qty)
    net_price = money(price, "net unit price")
    vat_rate = money(vat, "VAT rate")
    if vat_rate < 0:
        raise ValueError("VAT rate must not be negative")
    rebate = _finite_decimal(discount, f"invoice line {line_number}: discount percent")
    if rebate < 0 or rebate > 100:
        raise ValueError(f"invoice line {line_number}: discount must be between 0 and 100 percent")
    try:
        net = (net_price * units * (Decimal("1") - rebate / Decimal("100"))).quantize(MONEY, rounding=ROUND_HALF_UP)
        tax = (net * vat_rate / Decimal("100")).quantize(MONEY, rounding=ROUND_HALF_UP)
        gross = (net + tax).quantize(MONEY, rounding=ROUND_HALF_UP)
    except DecimalException as exc:
        raise ValueError(f"invoice line {line_number}: amount out of range") from exc
    return units, net_price, vat_rate, rebate, net, tax, gross
