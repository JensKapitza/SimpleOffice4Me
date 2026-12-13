"""Administrator UI for SOFP peers, documents, catalogs and transfer jobs."""
from __future__ import annotations

import json
import sqlite3
import time
from uuid import UUID
from datetime import datetime, timezone

from flask import Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request, url_for

from cryptography.exceptions import InvalidTag

from .access_control import is_admin
from .app_config_store import SecretDecryptionError
from .auth import login_required
from .chat_policy import ACTION_LABELS, chat_policy_state, merge_chat_policy
from .document_origin import document_origin_tags, persist_origin_tags
from .document_store import DocumentStore
from .federation_catalog import FederationCatalog
from .federation_core import build_manifest, transfer_id, validate_operation
from .federation_download_worker import (
    inventory_receive_opt_in,
    process_queue,
    sync_peer_catalog,
    sync_peer_inventory_catalog,
    InventoryIndexAccessDenied,
)
from .federation_orchestrator import orchestrate_third_party
from .federation_peer_checks import check_file_send, check_print, check_qr, check_tone
from .federation_store import FederationStore
from .federation_worker import _materialize_blob, peer_capabilities, push_blob_to_peer, remote_availability
from .federation_diagnostics import probe_peer as run_network_diagnostic
from .federation_diagnostic_view import STALE_AFTER_SECONDS, diagnostic_readout
from .v2.materialize import materialize_verified_object
from .translations import translate

bp = Blueprint("federation_admin", __name__, url_prefix="/admin/federation")


def admin_required(view):
    @login_required
    def wrapped_view(**kwargs):
        if not is_admin(g.user):
            abort(403)
        return view(**kwargs)
    wrapped_view.__name__ = view.__name__
    return wrapped_view


def _store() -> FederationStore:
    return FederationStore(current_app.config["DOCUMENT_ROOT"])


def _catalog() -> FederationCatalog:
    return FederationCatalog(current_app.config["DOCUMENT_ROOT"])


def _documents() -> DocumentStore:
    return DocumentStore(current_app.config["DOCUMENT_ROOT"])


def _diagnostic_time(timestamp: int | None) -> str:
    if not timestamp:
        return "noch nie"
    try:
        return datetime.fromtimestamp(int(timestamp)).astimezone().isoformat(timespec="seconds")
    except (OverflowError, OSError, TypeError, ValueError):
        return "unbekannt"


def _download_reference(value: str) -> str:
    if len(value) != 36:
        return ""
    try:
        return value if str(UUID(value)) == value else ""
    except ValueError:
        return ""


def _download_queue(
    catalog: FederationCatalog, *, show_retry_timing: bool, now: int, focused: dict | None = None,
) -> list[dict]:
    rows = catalog.queue(500)
    if show_retry_timing and focused and not any(row["request_id"] == focused["request_id"] for row in rows):
        rows.append(focused)  # one bounded exact match outside the regular window
    if not show_retry_timing:
        return rows
    for row in rows:
        if row["status"] not in {"retry", "waiting_peer"}:
            continue
        timestamp = row["next_attempt_at"]
        if timestamp <= now:
            row["retry_delay_elapsed"] = True
            continue
        try:
            row["retry_not_before"] = datetime.fromtimestamp(timestamp, timezone.utc)
        except (OverflowError, OSError, ValueError):
            row["retry_not_before"] = None
    return rows


def _queue_readiness(catalog: FederationCatalog, now: int) -> dict:
    ready, delayed, first_retry = catalog.queue_readiness(now)
    try:
        not_before = datetime.fromtimestamp(first_retry, timezone.utc) if first_retry is not None else None
    except (OverflowError, OSError, ValueError):
        not_before = None
    return {"ready": ready, "delayed": delayed, "not_before": not_before}


def _inventory_sync_statuses(catalog: FederationCatalog, peers: list[dict]) -> dict:
    states = catalog.inventory_sync_statuses([peer["peer_id"] for peer in peers if peer["enabled"]])
    return {
        peer_id: {
            "last_success": _diagnostic_time(state["last_success_at"]) if state["last_success_at"] else None,
            "failed": state["failed"],
        }
        for peer_id, state in states.items()
    }


