"""Bounded local reading copy of core XRechnung fields; not a validator."""
from __future__ import annotations

import re
import textwrap
import time
from datetime import date
from pathlib import Path
from unicodedata import category
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import parse
from defusedxml.common import DefusedXmlException

from .einvoice_release import CII_NAMESPACES

UBL = "urn:oasis:names:specification:ubl:schema:xsd:"
NS = {
    **CII_NAMESPACES,
    "cbc": UBL + "CommonBasicComponents-2",
    "cac": UBL + "CommonAggregateComponents-2",
}
XRECHNUNG = "urn:cen.eu:en16931:2017#compliant#urn:xeinkauf.de:kosit:xrechnung_3.0"
MAX_XML_BYTES = 2 * 1024 * 1024
MAX_LINES = 500


def _text(root, path: str, *, required: bool = True) -> str:
    nodes = root.findall(path, NS)
    if not nodes and not required:
        return ""
    if len(nodes) != 1 or len(nodes[0]):
        raise ValueError("ambiguous or missing invoice field")
    value = " ".join((nodes[0].text or "").split())
    if (required and not value) or len(value) > 4000 or any(
        category(char).startswith("C") for char in value
    ):
        raise ValueError("invalid invoice print field")
    # Standard PDF font encoding: fail instead of silently substituting glyphs.
    value.encode("cp1252")
    return value


def _number(root, path: str) -> str:
    value = _text(root, path)
    if not re.fullmatch(r"[+-]?[0-9]{1,28}(?:\.[0-9]{1,12})?", value):
        raise ValueError("invalid invoice amount or quantity")
    return value


def _issue_date(value: str, *, compact: bool = False) -> str:
    if compact:
        if not re.fullmatch(r"[0-9]{8}", value):
            raise ValueError("invalid invoice date")
        value = f"{value[:4]}-{value[4:6]}-{value[6:]}"
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("invalid invoice date")
    return date.fromisoformat(value).isoformat()


def _ubl(root, *, credit: bool):
    if _text(root, "cbc:CustomizationID") != XRECHNUNG:
        raise ValueError("unsupported UBL profile")
    name = "cac:Party/cac:PartyLegalEntity/cbc:RegistrationName"
    qty = "cbc:CreditedQuantity" if credit else "cbc:InvoicedQuantity"
    lines = root.findall("cac:CreditNoteLine" if credit else "cac:InvoiceLine", NS)
    if not 1 <= len(lines) <= MAX_LINES:
        raise ValueError("invoice exceeds print position limit")
    totals = "cac:LegalMonetaryTotal/cbc:"
    return (
        _text(root, "cbc:ID"), _issue_date(_text(root, "cbc:IssueDate")), "Gutschrift" if credit else "Rechnung",
        _text(root, "cac:AccountingSupplierParty/" + name),
        _text(root, "cac:AccountingCustomerParty/" + name), _text(root, "cbc:DocumentCurrencyCode"),
        [_number(root, totals + key) for key in ("TaxExclusiveAmount", "TaxInclusiveAmount", "PayableAmount")],
        [(_text(line, "cbc:ID"), _text(line, "cac:Item/cbc:Name"),
          _text(line, "cac:Item/cbc:Description", required=False),
          _number(line, qty), line.find(qty, NS).get("unitCode", ""),
          _number(line, "cbc:LineExtensionAmount")) for line in lines],
    )


def _cii(root):
    if _text(root, "rsm:ExchangedDocumentContext/ram:GuidelineSpecifiedDocumentContextParameter/ram:ID") != XRECHNUNG:
        raise ValueError("unsupported CII profile")
    header = "rsm:ExchangedDocument/ram:"
    trans = "rsm:SupplyChainTradeTransaction/"
    agreement = trans + "ram:ApplicableHeaderTradeAgreement/ram:"
    settlement = trans + "ram:ApplicableHeaderTradeSettlement/ram:"
    sums = settlement + "SpecifiedTradeSettlementHeaderMonetarySummation/ram:"
    product = "ram:SpecifiedTradeProduct/ram:"
    qty = "ram:SpecifiedLineTradeDelivery/ram:BilledQuantity"
    lines = root.findall(trans + "ram:IncludedSupplyChainTradeLineItem", NS)
    if not 1 <= len(lines) <= MAX_LINES:
        raise ValueError("invoice exceeds print position limit")
    code = _text(root, header + "TypeCode")
    if not re.fullmatch(r"[0-9]{3}", code):
        raise ValueError("unsupported invoice type")
    date_path = header + "IssueDateTime/udt:DateTimeString"
    issue = _issue_date(_text(root, date_path), compact=True)
    if root.find(date_path, NS).get("format") != "102":
        raise ValueError("unsupported invoice date format")
    return (
        _text(root, header + "ID"), issue, {"380": "Rechnung", "381": "Gutschrift"}.get(code, f"Beleg (Typ {code})"),
        _text(root, agreement + "SellerTradeParty/ram:Name"),
        _text(root, agreement + "BuyerTradeParty/ram:Name"),
        _text(root, settlement + "InvoiceCurrencyCode"),
        [_number(root, sums + key) for key in ("TaxBasisTotalAmount", "GrandTotalAmount", "DuePayableAmount")],
        [(_text(line, "ram:AssociatedDocumentLineDocument/ram:LineID"), _text(line, product + "Name"),
          _text(line, product + "Description", required=False),
          _number(line, qty), line.find(qty, NS).get("unitCode", ""),
          _number(line, "ram:SpecifiedLineTradeSettlement/ram:SpecifiedTradeSettlementLineMonetarySummation/ram:LineTotalAmount"))
         for line in lines],
    )


