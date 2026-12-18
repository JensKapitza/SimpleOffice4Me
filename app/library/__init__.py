"""Integrated library workflows and Brother-compatible label printing."""

import re

from . import printer as _printer
from .routes import bp
from . import isbn_lookup_routes as _isbn_lookup_routes  # noqa: F401
from . import object_care as _object_care  # noqa: F401  # register shared object-care routes
from . import book_scan_routes as _book_scan_routes  # noqa: F401  # register scan-page export
from .book_scan_shares_routes import federation_bp as book_scan_federation_bp
from . import scan_routes as _scan_routes  # noqa: F401  # register bulk-scan session routes
from . import scan_dispatch_routes as _scan_dispatch_routes  # noqa: F401  # register scan-dispatch routes
from . import hold_routes as _hold_routes  # noqa: F401  # register temporary-hold routes
from . import label_routes as _label_routes  # noqa: F401  # register label-preview routes
from . import presence_routes as _presence_routes  # noqa: F401  # register physical-copy observations
from . import inventory_routes as _inventory_routes  # noqa: F401  # register inventory-count routes
from . import sheet_routes as _sheet_routes  # noqa: F401  # register label-sheet routes
from . import migration_routes as _migration_routes  # noqa: F401  # register mapped CSV import
from . import catalog_export_routes as _catalog_export_routes  # noqa: F401  # register own catalog download
from . import catalog_json_preview_routes as _catalog_json_preview_routes  # noqa: F401
from . import move_routes as _move_routes  # noqa: F401  # register location-move routes
from . import copy_routes as _copy_routes  # noqa: F401  # register generic copy routes
from . import template_routes as _template_routes  # noqa: F401  # register location-template routes
from . import printer_routes as _printer_routes  # noqa: F401  # register label-printer routes


_original_send = _printer.send


def _send_with_bluetooth_mac(uri: str, data: bytes) -> None:
    """Parse RFCOMM MAC URIs without treating MAC colons as a TCP port."""
    target = str(uri or "").strip()
    lowered = target.casefold()
    if lowered.startswith(("bluetooth://", "bt://")):
        remainder = target.split("://", 1)[1]
        address, separator, channel_text = remainder.partition("/")
        if not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", address):
            raise _printer.PrinterError("Bluetooth-Adresse ist ungültig")
        try:
            channel = int(channel_text or "1") if separator else 1
        except ValueError as exc:
            raise _printer.PrinterError("Bluetooth-RFCOMM-Kanal ist ungültig") from exc
        _printer._send_bluetooth(address, channel, data)
        return
    _original_send(target, data)


_printer.send = _send_with_bluetooth_mac

__all__ = ["bp"]

from . import lot_movement_routes as _lot_movement_routes  # noqa: F401
from . import lot_recycling_routes as _lot_recycling_routes  # noqa: F401
from . import lot_economics_routes as _lot_economics_routes  # noqa: F401  # register internal estimate
from . import lot_labor_routes as _lot_labor_routes  # noqa: F401  # register lot time review
from . import lot_invoice_evidence_routes as _lot_invoice_evidence_routes  # noqa: F401
from . import lot_recycler_comparison_routes as _lot_recycler_comparison_routes  # noqa: F401
from . import location_code_routes as _location_code_routes  # noqa: F401  # register reviewed location-code changes