def _document_blob(document_id: str) -> tuple[dict, dict, str]:
    documents = _documents()
    document = documents.get_document(document_id)
    with materialize_verified_object(documents.root, str(g.user["username"]), document_id) as path:
        manifest = build_manifest(path)
    return document, manifest, manifest["blob_hash"]


def _sending_peer(store: FederationStore, peer_id: str) -> dict:
    peer = store.get_peer(peer_id)
    if not peer or not peer.get("enabled"):
        raise ValueError("Ziel-Peer ist nicht aktiv")
    policy = peer.get("policy") or {}
    resource_policy = policy.get("documents", {}) if isinstance(policy, dict) else {}
    if resource_policy and resource_policy.get("send") is False:
        raise ValueError("Peer-Policy verbietet das Senden von Dokumenten")
    return peer


def _has_document_catalog_candidate(peers: list[dict]) -> bool:
    """Only suggest the catalogue when the local receive setup is present."""
    for peer in peers:
        policy = peer.get("policy")
        documents = policy.get("documents") if isinstance(policy, dict) else None
        if peer["enabled"] and peer["has_token"] and isinstance(documents, dict) and documents.get("receive") is True:
            return True
    return False


def _document_choices(documents: list[dict], query: str, limit: int = 60) -> list[dict]:
    query = query.strip().casefold()
    result = []
    for item in documents:
        visible_tags = document_origin_tags(item)
        haystack = " ".join([
            str(item.get("last_path", "")), str(item.get("document_id", "")), " ".join(visible_tags),
        ]).casefold()
        if query and query not in haystack:
            continue
        result.append({**item, "visible_tags": visible_tags})
        if len(result) >= limit:
            break
    return result


_LOCAL_FILE_QUERY_LIMIT = 160
_DASHBOARD_VIEWS = {"overview", "files", "peers", "transfers"}


def _redirect_dashboard(**values):
    view = str(values.get("view") or request.form.get("_return_view") or "").strip()
    if view in _DASHBOARD_VIEWS:
        values["view"] = view
    else:
        values.pop("view", None)
    args = {key: value for key, value in values.items() if value}
    return redirect(url_for("federation_admin.dashboard", **args))


def _redirect_download_queue_focus(request_id: str):
    """Keep the edited download and its catalogue context in the local UI."""
    focus_id = _download_reference(request_id)
    if focus_id and request.form.get("_return_view") == "transfers":
        return _redirect_dashboard(
            download=focus_id,
            remote_peer=request.form.get("remote_peer", "").strip()[:128],
            remote_q=request.form.get("remote_q", "").strip()[:200],
            _anchor=f"download-{focus_id}",
        )
    return _redirect_dashboard()

def _redirect_document_action(document_id: str):
    query = request.form.get("_return_local_q", "").strip()[:_LOCAL_FILE_QUERY_LIMIT]
    return _redirect_dashboard(document_id=document_id, q=query)


def _peer_failure_message(exc: Exception) -> str:
    """Turn common peer setup failures into a safe, actionable message."""
    if isinstance(exc, SecretDecryptionError):
        return diagnostic_readout({"category": "local_server_token_unreadable"}, direction="outbound", language=g.language)[1]
    if isinstance(exc, InvalidTag):
        return diagnostic_readout({"category": "local_peer_token_unreadable"}, direction="outbound", language=g.language)[1]
    if getattr(exc, "code", None) == 401:
        return translate(g.language, "fed.auth.rejected")
    if getattr(exc, "code", None) in (500, 503):
        return diagnostic_readout({"category": "http", "detail": {"stages": {"http": "503"}}},
                                  direction="outbound", language=g.language)[1] + f" (HTTP {exc.code})"
    return str(exc)[:200]


def _chat_form_values() -> dict:
    return {
        "send": request.form.get("chat_send") == "1",
        "receive": request.form.get("chat_receive") == "1",
        "actions": {
            action: {
                "send": request.form.get(f"chat_{action}_send") == "1",
                "receive": request.form.get(f"chat_{action}_receive") == "1",
            }
            for action in ACTION_LABELS
        },
    }


