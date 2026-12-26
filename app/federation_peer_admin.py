"""Admin routes for federation discovery and directed trust."""
import ipaddress
import time
from datetime import datetime, timezone
from pathlib import Path
from flask import Blueprint, Response, current_app, flash, g, jsonify, make_response, redirect, render_template, request, url_for

from .federation_admin import admin_required
from .federation_attestations import FederationAttestationStore
from .federation_compatibility import requirements
from .federation_discovery_feedback import direct_discovery_feedback, receive_deadline
from .federation_discovery_lan import discover_lan, local_lan_addresses, scan_ports
from .federation_discovery_publish import publish
from .federation_discovery_service import discover_country, discover_direct, discover_email
from .federation_direct_diagnostics import safe_direct_discovery_error
from .federation_hello import report_hello_import, send_connection_invite
from .federation_lan_receive_state import LanReceiveState
from . import federation_local_identity
from . import federation_network
from . import resource_commander_credentials
from .federation_identity_admin import (
    rotate_identity_token as _rotate_identity_token_view,
    save_identity as _save_identity_view,
)
from .federation_local_profile import local_profile
from .federation_pairing import FederationPairingTokens
from .federation_pairing_comparison import pairing_comparison
from .federation_pairing_client import PairingClientError, claim_pairing_code, remote_pairing_status
from .federation_qr import decode_connection_invite, decode_peer, encode_peer
from .federation_qr_image import render_qr_svg, unavailable_qr_svg as _unavailable_qr_svg
from .federation_store import FederationStore
from .federation_trust_eval import recommendations
from .federation_trust_exchange import sync_claims
from .federation_trust_store import FederationTrustStore
from .v2.adapters.audit import RevisionHistoryAuditAdapter
from .v2.authorization import AuthorizationStore
from .v2.contracts import AuditEvent
from .v2.federation_policy import FederationPolicyStore, SCOPES
from .v2.jobs import FederationJobService, PersistentJobStore
from .mail_case_federation import MailCaseFederationIdentityStore
from .db import get_db
from .translations import translate

bp = Blueprint("federation_peer_admin", __name__, url_prefix="/admin/federation/peer-discovery")


@bp.get("/mail-case-identities")
@admin_required
def mail_case_identities():
    return jsonify({"mappings": MailCaseFederationIdentityStore(_root()).list()})


@bp.post("/mail-case-identities")
@admin_required
def set_mail_case_identity():
    json_request = request.is_json
    data = request.get_json(silent=True) if json_request else request.form
    if data is None or (json_request and not isinstance(data, dict)):
        return jsonify({"error": "invalid_mapping"}), 400
    peer_id = str(data.get("peer_id") or "")
    local_user_id = str(data.get("local_user_id") or "").strip()
    user = get_db().execute(
        "SELECT username FROM user WHERE username=? COLLATE NOCASE AND is_disabled=0",
        (local_user_id,),
    ).fetchone()
    if not user:
        if json_request:
            return jsonify({"error": "unknown_or_disabled_local_user"}), 400
        flash(translate(g.language, "fedpeer.user.inactive"))
        return redirect(url_for("federation_peer_admin.dashboard") + "#mail-case-identities")
    try:
        mapping = MailCaseFederationIdentityStore(_root()).set(
            peer_id,
            str(data.get("remote_user_id") or ""),
            str(user["username"]),
            updated_by=_actor(),
        )
    except ValueError:
        if json_request:
            return jsonify({"error": "invalid_mapping_or_peer"}), 400
        flash(translate(g.language, "fedpeer.mapping.invalid"))
        return redirect(url_for("federation_peer_admin.dashboard") + "#mail-case-identities")
    FederationStore(_root()).record_event(
        "mail_case_federation_identity_mapped", peer_id=peer_id,
        detail={"remote_user_id": mapping["remote_user_id"], "local_user_id": mapping["local_user_id"], "updated_by": _actor()},
    )
    if json_request:
        return jsonify({"mapping": mapping}), 200
    flash(translate(g.language, "fedpeer.mapping.saved"))
    return redirect(url_for("federation_peer_admin.dashboard") + "#mail-case-identities")


@bp.post("/mail-case-identities/remove")
@admin_required
def remove_mail_case_identity_form():
    peer_id = str(request.form.get("peer_id") or "")
    remote_user_id = str(request.form.get("remote_user_id") or "")
    try:
        removed = MailCaseFederationIdentityStore(_root()).remove(peer_id, remote_user_id)
    except ValueError:
        flash(translate(g.language, "fedpeer.mailmapping.invalid"))
        return redirect(url_for("federation_peer_admin.dashboard") + "#mail-case-identities")
    if removed:
        FederationStore(_root()).record_event(
            "mail_case_federation_identity_removed", peer_id=peer_id,
            detail={"remote_user_id": remote_user_id, "updated_by": _actor()},
        )
    flash(translate(g.language, "fedpeer.mapping.revoked") if removed else translate(g.language, "fedpeer.mapping.absent"))
    return redirect(url_for("federation_peer_admin.dashboard") + "#mail-case-identities")


