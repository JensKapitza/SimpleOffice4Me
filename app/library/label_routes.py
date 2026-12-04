"""HTTP workflow for barcode and QR location-label previews."""
from __future__ import annotations

from flask import Response, jsonify, request

from ..auth import login_required
from .location_codes import LocationLabelUnavailable, location_label_conflict_message
from .printer import PrinterError, preview_png, render_barcode, render_qr_code
from .routes import _label_render_settings, _store, bp

LABEL_STYLES = {"barcode", "qr"}


@bp.post("/locations/<location_id>/labels.preview")
@login_required
def preview_location_label(location_id: str):
    """Render one location label as PNG without requiring a printer."""
    style = str(request.form.get("label_style", "barcode")).strip()
    if style not in LABEL_STYLES:
        return jsonify({"ok": False, "error": "Ungültige Etikettenart."}), 400
    try:
        code, caption = _store().location_label(location_id, requested=request.form.get("label_code"))
        image = (render_qr_code if style == "qr" else render_barcode)(
            code, _label_render_settings(), caption=caption,
        )
        data = preview_png(image)
    except LookupError:
        return jsonify({"ok": False, "error": "Standort wurde nicht gefunden."}), 404
    except LocationLabelUnavailable as exc:
        return jsonify({"ok": False, "error": location_label_conflict_message(exc.reason)}), 409
    except (OSError, PrinterError, ValueError):
        return jsonify({"ok": False, "error": "Etikettenvorschau konnte nicht erstellt werden."}), 400
    return Response(data, mimetype="image/png", headers={"Cache-Control": "no-store"})