@bp.get("")
@admin_required
def dashboard():
    store = _store()
    catalog = _catalog()
    query = request.args.get("q", "").strip()[:_LOCAL_FILE_QUERY_LIMIT]
    remote_query = request.args.get("remote_q", "").strip()[:200]
    remote_peer = request.args.get("remote_peer", "").strip()[:128]
    selected_id = request.args.get("document_id", "").strip()
    active_view = request.args.get("view", "overview").strip()
    if active_view not in _DASHBOARD_VIEWS:
        active_view = "overview"
    focus_id = _download_reference(request.args.get("download", "")) if active_view in {"files", "transfers"} else ""
    focused_download = catalog.get_request(focus_id) if focus_id else None
    edit_peer_id = request.args.get("edit_peer", "").strip()[:128]
    selected = None
    if selected_id:
        try:
            document, manifest, digest = _document_blob(selected_id)
            selected = {
                **document,
                "visible_tags": document_origin_tags(document),
                "federation_sha256": digest,
                "federation_size": manifest["size"],
            }
        except (OSError, RuntimeError, ValueError):
            flash(translate(g.language, "fed.doc.unavailable"))
    peers = store.list_peers()
    for peer in peers:
        peer["chat_policy"] = chat_policy_state(peer.get("policy"))
    diagnostic_states = store.network_diagnostics(
        [peer["peer_id"] for peer in peers],
        target_base_urls={peer["peer_id"]: peer["base_url"] for peer in peers},
    )
    manual_confirmations = store.manual_network_confirmations([peer["peer_id"] for peer in peers])
    now = int(time.time())
    for confirmation in manual_confirmations.values():
        confirmation["confirmed_at_label"] = _diagnostic_time(confirmation["confirmed_at"])
        confirmation["status_label"] = "veraltet" if now - confirmation["confirmed_at"] > 300 else "aktuell"
    for peer in peers:
        rows = diagnostic_states.get(peer["peer_id"], [])
        sources = {"outbound": "local", "inbound": peer["peer_id"]}
        by_direction = {row["direction"]: row for row in rows if row["source"] == sources.get(row["direction"])}
        peer_diagnostics = {}
        for direction in ("outbound", "inbound"):
            row = by_direction.get(direction)
            if row is None:
                peer_diagnostics[direction] = {
                    "status_label": "unknown" if g.language == "en" else "unbekannt",
                    "category": "", "latency_ms": 0,
                    "checked_at_label": "noch nie", "last_success_label": "noch nie", "history": [],
                }
                continue
            stale = now - row["checked_at"] > STALE_AFTER_SECONDS
            stage_labels = {"dns": "DNS", "tcp": "TCP", "tls": "TLS", "http": "HTTP", "authentication": "Auth"}
            stage_states = {
                "ok": "ok", "unknown": "unbekannt", "not_applicable": "nicht verwendet",
                "not_checked": "nicht geprüft", "failed": "fehlgeschlagen", "timeout": "Zeitlimit",
                "certificate_failed": "Zertifikat ungültig", "checking_signature": "Signaturprüfung",
                "signature_failed": "Signatur ungültig", "invalid_response": "Antwort ungültig",
                "identity_mismatch": "Peer-Identität stimmt nicht überein",
                "authenticated_but_forbidden": "Antwort verweigert; Identität nicht bestätigt", "rejected": "abgelehnt",
                "accepted": "angenommen", "rate_limited": "gedrosselt",
            }
            stages = row.get("detail", {}).get("stages", {})
            stages_label = " · ".join(
                f"{stage_labels[key]}: {stage_states.get(value, value)}"
                for key, value in stages.items()
                if key in stage_labels
            ) if isinstance(stages, dict) else ""
            label, hint = diagnostic_readout(row, direction=direction, language=g.language, stale=stale)
            peer_diagnostics[direction] = {
                **row,
                "status_label": label,
                "next_step": hint,
                "checked_at_label": _diagnostic_time(row["checked_at"]),
                "last_success_label": _diagnostic_time(row["last_success_at"]),
                "stages_label": stages_label,
                "history": [
                    {
                        **entry,
                        "status_label": diagnostic_readout(entry, direction=direction, language=g.language)[0],
                        "checked_at_label": _diagnostic_time(entry["checked_at"]),
                    }
                    for entry in store.network_diagnostic_history(
                        peer["peer_id"], direction=direction,
                        source="local" if direction == "outbound" else peer["peer_id"],
                        limit=5, target_base_url=peer["base_url"] if direction == "outbound" else None,
                    )
                ],
            }
        diagnostic_states[peer["peer_id"]] = peer_diagnostics
    edit_peer = next((peer for peer in peers if peer.get("peer_id") == edit_peer_id), None)
    transfers = store.list_transfers(200)
    if selected:
        transfers = [item for item in transfers if item.get("blob_hash") == selected["federation_sha256"]]
    local_documents = _documents().list_documents()
    return render_template(
        "admin/federation.html",
        peers=peers,
        transfers=transfers,
        has_document_catalog_candidate=active_view == "transfers" and _has_document_catalog_candidate(peers),
        events=store.events(100),
        stats=store.stats(),
        documents=_document_choices(local_documents, query),
        document_query=query,
        selected_document=selected,
        remote_files=catalog.remote_files(remote_peer, remote_query, 500),
        remote_query=remote_query,
        remote_peer=remote_peer,
        download_queue=_download_queue(
            catalog, show_retry_timing=active_view == "transfers", now=now, focused=focused_download,
        ),
        focused_download=focused_download,
        catalog_events=catalog.events(100),
        queue_readiness=_queue_readiness(catalog, now) if active_view == "transfers" else None,
        inventory_sync_statuses=_inventory_sync_statuses(catalog, peers) if active_view == "peers" else {},
        catalog_peer_states={peer["peer_id"]: catalog.peer_state(peer["peer_id"]) for peer in peers},
        diagnostic_states=diagnostic_states,
        manual_confirmations=manual_confirmations,
        chat_action_labels=ACTION_LABELS,
        inventory_receive_by_peer={
            peer["peer_id"]: inventory_receive_opt_in(peer) for peer in peers
        },
        active_view=active_view,
        edit_peer=edit_peer,
        visible_local_download_ids={
            item["document_id"] for item in local_documents
            if item.get("last_path") and item.get("system_state") != "webdav_deleted"
        } if active_view == "transfers" else set(),
    )