@bp.delete("/mail-case-identities")
@admin_required
def remove_mail_case_identity():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "invalid_mapping"}), 400
    peer_id = str(data.get("peer_id") or "")
    remote_user_id = str(data.get("remote_user_id") or "")
    try:
        removed = MailCaseFederationIdentityStore(_root()).remove(peer_id, remote_user_id)
    except ValueError:
        return jsonify({"error": "invalid_mapping"}), 400
    if removed:
        FederationStore(_root()).record_event(
            "mail_case_federation_identity_removed", peer_id=peer_id,
            detail={"remote_user_id": remote_user_id, "updated_by": _actor()},
        )
    return jsonify({"removed": removed}), 200


def _root():
    return current_app.config["DOCUMENT_ROOT"]


def _receive_state():
    return LanReceiveState(_root())


def _pairing_tokens():
    return FederationPairingTokens(_root(), current_app.config["SECRET_KEY"])


def _policy_store():
    return FederationPolicyStore(_root())


def _actor():
    user = getattr(g, "user", None)
    if user is None:
        return "system"
    try:
        username = user["username"]
    except (KeyError, TypeError):
        username = getattr(user, "username", "")
    return str(username or "system")[:160]


def _audit_policy(operation, peer_id, changes):
    try:
        result = RevisionHistoryAuditAdapter(_root()).append(
            AuditEvent(
                actor=_actor(),
                operation=str(operation)[:200],
                object_id=f"federation-peer-policy:{peer_id}",
                occurred_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                source="federation-peer-admin",
                changes=dict(changes or {}),
            )
        )
        return bool(result.ok)
    except (OSError, RuntimeError, TypeError, ValueError):
        return False


def _authorization_store_if_present():
    path = Path(_root()).expanduser().resolve() / ".simpleoffice-v2" / "authorization.sqlite3"
    return AuthorizationStore(_root()) if path.is_file() else None


def _job_service_if_present():
    path = Path(_root()).expanduser().resolve() / ".simpleoffice-v2" / "jobs.sqlite3"
    return FederationJobService(PersistentJobStore(_root())) if path.is_file() else None


def _known_peer(peer_id):
    trust = FederationTrustStore(_root())
    identity = trust.identity(peer_id)
    if not identity:
        raise ValueError("Unbekannter Federation-Peer")
    stored = trust.store.get_peer(peer_id) or {}
    return trust, {
        **identity,
        "label": stored.get("label") or identity["peer_id"],
        "base_url": stored.get("base_url") or "",
        "enabled": bool(stored.get("enabled", False)),
        "trust": trust.get_trust(peer_id),
    }


def _remote_pairing_peer(peer_id):
    _trust, peer = _known_peer(peer_id)
    if peer_id in FederationStore(_root()).banned_peer_ids():
        raise ValueError("Peer ist gesperrt")
    if not peer.get("public_key") or not peer.get("fingerprint") or not peer.get("base_url"):
        raise ValueError("Peer-Identität und Zieladresse sind unvollständig")
    return peer


def _csv_values(value):
    return tuple(
        item
        for item in (part.strip() for part in str(value or "").split(","))
        if item
    )


def _policy_redirect(peer_id):
    return redirect(url_for("federation_peer_admin.policy", peer_id=peer_id))


def _safe_discovery_error(exc):
    if isinstance(exc, ConnectionError):
        return (
            "Dienst nicht erreichbar. Ohne Schema werden HTTPS und HTTP geprüft. "
            "Port, Weiterleitung und Firewall prüfen."
        )
    if isinstance(exc, (TimeoutError, OSError)):
        return "Netzwerkziel nicht erreichbar. Port, Weiterleitung und Firewall prüfen."
    if isinstance(exc, ValueError):
        message = str(exc)
        translations = {
            "peer discovery returned an unexpected HTTP status":
                "Dienst erreichbar, aber der SimpleOffice-Federation-Endpunkt antwortet nicht erfolgreich. Basis-URL und Reverse-Proxy-Pfad prüfen.",
            "peer discovery response is not valid JSON":
                "Dienst erreichbar, aber die Federation-Antwort ist kein gültiges JSON.",
            "peer discovery response must be a JSON object":
                "Dienst erreichbar, aber die Federation-Antwort hat ein ungültiges Format.",
            "peer discovery response is too large":
                "Federation-Antwort ist unerwartet groß und wurde aus Sicherheitsgründen verworfen.",
            "peer fingerprint does not match public key":
                "Peer-Profil ist inkonsistent: Fingerprint und öffentlicher Schlüssel passen nicht zusammen.",
        }
        return translations.get(message, message[:240])
    current_app.logger.warning(
        "Federation discovery failed (%s)", type(exc).__name__
    )
    return "Netzwerkprüfung fehlgeschlagen. Server-Log prüfen."


