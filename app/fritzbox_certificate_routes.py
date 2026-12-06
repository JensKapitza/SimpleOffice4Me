"""Explicit per-router certificate review and trust flow for FRITZ!Box."""
from __future__ import annotations

import hmac
import re

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from .access_control import is_admin
from .auth import login_required
from .fritzbox_contacts import (
    FritzBoxError, _client, _contact_numbers, _contacts, _safe_base_url, _store,
    probe_router_certificate,
)

bp = Blueprint("fritzbox_certificate_routes", __name__, url_prefix="/contacts/fritzbox")


def render_certificate_offer(store, actor: str, data: dict[str, str], details: dict[str, str]):
    contacts = _contacts()
    config = store.config(actor)
    config.update({"url": _safe_base_url(data["url"]), "username": data["username"], "certificate_pin": ""})
    return render_template(
        "documents/fritzbox_contacts.html", config=config,
        contacts=[{**item, "syncable": bool(_contact_numbers(item))} for item in contacts],
        syncable_count=sum(bool(_contact_numbers(item)) for item in contacts),
        phonebooks=[], fritz_status=None,
        certificate_offer=details, certificate_form=data,
    )


@bp.post("/trust-certificate")
@login_required
def trust_certificate():
    if not is_admin(g.user):
        abort(403)
    actor = str(g.user["username"])
    url = request.form.get("url", "")
    username = request.form.get("username", "").strip()[:128]
    fingerprint = request.form.get("fingerprint", "").lower()
    password = request.form.get("password", "")
    remember = request.form.get("remember") == "1"
    try:
        if not password:
            raise ValueError("Bitte das FRITZ!Box-Passwort für diese Zertifikatsfreigabe erneut eingeben.")
        store = _store()
        details = probe_router_certificate(url)
        if not re.fullmatch(r"[0-9a-f]{64}", fingerprint) or not hmac.compare_digest(details["fingerprint"], fingerprint):
            raise ValueError("Das FRITZ!Box-Zertifikat hat sich geändert. Bitte erneut anzeigen und vergleichen.")
        status: dict[str, object] = {}
        books: list[dict[str, object]] = []

        def validate(credentials: dict[str, object], _require_phonebooks: bool) -> None:
            client = _client(credentials)
            status.update(client.status())
            books.extend(client.phonebooks())

        config = store.save_config(actor, {
            "url": url, "username": username, "phonebook_id": request.form.get("phonebook_id", ""),
            "certificate_pin": fingerprint,
        }, password, remember, replace_target=request.form.get("replace_target") == "1", validate=validate)
        contacts = _contacts()
        flash(
            "FRITZ!Box certificate explicitly trusted for this router address."
            if g.language == "en" else
            "FRITZ!Box-Zertifikat ausdrücklich für diese Router-Adresse freigegeben."
        )
        return render_template(
            "documents/fritzbox_contacts.html", config=config, phonebooks=books,
            contacts=[{**item, "syncable": bool(_contact_numbers(item))} for item in contacts],
            syncable_count=sum(bool(_contact_numbers(item)) for item in contacts),
            fritz_status=status, certificate_offer=None,
        )
    except (ValueError, FritzBoxError) as exc:
        flash(str(exc))
        return redirect(url_for("fritzbox_contacts.index"))