@bp.post("/origin-tags/backfill")
@admin_required
def backfill_origin_tags():
    result = persist_origin_tags(
        current_app.config["DOCUMENT_ROOT"],
        actor=str(g.user["username"]),
    )
    _store().record_event(
        "origin_tags_backfilled",
        detail={**result, "actor": str(g.user["username"])},
    )
    flash(translate(g.language, "fed.tags.scanned").format(
        scanned=result['scanned'], changed=result['changed'], errors=result['errors']))
    return _redirect_dashboard()


@bp.get("/documents/<document_id>")
@admin_required
def document_federation(document_id: str):
    return _redirect_dashboard(document_id=document_id, view="files")


@bp.post("/documents/<document_id>/send")
@admin_required
def send_document(document_id: str):
    store = _store()
    target_peer = request.form.get("target_peer", "").strip()
    try:
        operation = validate_operation(request.form.get("operation", "COPY"))
        _sending_peer(store, target_peer)
        document, manifest, digest = _document_blob(document_id)
        job_id = transfer_id()
        store.create_transfer(
            job_id,
            direction="outgoing",
            operation=operation,
            blob_hash=digest,
            target_peer=target_peer,
            total_bytes=manifest["size"],
            total_chunks=manifest["chunk_count"],
            manifest=manifest,
        )
        store.record_event(
            "document_transfer_created",
            transfer_id=job_id,
            peer_id=target_peer,
            detail={
                "document_id": document_id,
                "path": document.get("last_path", ""),
                "origin_tags": document_origin_tags(document),
            },
        )
        if request.form.get("start_now") == "1":
            result = push_blob_to_peer(current_app.config["DOCUMENT_ROOT"], job_id)
            flash(translate(g.language, "fed.doc.sent").format(status=result.get('status')))
        else:
            flash(translate(g.language, "fed.transfer.created").format(job=job_id))
    except Exception as exc:
        flash(translate(g.language, "fed.doc.send.failed").format(exc=exc))
    return _redirect_document_action(document_id)