def _compatibility_summary(peer):
    state = peer.get("compatibility") if isinstance(peer, dict) else {}
    state = state if isinstance(state, dict) else {}
    protocol = str(state.get("protocol") or "unknown")
    features = state.get("features") if isinstance(state.get("features"), dict) else {}
    labels = {
        "chat": "Chat",
        "documents": "Dokumente",
        "contacts": "Kontakte",
        "calendar": "Kalender",
        "tasks": "Aufgaben",
    }
    supported = [labels[name] for name in labels if features.get(name) is True]
    if protocol == "compatible":
        detail = ", ".join(supported) if supported else "keine bestätigte Fachfunktion"
        return f"Federation-Protokoll kompatibel; bestätigt: {detail}."
    if protocol == "incompatible":
        return "Federation-Protokoll nicht kompatibel."
    return "Federation-Protokollversion nicht angegeben; Kompatibilität ist noch unbekannt."


def _discovery_address_suggestions(peers):
    return "; ".join(
        f"{str(peer.get('peer_id') or '')[:64]}: {str(peer.get('base_url') or '')[:180]}"
        for peer in peers[:4]
    ) or "keine"


def _connect_addresses():
    """Return device IPv4 addresses for QR connect, without RFC1918 filtering."""
    values = []
    for item in federation_network.lan_addresses():
        text = item.strip().split("%", 1)[0]
        if not text:
            continue
        try:
            address = ipaddress.ip_address(text)
        except ValueError:
            continue
        if address.version != 4 or address.is_loopback or address.is_unspecified:
            continue
        canonical = address.compressed
        if canonical not in values:
            values.append(canonical)
    return values or local_lan_addresses()


def _lan_connect_profiles():
    port = scan_ports()[0]
    result = []
    for address in _connect_addresses():
        endpoint = f"http://{address}:{port}"
        try:
            profile = local_profile(_root(), endpoint, prefer_fallback=True)
        except ValueError:
            continue
        result.append({"address": address, "port": port, "endpoint": endpoint, "payload": encode_peer(profile)})
    return result


@bp.get("")
@admin_required
def dashboard():
    trust = FederationTrustStore(_root())
    pairing_tokens = _pairing_tokens()
    banned_peer_ids = trust.store.banned_peer_ids()
    peers = []
    for identity in trust.list_identities():
        peer = trust.store.get_peer(identity["peer_id"]) or {}
        peer_compatibility = trust.store.peer_compatibility(identity["peer_id"])
        checked_at = int(peer_compatibility.get("checked_at") or 0)
        if checked_at:
            peer_compatibility["checked_at_label"] = datetime.fromtimestamp(
                checked_at, tz=timezone.utc
            ).strftime("%Y-%m-%d %H:%M UTC")
        peers.append({
            **identity,
            "label": peer.get("label") or identity["peer_id"],
            "base_url": peer.get("base_url") or "",
            "enabled": bool(peer.get("enabled", False)),
            "has_token": bool(peer.get("has_token", False)),
            "trust": trust.get_trust(identity["peer_id"]),
            "compatibility": peer_compatibility,
            "recommendations": recommendations(_root(), identity["peer_id"]),
            "pairing": pairing_tokens.status(identity["peer_id"]),
            "pairing_comparison": pairing_comparison(identity.get("fingerprint"), peer.get("base_url")),
            "pairing_ready": bool(
                identity.get("public_key")
                and identity.get("fingerprint")
                and identity["peer_id"] not in banned_peer_ids
            ),
            "pairing_claim_ready": bool(
                identity.get("public_key")
                and identity.get("fingerprint")
                and peer.get("base_url")
                and identity["peer_id"] not in banned_peer_ids
            ),
        })
    try:
        own = local_profile(_root())
        own_qr = encode_peer(own)
    except ValueError:
        own = {}
        own_qr = ""
    from .federation_setup_hints import suggest_federation_setup

    receive = _receive_state().status()
    response = make_response(render_template(
        "admin/federation_peer_discovery.html",
        peers=peers,
        setup_hints=suggest_federation_setup(peers),
        own=own,
        own_qr=own_qr,
        identity=federation_local_identity.status(),
        network=federation_network.status(),
        commander=resource_commander_credentials.status(),
        lan_connect_profiles=_lan_connect_profiles(),
        lan_receive=receive,
        lan_receive_deadline=receive_deadline(receive["expires_at"]),
        compatibility_requirements=requirements(),
        mail_case_mappings=MailCaseFederationIdentityStore(_root()).list(),
        mail_case_local_users=[
            dict(row) for row in get_db().execute(
                "SELECT username,display_name FROM user WHERE is_disabled=0 ORDER BY username COLLATE NOCASE"
            ).fetchall()
        ],
    ))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.post("/pairing/<peer_id>/issue")