def _invoice_root(source):
    try:
        return parse(source, forbid_dtd=True, forbid_entities=True, forbid_external=True).getroot()
    except (ParseError, DefusedXmlException, LookupError) as exc:
        raise ValueError("invoice XML is not readable") from exc


def _invoice_fields(root):
    if root.tag == f"{{{UBL}Invoice-2}}Invoice":
        fields = _ubl(root, credit=False)
    elif root.tag == f"{{{UBL}CreditNote-2}}CreditNote":
        fields = _ubl(root, credit=True)
    elif root.tag == f"{{{NS['rsm']}}}CrossIndustryInvoice":
        fields = _cii(root)
    else:
        raise ValueError("unsupported invoice format")
    return fields


def invoice_identity(source) -> tuple[str, str, str, str, str, str]:
    """Identity from bounded XRechnung input, not a financial validation."""
    reference, issue, _, seller, buyer, currency, totals, _ = _invoice_fields(_invoice_root(source))
    return reference, issue, seller, buyer, currency, totals[1]


def invoice_tax_totals(source) -> tuple[tuple[str, str, str, str, str, str], str, str]:
    """Read declared document-currency net and VAT without estimating a rate."""
    root = _invoice_root(source)
    reference, issue, _, seller, buyer, currency, totals, _ = _invoice_fields(root)
    if root.tag == f"{{{NS['rsm']}}}CrossIndustryInvoice":
        path = ("rsm:SupplyChainTradeTransaction/ram:ApplicableHeaderTradeSettlement/"
                "ram:SpecifiedTradeSettlementHeaderMonetarySummation/ram:TaxTotalAmount")
    else:
        path = "cac:TaxTotal/cbc:TaxAmount"
        for key in ("TaxExclusiveAmount", "TaxInclusiveAmount"):
            element = root.find(f"cac:LegalMonetaryTotal/cbc:{key}", NS)
            if element is None or element.get("currencyID") != currency:
                raise ValueError("unmatched invoice total currency")
    nodes = [node for node in root.findall(path, NS) if node.get("currencyID") == currency]
    tax = (nodes[0].text or "").strip() if len(nodes) == 1 and not len(nodes[0]) else ""
    if any(not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,2})?", amount) for amount in (totals[0], totals[1], tax)):
        raise ValueError("missing, ambiguous or non-cent totals in invoice currency")
    return (reference, issue, seller, buyer, currency, totals[1]), totals[0], tax


def _invoice_rows(path: Path):
    with path.open("rb") as source:
        if path.stat().st_size > MAX_XML_BYTES:
            raise ValueError("invoice exceeds XML print limit")
        fields = _invoice_fields(_invoice_root(source))
    reference, issue, title, seller, buyer, currency, totals, positions = fields
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("invalid invoice currency")
    yield f"{title}: {reference}"
    yield f"Ausgestellt: {issue}"
    yield f"Verkäufer: {seller}"
    yield f"Käufer: {buyer}"
    yield ""
    for label, amount in zip(("Netto gesamt", "Brutto gesamt", "Zahlbetrag"), totals, strict=True):
        yield f"{label}: {amount} {currency}"
    yield ""
    yield "Positionen (Nettobeträge laut XML)"
    for line_id, name, details, quantity, unit, amount in positions:
        if not re.fullmatch(r"[A-Za-z0-9]{1,4}", unit):
            raise ValueError("invalid invoice quantity unit")
        yield f"{line_id}. {name}"
        if details and details != name:
            yield details
        yield f"   Menge: {quantity} {unit}   |   Netto: {amount} {currency}"


def print_xml_invoice(path: Path, document, pages_left: int, deadline: float) -> int:
    """Draw passive text only, with the original-XML label on every page."""
    pages, y = 0, 0
    for row in _invoice_rows(path):
        for line in textwrap.wrap(row, width=80) or [""]:
            if time.monotonic() > deadline:
                raise ValueError("invoice print deadline exceeded")
            if y < 44:
                if pages == pages_left:
                    raise ValueError("invoice exceeds print page limit")
                if pages:
                    document.showPage()
                pages += 1
                document.setFont("Helvetica-Bold", 11)
                document.drawString(40, 796, "Lesefassung – Original ist die XML-Datei")
                document.setFont("Helvetica", 9)
                document.drawString(40, 780, "Auszug der Kerndaten; keine technische Rechnungsprüfung")
                document.setFont("Courier", 10)
                y = 755
            document.drawString(40, y, line)
            y -= 13
    document.showPage()
    return pages