@bp.post("/documents/<document_id>/orchestrate")
@admin_required
def orchestrate_document(document_id: str):
    source_peer = request.form.get("source_peer", "").strip()
    target_peer = request.form.get("target_peer", "").strip()
    try:
        operation = validate_operation(request.form.get("operation", "COPY"))
        _document, _manifest, digest = _document_blob(document_id)
        result = orchestrate_third_party(
            current_app.config["DOCUMENT_ROOT"],
            source_peer,
            target_peer,
            digest,
            operation=operation,
        )
        flash(translate(g.language, "fed.b2c.done").format(transfer=result.get('transfer_id')))
    except Exception as exc:
        flash(translate(g.language, "fed.b2c.failed").format(exc=exc))
    return _redirect_document_action(document_id)


@bp.post("/documents/<document_id>/availability/<peer_id>")
@admin_required
def document_availability(document_id: str, peer_id: str):
    try:
        _document, _manifest, digest = _document_blob(document_id)
        availability = remote_availability(current_app.config["DOCUMENT_ROOT"], peer_id, digest)
        flash(translate(g.language, "fed.availability").format(
            peer=peer_id, chunks=availability.get('chunk_count', 0),
            ranges=availability.get('available', [])))
    except Exception as exc:
        flash(translate(g.language, "fed.availability.failed").format(exc=exc))
    return _redirect_dashboard(document_id=document_id)


@bp.post("/peers")
@admin_required
def save_peer():
    peer_id = request.form.get("peer_id", "").strip()
    label = request.form.get("label", "").strip()
    base_url = request.form.get("base_url", "").strip()
    token = request.form.get("token", "")
    try:
        policy = json.loads(request.form.get("policy_json", "{}") or "{}")
        if not isinstance(policy, dict):
            raise ValueError("Policy muss ein JSON-Objekt sein")
        if request.form.get("_documents_policy_form") == "1":
            policy["documents"] = {
                "send": request.form.get("documents_send") == "1",
                "receive": request.form.get("documents_receive") == "1",
                "seed": request.form.get("documents_seed") == "1",
            }
        if request.form.get("_inventory_policy_form") == "1":
            policy["inventory"] = {
                "send": request.form.get("inventory_send") == "1",
                "receive": request.form.get("inventory_receive") == "1",
            }
        if request.form.get("_mail_cases_policy_form") == "1":
            data_classes = policy.get("data_classes")
            if not isinstance(data_classes, dict):
                data_classes = {}
            mail_cases = data_classes.get("mail_cases")
            if not isinstance(mail_cases, dict):
                mail_cases = {}
            mail_cases.update({
                "send": request.form.get("mail_cases_send") == "1",
                "receive": request.form.get("mail_cases_receive") == "1",
                "auto_accept": request.form.get("mail_cases_auto_accept") == "1",
            })
            data_classes["mail_cases"] = mail_cases
            policy["data_classes"] = data_classes
        if request.form.get("_rendezvous_relay_policy_form") == "1":
            rendezvous_relay = policy.get("rendezvous_relay")
            if not isinstance(rendezvous_relay, dict):
                rendezvous_relay = {}
            rendezvous_relay["enabled"] = (
                request.form.get("rendezvous_relay_enabled") == "1"
            )
            policy["rendezvous_relay"] = rendezvous_relay
        if request.form.get("_network_diagnostics_policy_form") == "1":
            diagnostics_policy = policy.get("network_diagnostics")
            if not isinstance(diagnostics_policy, dict):
                diagnostics_policy = {}
            diagnostics_policy["share_status_with_users"] = (
                request.form.get("network_diagnostics_share_status") == "1"
            )
            policy["network_diagnostics"] = diagnostics_policy
        if request.form.get("_remote_clock_policy_form") == "1":
            clock_policy = policy.get("remote_clock")
            if not isinstance(clock_policy, dict):
                clock_policy = {}
            clock_policy["send"] = request.form.get("remote_clock_send") == "1"
            clock_policy["receive"] = request.form.get("remote_clock_receive") == "1"
            policy["remote_clock"] = clock_policy
        _store().save_peer(peer_id, label, base_url, token, policy, request.form.get("enabled") == "1")
        flash(translate(g.language, "fed.peer.saved"))
    except (ValueError, json.JSONDecodeError) as exc:
        flash(translate(g.language, "fed.peer.save.failed").format(exc=exc))
        if request.form.get("_editing_peer") == "1":
            try:
                saved_peer = _store().get_peer(peer_id)
            except ValueError:
                saved_peer = None
            if saved_peer and saved_peer["peer_id"] == peer_id:
                return _redirect_dashboard(view="peers", edit_peer=peer_id, _anchor="peer-form")
    return _redirect_dashboard(view="peers")