@admin_required
def issue_pairing_code(peer_id):
    try:
        _trust, peer = _known_peer(peer_id)
        if peer_id in FederationStore(_root()).banned_peer_ids():
            raise ValueError("Peer ist gesperrt")
        if not peer.get("public_key") or not peer.get("fingerprint"):
            raise ValueError("Peer-Identität benötigt öffentlichen Schlüssel und Fingerprint")
        issued = _pairing_tokens().issue(peer_id)
        FederationStore(_root()).record_event(
            "pairing_code_issued",
            peer_id=peer_id,
            detail={"actor": _actor(), "expires_at": issued["expires_at"]},
        )
        response = make_response(render_template(
            "admin/federation_pairing_code.html",
            peer=peer,
            pairing=issued,
            expires_at_label=datetime.fromtimestamp(
                issued["expires_at"], tz=timezone.utc
            ).strftime("%Y-%m-%d %H:%M UTC"),
        ))
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response
    except (TypeError, ValueError) as exc:
        flash(translate(g.language, "fedpeer.pairing.create.failed").format(exc=exc))
        return redirect(url_for("federation_peer_admin.dashboard"))


@bp.post("/pairing/<peer_id>/revoke")
@admin_required
def revoke_pairing_code(peer_id):
    try:
        _known_peer(peer_id)
        revoked = _pairing_tokens().revoke(peer_id)
        if revoked:
            FederationStore(_root()).record_event(
                "pairing_code_revoked",
                peer_id=peer_id,
                detail={"actor": _actor()},
            )
        flash(translate(g.language, "fedpeer.pairing.revoked") if revoked else translate(g.language, "fedpeer.pairing.absent"))
    except (TypeError, ValueError) as exc:
        flash(translate(g.language, "fedpeer.pairing.revoke.failed").format(exc=exc))
    return redirect(url_for("federation_peer_admin.dashboard"))


@bp.post("/pairing/<peer_id>/claim")
@admin_required
def claim_remote_pairing_code(peer_id):
    try:
        peer = _remote_pairing_peer(peer_id)
        if request.form.get("confirm_identity") != "1":
            raise ValueError("Fingerprint und Zieladresse müssen ausdrücklich bestätigt werden")
        result = claim_pairing_code(_root(), peer, request.form.get("code", ""))
        try:
            FederationStore(_root()).record_event(
                "remote_pairing_code_claimed", peer_id=peer_id,
                detail={"actor": _actor(), "status": result["status"]},
            )
        except Exception as exc:
            current_app.logger.error("Remote pairing audit failed (%s)", type(exc).__name__)
            flash(translate(g.language, "fedpeer.pairing.claim.audit"))
        else:
            flash(translate(g.language, "fedpeer.pairing.claimed"))
    except (PairingClientError, TypeError, ValueError) as exc:
        detail = exc.user_message(g.language) if isinstance(exc, PairingClientError) else str(exc)
        flash(translate(g.language, "fedpeer.pairing.claim.failed").format(exc=detail))
    return redirect(url_for("federation_peer_admin.dashboard"))


@bp.post("/pairing/<peer_id>/remote-status")
@admin_required
def check_remote_pairing_status(peer_id):
    try:
        peer = _remote_pairing_peer(peer_id)
        result = remote_pairing_status(_root(), peer)
        status = translate(g.language, f"fedpeer.pairing.code.{result['status']}")
        flash(translate(g.language, "fedpeer.pairing.status").format(status=status))
    except (PairingClientError, TypeError, ValueError) as exc:
        detail = exc.user_message(g.language) if isinstance(exc, PairingClientError) else str(exc)
        flash(translate(g.language, "fedpeer.pairing.status.failed").format(exc=detail))
    return redirect(url_for("federation_peer_admin.dashboard"))


@bp.post("/receive/start")
@admin_required
def start_receive():
    try:
        _receive_state().start()
        flash(translate(g.language, "fedpeer.wlan.noted"))
    except Exception:
        flash(translate(g.language, "fedpeer.wlan.failed"))
    return redirect(url_for("federation_peer_admin.dashboard", _anchor="lan-receive"))


