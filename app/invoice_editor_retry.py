"""Keep rejected draft form values available for correction, without persisting them."""
from __future__ import annotations

_FIELDS = (
    "address_mode", "address", "billing_street", "billing_postal", "billing_city",
    "billing_country", "billing_free_text", "save_billing_address", "template_id",
    "bank_account_id", "issue_date", "service_date", "payment_days", "currency",
    "payment_terms", "buyer_reference", "order_reference", "contract_reference",
    "service_date_from", "service_date_to", "ledger_account", "buyer_ea_scheme",
    "buyer_ea_id", "recipient_type", "recipient_company", "recipient_contact",
    "reference_invoice_id",
)
_LINE_FIELDS = (
    "object_id", "existing_id", "project_id", "source_type", "source_id", "description", "category",
    "quantity", "unit", "net_price", "vat_rate", "discount_percent", "vat_category",
    "exemption_reason",
)


def rejected_draft_values(form) -> dict:
    """Only copy editable fields, not CSRF, invoice IDs or concurrency tokens."""
    fields = {name: form[name] for name in _FIELDS if name in form}
    columns = {name: form.getlist("line_" + name) for name in _LINE_FIELDS}
    lines = [
        {"line_" + name: values[index] if index < len(values) else ""
         for name, values in columns.items()}
        for index in range(max(map(len, columns.values()), default=0))
    ]
    return {"fields": fields, "lines": lines}