@bp.post("/peers/<peer_id>/chat-policy")
@admin_required
def save_chat_policy(peer_id: str):
    store = _store()
    peer_card = None
    try:
        peer = store.get_peer(peer_id)
        if not peer:
            raise ValueError("Federation-Peer nicht gefunden")
        peer_card = f"chat-peer-{peer['peer_id']}"
        policy = merge_chat_policy(peer.get("policy"), _chat_form_values())
        store.save_peer(
            peer["peer_id"],
            peer.get("label", peer["peer_id"]),
            peer["base_url"],
            "",
            policy,
            bool(peer.get("configured_enabled", peer.get("enabled"))),
        )
        store.record_event("chat_policy_updated", peer_id=peer["peer_id"], detail={"actor": str(g.user["username"]), "chat": chat_policy_state(policy)})
        flash(translate(g.language, "fed.chat.saved").format(peer=peer.get("label") or peer_id), peer_card)
    except ValueError as exc:
        flash(translate(g.language, "fed.chat.save.failed").format(exc=exc), peer_card or "message")
    return redirect(url_for("chat_policy_admin.index", _anchor=peer_card))


@bp.post("/peers/<peer_id>/delete")
@admin_required
def delete_peer(peer_id: str):
    try:
        _store().delete_peer(peer_id)
        flash(translate(g.language, "fed.peer.deleted"))
    except ValueError as exc:
        flash(str(exc))
    return _redirect_dashboard()


@bp.post("/peers/<peer_id>/probe")
@admin_required
def probe_peer(peer_id: str):
    try:
        capabilities = peer_capabilities(current_app.config["DOCUMENT_ROOT"], peer_id)
        flash(translate(g.language, "fed.probe.reachable").format(
            versions=capabilities.get('versions', []), range=capabilities.get('range', False),
            delegation=capabilities.get('delegated_push', False)))
    except Exception as exc:
        flash(translate(g.language, "fed.probe.failed").format(exc=_peer_failure_message(exc)))
    return _redirect_dashboard()


@bp.post("/peers/<peer_id>/test-file")
@admin_required
def peer_test_file(peer_id: str):
    try:
        result = check_file_send(current_app.config["DOCUMENT_ROOT"], peer_id)
        flash(translate(g.language, "fed.test.file.ok").format(
            sha=str(result.get("sha256", ""))[:12], ms=result.get("latency_ms", 0)))
    except Exception as exc:
        flash(translate(g.language, "fed.test.failed").format(exc=_peer_failure_message(exc)))
    return _redirect_dashboard(view="peers")


@bp.post("/peers/<peer_id>/test-tone")
@admin_required
def peer_test_tone(peer_id: str):
    try:
        result = check_tone(current_app.config["DOCUMENT_ROOT"], peer_id)
        if result.get("played"):
            flash(translate(g.language, "fed.test.tone.ok"))
        else:
            flash(translate(g.language, "fed.test.tone.rendered").format(
                exc=result.get("player_error", "")))
    except Exception as exc:
        flash(translate(g.language, "fed.test.failed").format(exc=_peer_failure_message(exc)))
    return _redirect_dashboard(view="peers")