@bp.post("/receive/stop")
@admin_required
def stop_receive():
    try:
        _receive_state().stop()
        flash(translate(g.language, "fedpeer.wlan.stopped"))
    except Exception:
        flash(translate(g.language, "fedpeer.wlan.stop.failed"))
    return redirect(url_for("federation_peer_admin.dashboard", _anchor="lan-receive"))


@bp.get("/qr.svg")
@admin_required
def qr_svg():
    try:
        payload = encode_peer(local_profile(_root()))
        svg = render_qr_svg(payload)
    except ValueError:
        svg = _unavailable_qr_svg()
    return Response(svg, content_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@bp.get("/qr/lan/<int:index>.svg")
@admin_required
def lan_qr_svg(index):
    profiles = _lan_connect_profiles()
    if index < 0 or index >= len(profiles):
        return Response(_unavailable_qr_svg(), status=404, content_type="image/svg+xml", headers={"Cache-Control": "no-store"})
    return Response(render_qr_svg(profiles[index]["payload"]), content_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@bp.post("/discover/lan")
@admin_required
def lan():
    try:
        ports = scan_ports(request.form.get("port", ""))
        result = discover_lan(
            _root(),
            ports=ports,
            networks=request.form.get("network", ""),
        )
        networks = ", ".join(result["networks"])
        protocol_states = [
            (peer.get("compatibility") or {}).get("protocol", "unknown")
            for peer in result["peers"]
        ]
        flash(translate(g.language, "fedpeer.scan.done").format(
            found=len(result['peers']), compatible=protocol_states.count('compatible'),
            incompatible=protocol_states.count('incompatible'), unknown=protocol_states.count('unknown'),
            networks=networks, ports=', '.join(str(port) for port in result['ports']),
            suggestions=_discovery_address_suggestions(result['peers'])))
    except Exception as exc:
        flash(translate(g.language, "fedpeer.scan.failed").format(exc=_safe_discovery_error(exc)))
    return redirect(url_for("federation_peer_admin.dashboard"))


@bp.post("/discover/direct")
@admin_required
def direct():
    try:
        peer = discover_direct(_root(), request.form.get("endpoint", ""))
        flash(direct_discovery_feedback(_root(), g.language, peer, _compatibility_summary(peer)))
    except Exception as exc:
        flash(translate(g.language, "fedpeer.direct.failed").format(exc=safe_direct_discovery_error(exc)))
    return redirect(url_for("federation_peer_admin.dashboard"))


@bp.post("/discover/country")
@admin_required
def country():
    try:
        result = discover_country(_root(), request.form.get("country", ""))
        flash(translate(g.language, "fedpeer.country.done").format(
            found=len(result['peers']), errors=len(result['errors']),
            suggestions=_discovery_address_suggestions(result['peers'])))
    except Exception as exc:
        flash(translate(g.language, "fedpeer.country.failed").format(exc=exc))
    return redirect(url_for("federation_peer_admin.dashboard"))


@bp.post("/discover/email")
@admin_required
def email():
    try:
        result = discover_email(_root(), request.form.get("email", ""))
        flash(translate(g.language, "fedpeer.rendezvous.done").format(
            found=len(result['peers']),
            suggestions=_discovery_address_suggestions(result['peers'])))
    except Exception as exc:
        flash(translate(g.language, "fedpeer.rendezvous.failed").format(exc=exc))
    return redirect(url_for("federation_peer_admin.dashboard"))


@bp.post("/publish")
@admin_required
def publish_local():
    try:
        result = publish(_root(), request.form.get("email", ""))
        flash(translate(g.language, "fedpeer.profile.published").format(count=len(result['published'])))
    except Exception as exc:
        flash(translate(g.language, "fedpeer.profile.publish.failed").format(exc=exc))
    return redirect(url_for("federation_peer_admin.dashboard"))


@bp.post("/identity")
@admin_required
def save_identity():
    return _save_identity_view()


@bp.post("/identity/rotate-token")
@admin_required
def rotate_identity_token():
    return _rotate_identity_token_view()


@bp.post("/qr/import")
@admin_required
def import_qr():
    imported_peer_id = ""
    try:
        raw_payload = str(request.form.get("payload", "") or "").strip()
        if raw_payload.startswith("sofp://pair/"):
            invitation = decode_connection_invite(raw_payload)
            profile = invitation["peer"]
            imported_peer_id = profile["peer_id"]
            send_connection_invite(_root(), invitation, request.host_url)
            flash(
                (f"Verbindung eingerichtet: {imported_peer_id}. Das Peer-Token ist auf beiden Geräten aktiv. Trust und Datenrechte bleiben unverändert und müssen separat freigegeben werden." if g.language != "en" else f"Connection set up: {imported_peer_id}. The peer token is active on both devices. Trust and data permissions remain unchanged and must be granted separately.")
            )
            return redirect(url_for(
                "federation_admin.dashboard", view="peers", edit_peer=imported_peer_id,
            ))
        profile = decode_peer(raw_payload)
        imported_peer_id = profile["peer_id"]
        trust = FederationTrustStore(_root())
        store = FederationStore(_root())
        existing = store.get_peer(profile["peer_id"])
        store.save_discovered_peer(profile["peer_id"], profile["label"], profile["base_url"])
        report_hello_import(_root(), profile, flash, translate, g.language, current_app.logger)
        personally_verified = request.form.get("verify_in_person") == "1"
        if personally_verified:
            trust.bind_verified_identity(
                profile["peer_id"], profile["country"], profile["fingerprint"],
                profile.get("public_key", ""))
            trust.set_trust(
                profile["peer_id"], "NONE", "VERIFIED_IN_PERSON", "DIRECT_ONLY", 0,
                metadata={"actor": str(g.user["username"]), "method": "qr_in_person"},
            )
            FederationAttestationStore(_root()).replace_signed(
                profile["peer_id"], "VERIFIED_IN_PERSON", profile["fingerprint"], "DIRECT_ONLY", 0,
            )
            flash(translate(g.language, "fedpeer.qr.verified").format(peer=profile['peer_id']))
        else:
            _row, conflict = trust.remember_discovered_identity(
                profile["peer_id"], profile["country"], profile["fingerprint"], "qr",
                profile.get("public_key", ""),
            )
            key = ("fedpeer.qr.identity.conflict" if conflict else
                   "fedpeer.qr.identity" if existing else "fedpeer.qr.stored")
            flash(translate(g.language, key).format(
                peer=profile['peer_id'], url=profile['base_url'][:240]))
    except Exception as exc:
        flash(translate(g.language, "fedpeer.qr.failed").format(exc=exc))
    if imported_peer_id:
        return redirect(url_for(
            "federation_admin.dashboard",
            view="peers",
            edit_peer=imported_peer_id,
        ))
    return redirect(url_for("federation_peer_admin.dashboard"))


@bp.post("/trust/<peer_id>")
@admin_required
def set_trust(peer_id):
    try:
        trust = FederationTrustStore(_root())
        verification = request.form.get("verification", "KNOWN_UNVERIFIED")
        propagation = request.form.get("propagation", "DIRECT_ONLY")
        max_hops = request.form.get("max_hops", 0)
        trust.set_trust(
            peer_id,
            request.form.get("trust_level", "NONE"),
            verification,
            propagation,
            max_hops,
            metadata={"actor": str(g.user["username"])},
        )
        identity = trust.identity(peer_id) or {}
        FederationAttestationStore(_root()).replace_signed(
            peer_id, verification, identity.get("fingerprint", ""), propagation, max_hops,
        )
        flash(translate(g.language, "fedpeer.trust.saved"))
    except Exception as exc:
        flash(translate(g.language, "fedpeer.trust.failed").format(exc=exc))
    return redirect(url_for("federation_peer_admin.dashboard"))


@bp.post("/trust/<peer_id>/sync")
@admin_required
def sync_trust(peer_id):
    try:
        result = sync_claims(_root(), peer_id)
        flash(translate(g.language, "fedpeer.trust.imported").format(
            imported=result['imported'], attestations=result['verified_attestations']))
    except Exception as exc:
        flash(translate(g.language, "fedpeer.trust.load.failed").format(exc=exc))
    return redirect(url_for("federation_peer_admin.dashboard"))


@bp.get("/policy/<peer_id>")
@admin_required
def policy(peer_id):
    try:
        _trust, peer = _known_peer(peer_id)
        policy_store = _policy_store()
        blocks = [
            {**row, "object_ref": ""}
            for row in policy_store.active_blocks()
            if row["peer_id"] == peer_id
        ]
        blocks.extend(
            policy_store.active_object_blocks(peer_id=peer_id)
        )
        blocks.sort(key=lambda row: (str(row["scope"]), str(row.get("object_ref") or "")))
        route_constraints = {}
        trust_requirements = {}
        for scope in sorted(SCOPES):
            for constraint in policy_store.route_constraints(peer_id, scope=scope):
                route_constraints[constraint.scope] = constraint
            for requirement in policy_store.trust_requirements(peer_id, scope=scope):
                trust_requirements[requirement.scope] = requirement
        known_peers = [
            row for row in _trust.list_identities()
            if row["peer_id"] != peer_id
        ]
        try:
            source_peer = str(local_profile(_root()).get("peer_id") or "")
        except ValueError:
            source_peer = ""
        return render_template(
            "admin/federation_peer_policy.html",
            peer=peer,
            blocks=blocks,
            route_constraints=sorted(route_constraints.values(), key=lambda row: row.scope),
            trust_requirements=sorted(trust_requirements.values(), key=lambda row: row.scope),
            policy_scopes=["all"] + sorted(scope for scope in SCOPES if scope != "all"),
            known_peers=known_peers,
            default_route=", ".join(item for item in (source_peer, peer_id) if item),
        )
    except (RuntimeError, ValueError):
        flash(translate(g.language, "fedpeer.policy.unreadable"))
        return redirect(url_for("federation_peer_admin.dashboard"))


@bp.post("/policy/<peer_id>/block")
@admin_required
def block_peer(peer_id):
    try:
        _known_peer(peer_id)
        scope = request.form.get("scope", "all")
        reason = request.form.get("reason", "")
        object_refs = _csv_values(request.form.get("object_refs", ""))
        expiry_hours = str(request.form.get("expiry_hours", "") or "").strip()
        expires_at = None
        if expiry_hours:
            hours = int(expiry_hours)
            if hours < 1 or hours > 8760:
                raise ValueError("Ablauf muss zwischen 1 und 8760 Stunden liegen")
            expires_at = int(time.time()) + hours * 3600
        policy_store = _policy_store()
        if object_refs:
            policy_store.block_objects(
                peer_id,
                object_refs,
                scope=scope,
                reason=reason,
                created_by=_actor(),
                expires_at=expires_at,
            )
        else:
            policy_store.block(
                peer_id,
                scope=scope,
                reason=reason,
                created_by=_actor(),
                expires_at=expires_at,
            )
        authorization = _authorization_store_if_present()
        if authorization is None:
            revoked = 0
        elif object_refs:
            revoked = authorization.revoke_for_peer_objects(peer_id, object_refs)
        elif scope == "all":
            revoked = authorization.revoke_for_peer(peer_id)
        else:
            revoked = 0
        service = _job_service_if_present()
        stopped = (
            service.stop_blocked_jobs(
                policy_store=policy_store,
                authorization_store=authorization,
            )
            if service is not None
            else 0
        )
        audited = _audit_policy(
            "federation_peer_blocked",
            peer_id,
            {
                "scope": scope,
                "object_refs": list(object_refs),
                "reason": str(reason)[:500],
                "expires_at": expires_at,
                "jobs_stopped": stopped,
                "capabilities_revoked": revoked,
            },
        )
        if object_refs:
            message = (
                f"Objektsperre gesetzt ({scope}, {len(object_refs)} Objekt(e)). "
                f"{stopped} aktive Job(s) gestoppt"
            )
        else:
            message = f"Peer gesperrt ({scope}). {stopped} aktive Job(s) gestoppt"
        flash(
            message
            + (translate(g.language, "fedpeer.policy.revoked").format(revoked=revoked) if revoked else ".")
            + ("" if audited else translate(g.language, "fedpeer.audit.failed"))
        )
    except (RuntimeError, TypeError, ValueError):
        flash(translate(g.language, "fedpeer.ban.save.failed"))
    return _policy_redirect(peer_id)


@bp.post("/policy/<peer_id>/unblock")
@admin_required
def unblock_peer(peer_id):
    try:
        _known_peer(peer_id)
        scope = request.form.get("scope", "all")
        object_ref = str(request.form.get("object_ref", "") or "").strip()
        policy_store = _policy_store()
        if object_ref:
            policy_store.unblock_objects(
                peer_id,
                scope=scope,
                object_refs=(object_ref,),
            )
        else:
            policy_store.unblock(peer_id, scope=scope)
        audited = _audit_policy(
            "federation_peer_unblocked",
            peer_id,
            {"scope": scope, "object_ref": object_ref},
        )
        label = f"Objektsperre {object_ref}" if object_ref else f"Peer-Sperre für {scope}"
        flash(
            translate(g.language, "fedpeer.ban.lifted").format(label=label)
            + ("" if audited else translate(g.language, "fedpeer.audit.failed"))
        )
    except (RuntimeError, ValueError):
        flash(translate(g.language, "fedpeer.ban.lift.failed"))
    return _policy_redirect(peer_id)


@bp.post("/policy/<peer_id>/route")
@admin_required
def set_route_policy(peer_id):
    try:
        _known_peer(peer_id)
        scope = request.form.get("scope", "all")
        direct_only = request.form.get("direct_only") == "1"
        max_hops_text = str(request.form.get("max_hops", "") or "").strip()
        max_hops = int(max_hops_text) if max_hops_text else None
        allowed_relays = _csv_values(request.form.get("allowed_relays", ""))
        denied_relays = _csv_values(request.form.get("denied_relays", ""))
        constraint = _policy_store().set_route_constraint(
            peer_id,
            scope=scope,
            direct_only=direct_only,
            max_hops=max_hops,
            allowed_relays=allowed_relays if allowed_relays else None,
            denied_relays=denied_relays if denied_relays else None,
            created_by=_actor(),
        )
        audited = _audit_policy(
            "federation_route_constraint_set",
            peer_id,
            {
                "scope": constraint.scope,
                "direct_only": constraint.direct_only,
                "max_hops": constraint.max_hops,
                "allowed_relays": list(constraint.allowed_relays or ()),
                "denied_relays": list(constraint.denied_relays or ()),
            },
        )
        flash(
            translate(g.language, "fedpeer.route.saved")
            + ("" if audited else translate(g.language, "fedpeer.audit.failed"))
        )
    except (RuntimeError, TypeError, ValueError):
        flash(translate(g.language, "fedpeer.route.save.failed"))
    return _policy_redirect(peer_id)


@bp.post("/policy/<peer_id>/route/clear")
@admin_required
def clear_route_policy(peer_id):
    try:
        _known_peer(peer_id)
        scope = request.form.get("scope", "all")
        _policy_store().clear_route_constraint(peer_id, scope=scope)
        audited = _audit_policy(
            "federation_route_constraint_cleared",
            peer_id,
            {"scope": scope},
        )
        flash(translate(g.language, "fedpeer.route.removed") + ("" if audited else translate(g.language, "fedpeer.audit.failed")))
    except (RuntimeError, ValueError):
        flash(translate(g.language, "fedpeer.route.remove.failed"))
    return _policy_redirect(peer_id)


@bp.post("/policy/<peer_id>/confirmation")
@admin_required
def set_confirmation_policy(peer_id):
    try:
        _known_peer(peer_id)
        scope = request.form.get("scope", "all")
        verifiers = _csv_values(request.form.get("verifier_peers", ""))
        quorum = int(request.form.get("quorum", "1"))
        requirement = _policy_store().set_trust_requirement(
            peer_id,
            scope=scope,
            verifier_peers=verifiers,
            quorum=quorum,
            created_by=_actor(),
        )
        audited = _audit_policy(
            "federation_confirmation_requirement_set",
            peer_id,
            {
                "scope": requirement.scope,
                "verifier_peers": list(requirement.verifier_peers),
                "quorum": requirement.quorum,
            },
        )
        service = _job_service_if_present()
        stopped = (
            service.stop_blocked_jobs(
                policy_store=_policy_store(),
                authorization_store=_authorization_store_if_present(),
            )
            if service is not None
            else 0
        )
        flash(
            translate(g.language, "fedpeer.approver.saved").format(stopped=stopped)
            + ("" if audited else translate(g.language, "fedpeer.audit.failed"))
        )
    except (RuntimeError, TypeError, ValueError):
        flash(translate(g.language, "fedpeer.approver.save.failed"))
    return _policy_redirect(peer_id)


@bp.post("/policy/<peer_id>/confirmation/clear")
@admin_required
def clear_confirmation_policy(peer_id):
    try:
        _known_peer(peer_id)
        scope = request.form.get("scope", "all")
        _policy_store().clear_trust_requirement(peer_id, scope=scope)
        audited = _audit_policy(
            "federation_confirmation_requirement_cleared",
            peer_id,
            {"scope": scope},
        )
        flash(translate(g.language, "fedpeer.approver.removed") + ("" if audited else translate(g.language, "fedpeer.audit.failed")))
    except (RuntimeError, ValueError):
        flash(translate(g.language, "fedpeer.approver.remove.failed"))
    return _policy_redirect(peer_id)


@bp.post("/policy/<peer_id>/preview")
@admin_required
def preview_policy(peer_id):
    try:
        _known_peer(peer_id)
        scope = request.form.get("scope", "relay")
        route = _csv_values(request.form.get("route", ""))
        object_refs = _csv_values(request.form.get("object_refs", ""))
        decision = _policy_store().decision(
            route,
            scope=scope,
            target_peer=peer_id,
            authorization_store=_authorization_store_if_present(),
            object_refs=object_refs or None,
        )
        _audit_policy(
            "federation_policy_preview",
            peer_id,
            {
                "scope": scope,
                "route": list(route),
                "object_refs": list(object_refs),
                "allowed": decision.allowed,
                "reason": decision.reason,
                "blocked_peer": decision.blocked_peer,
            },
        )
        if decision.allowed:
            flash(translate(g.language, "fedpeer.preview.allowed").format(reason=decision.reason))
        else:
            detail = f", Peer {decision.blocked_peer}" if decision.blocked_peer else ""
            flash(translate(g.language, "fedpeer.preview.denied").format(reason=decision.reason, detail=detail))
    except (RuntimeError, TypeError, ValueError):
        flash(translate(g.language, "fedpeer.preview.failed"))
    return _policy_redirect(peer_id)