@bp.post("/peers/<peer_id>/test-print")
@admin_required
def peer_test_print(peer_id: str):
    try:
        result = check_print(current_app.config["DOCUMENT_ROOT"], peer_id)
        flash(translate(g.language, "fed.test.print.ok").format(
            printer=result.get("printer_id", ""), job=result.get("job_id", "")[:8]))
    except Exception as exc:
        flash(translate(g.language, "fed.test.failed").format(exc=_peer_failure_message(exc)))
    return _redirect_dashboard(view="peers")


@bp.post("/peers/<peer_id>/test-qr")
@admin_required
def peer_test_qr(peer_id: str):
    del peer_id
    try:
        result = check_qr(current_app.config["DOCUMENT_ROOT"])
        flash(translate(g.language, "fed.test.qr.ok").format(
            peer=result.get("peer_id", ""),
            fingerprint=str(result.get("fingerprint", ""))))
    except Exception as exc:
        flash(translate(g.language, "fed.test.failed").format(exc=str(exc)[:200]))
    return _redirect_dashboard(view="peers")


@bp.post("/peers/<peer_id>/diagnostics/probe")
@admin_required
def network_diagnostic_peer(peer_id: str):
    result = run_network_diagnostic(current_app.config["DOCUMENT_ROOT"], peer_id)
    if result.get("status") == "success":
        flash(translate(g.language, "fed.server.ok").format(latency=result.get('latency_ms', 0)))
    else:
        status, hint = diagnostic_readout(result, direction="outbound", language=g.language)
        reverse = ("Run the check on the other instance for the reverse direction." if g.language == "en" else
                   "Gegenrichtung auf der anderen Instanz prüfen.")
        flash(translate(g.language, "fed.server.failed").format(reason=status) + f" {hint} {reverse}")
    return _redirect_dashboard(view="peers")


@bp.post("/peers/<peer_id>/diagnostics/manual")
@admin_required
def manual_network_diagnostic_confirmation(peer_id: str):
    try:
        store = _store()
        if store.get_peer(peer_id) is None:
            return jsonify({"error": "unknown_peer"}), 404
        result = store.record_manual_network_confirmation(
            peer_id,
            actor=str(g.user["username"]),
            outcome=request.form.get("outcome", ""),
        )
    except (sqlite3.IntegrityError, ValueError):
        return jsonify({"error": "invalid_manual_confirmation"}), 400
    return jsonify({
        "status": "recorded", "peer_id": peer_id, "outcome": result["outcome"],
        "actor": result["actor"], "confirmed_at": result["confirmed_at"],
        "technical_verification": False,
    }), 200


@bp.post("/peers/<peer_id>/sync-index")
@admin_required
def sync_peer_index(peer_id: str):
    try:
        result = sync_peer_catalog(current_app.config["DOCUMENT_ROOT"], peer_id)
        flash(translate(g.language, "fed.index.synced").format(peer=peer_id, entries=result['documents']))
    except Exception as exc:
        flash(translate(g.language, "fed.index.failed").format(exc=exc))
    return _redirect_dashboard(remote_peer=peer_id)


@bp.post("/peers/<peer_id>/sync-inventory-index")
@admin_required
def sync_peer_inventory_index(peer_id: str):
    try:
        result = sync_peer_inventory_catalog(current_app.config["DOCUMENT_ROOT"], peer_id)
        flash(translate(g.language, "fed.inventory.synced").format(peer=peer_id, items=result['items']))
    except InventoryIndexAccessDenied as exc:
        message = translate(g.language, "fed.inventory.denied")
        if exc.removed:
            message += " " + translate(g.language, "fed.inventory.removed")
        flash(message)
    except Exception:
        flash(translate(g.language, "fed.inventory.failed"))
    return _redirect_dashboard(remote_peer=peer_id)


@bp.post("/peers/<peer_id>/priority")
@admin_required
def set_server_priority(peer_id: str):
    try:
        priority = int(request.form.get("priority", "0"))
        _catalog().set_server_priority(peer_id, priority)
        flash(translate(g.language, "fed.server.priority").format(peer=peer_id))
    except (TypeError, ValueError) as exc:
        flash(translate(g.language, "fed.server.priority.failed").format(exc=exc))
    return _redirect_dashboard(remote_peer=peer_id)


@bp.post("/remote/action")
@admin_required
def remote_action():
    peer_id = request.form.get("peer_id", "").strip()
    remote_document_id = request.form.get("remote_document_id", "").strip()
    action = request.form.get("action", "").strip()
    download_id = ""
    try:
        if action == "priority":
            _catalog().set_file_priority(peer_id, remote_document_id, int(request.form.get("priority", "0")))
            flash(translate(g.language, "fed.file.priority"))
        elif action == "download":
            row = _catalog().request_download(
                peer_id,
                remote_document_id,
                requested_by=str(g.user["username"]),
                transfer_priority=int(request.form.get("priority", "0")),
            )
            download_id = row["request_id"]
            flash(translate(g.language, "fed.download.noted").format(request=download_id))
        else:
            raise ValueError("Unbekannte Remote-Aktion")
    except (TypeError, ValueError) as exc:
        flash(translate(g.language, "fed.remote.failed").format(exc=exc))
    remote_peer_filter = request.form.get("remote_peer_filter", peer_id).strip()[:128]
    remote_query = request.form.get("remote_q", "").strip()[:200]
    return _redirect_dashboard(remote_peer=remote_peer_filter, remote_q=remote_query, download=download_id)


@bp.post("/queue/<request_id>/priority")
@admin_required
def set_queue_priority(request_id: str):
    try:
        row = _catalog().set_request_priority(request_id, int(request.form.get("priority", "0")))
        flash(translate(g.language, "fed.transfer.priority").format(priority=row.get('effective_priority', 0)))
    except (TypeError, ValueError) as exc:
        flash(translate(g.language, "fed.transfer.priority.failed").format(exc=exc))
        return _redirect_dashboard()
    return _redirect_download_queue_focus(str(row.get("request_id") or ""))


@bp.post("/queue/run")
@admin_required
def run_download_queue():
    try:
        result = process_queue(
            current_app.config["DOCUMENT_ROOT"],
            limit=max(1, min(int(request.form.get("limit", "5")), 25)),
        )
        flash(translate(g.language, "fed.pipeline.done").format(
            done=len(result['completed']), waiting=len(result['deferred']), failed=len(result['failed'])))
    except (TypeError, ValueError) as exc:
        flash(translate(g.language, "fed.pipeline.failed").format(exc=exc))
    return _redirect_download_queue_focus(request.form.get("download", ""))


@bp.post("/transfers")
@admin_required
def create_transfer():
    store = _store()
    digest = request.form.get("blob_hash", "").strip()
    target_peer = request.form.get("target_peer", "").strip()
    try:
        operation = validate_operation(request.form.get("operation", "COPY"))
        _sending_peer(store, target_peer)
        with _materialize_blob(current_app.config["DOCUMENT_ROOT"], digest) as path:
            manifest = build_manifest(path)
        job_id = transfer_id()
        store.create_transfer(
            job_id,
            direction="outgoing",
            operation=operation,
            blob_hash=manifest["blob_hash"],
            target_peer=target_peer,
            total_bytes=manifest["size"],
            total_chunks=manifest["chunk_count"],
            manifest=manifest,
        )
        flash(translate(g.language, "fed.transfer.created2").format(job=job_id))
    except Exception as exc:
        flash(translate(g.language, "fed.transfer.create.failed").format(exc=exc))
    return _redirect_dashboard()


@bp.post("/transfers/<job_id>/run")
@admin_required
def run_transfer(job_id: str):
    try:
        result = push_blob_to_peer(current_app.config["DOCUMENT_ROOT"], job_id)
        flash(translate(g.language, "fed.transfer.status").format(job=job_id, status=result.get('status')))
    except Exception as exc:
        flash(translate(g.language, "fed.transfer.failed").format(exc=exc))
    return _redirect_dashboard()


@bp.post("/transfers/<job_id>/retry")
@admin_required
def retry_transfer(job_id: str):
    store = _store()
    transfer = store.get_transfer(job_id)
    if not transfer:
        abort(404)
    store.update_transfer(job_id, status="queued", error="")
    return _redirect_dashboard()
