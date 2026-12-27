"""Authenticated chat UI with rich SimpleOffice sharing and federation delivery."""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime

from flask import Blueprint, Response, abort, current_app, flash, g, jsonify, redirect, render_template, request, send_file, url_for

from .auth import login_required
from .chat_calls import call_settings, sip_uri
from .chat_access import attachment_policy
from .document_transfer_access import transferable
from .virtual_filesystem import VirtualFileSystem
from .chat_documents import guessed_mime, save_attachment
from .chat_features import ALLOWED_REACTIONS, ChatFeatureStore
from .chat_federation import send_interaction, send_message
from .chat_share import build_share_card, share_choices
from .contact_store import ContactStore
from .chat_store import ChatStore
from .chat_status import ChatStatusStore
from .db import get_db
from .document_store import DocumentStore, sha256_file
from .federation_store import FederationStore
from .safe_paths import resolve_file_under
from .settings_limits import DEFAULT_UPLOAD_LIMIT_MIB, MIB
from .settings_store import SettingsStore

bp = Blueprint("chat", __name__, url_prefix="/chat")
MAX_FILES_PER_MESSAGE = 20
_PREVIEW_PREFIXES = ("image/", "audio/", "video/")


def _root(): return current_app.config["DOCUMENT_ROOT"]
def _store(): return ChatStore(_root())
def _features(): return ChatFeatureStore(_root())
def _statuses(): return ChatStatusStore(_root())
def _actor(): return str(g.user["username"])
def _is_admin(): return bool(g.user["is_admin"] and not g.user["is_disabled"])


def _active_users() -> list[dict]:
    rows=get_db().execute("SELECT username,display_name,is_admin FROM user WHERE is_disabled=0 ORDER BY COALESCE(display_name,username) COLLATE NOCASE").fetchall()
    return [dict(r) for r in rows]


def _admin_users() -> list[str]: return [x["username"] for x in _active_users() if x["is_admin"]]


def _contact_user_map() -> dict[str, dict]:
    """Map only explicitly linked visible contact IDs to active local users."""
    db = get_db()
    table = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='employee'"
    ).fetchone()
    if table is None:
        return {}
    rows = db.execute(
        """SELECT employee.contact_id,user.username,user.display_name
           FROM employee
           JOIN user ON user.id=employee.user_id
           WHERE employee.active=1 AND user.is_disabled=0"""
    ).fetchall()
    return {
        str(row["contact_id"]): {
            "username": str(row["username"]),
            "display_name": str(row["display_name"] or row["username"]),
        }
        for row in rows
        if str(row["contact_id"] or "").strip()
    }


def _chat_contacts() -> list[dict]:
    links = _contact_user_map()
    rows = []
    for contact in ContactStore(_root()).contacts(_actor()):
        fields = contact.get("fields") if isinstance(contact.get("fields"), dict) else {}
        contact_id = str(contact.get("contact_id") or "")
        linked = links.get(contact_id)
        rows.append({
            "contact_id": contact_id,
            "display_name": str(fields.get("display_name") or "Kontakt")[:200],
            "company": str(fields.get("company") or "")[:200],
            "reachable": bool(linked and linked["username"] != _actor()),
            "chat_username": linked["username"] if linked and linked["username"] != _actor() else "",
        })
    return sorted(rows, key=lambda item: item["display_name"].casefold())


def _contact_chat_target(contact_id: str) -> tuple[dict, dict]:
    contact = ContactStore(_root()).get(str(contact_id), _actor())
    linked = _contact_user_map().get(str(contact.get("contact_id") or ""))
    if not linked or linked["username"] == _actor():
        raise ValueError("Für diesen Kontakt ist kein erreichbarer lokaler Chat-Benutzer verknüpft")
    return contact, linked


def _send_peers() -> list[dict]:
    result=[]
    for peer in FederationStore(_root()).list_peers():
        policy=peer.get("policy") if isinstance(peer.get("policy"),dict) else {}; chat=policy.get("chat") if isinstance(policy,dict) else None
        if peer.get("enabled") and isinstance(chat,dict) and chat.get("send") is True: result.append(peer)
    return result


def _require_room(room_id: str) -> dict:
    store=_store()
    try: room=store.room(room_id)
    except ValueError: abort(404)
    if not store.can_access(room_id,_actor(),is_admin=_is_admin()): abort(404)
    return room


def _display_messages(room_id: str) -> list[dict]:
    result=_features().decorate(room_id,_store().messages(room_id))
    for message in result:
        message["created_display"]=datetime.fromtimestamp(message["created_at"]).astimezone().strftime("%d.%m.%Y %H:%M")
    return result


def _sync_interaction(room_id: str, action: str, **values) -> None:
    room=_store().room(room_id)
    if not room.get("remote_peer_id"):
        return
    try:
        send_interaction(_root(),room_id,_actor(),action,**values)
    except (ValueError,PermissionError,OSError):
        # Interaction delivery is best-effort; the local chat action must remain responsive.
        pass


def _mark_room_read(room_id: str, messages: list[dict]) -> None:
    store=_store()
    if not store.is_participant(room_id,_actor()):
        return
    last_message_id=messages[-1]["message_id"] if messages else ""
    if _features().mark_read(room_id,_actor(),last_message_id):
        _sync_interaction(room_id,"read",last_message_id=last_message_id)


def _file_limit() -> int:
    default_request_limit = DEFAULT_UPLOAD_LIMIT_MIB * MIB
    configured = current_app.config.get("MAX_CONTENT_LENGTH", default_request_limit)
    if isinstance(configured, bool) or not isinstance(configured, int) or configured < 1:
        configured = default_request_limit
    media = SettingsStore(_root()).settings()["media"]
    attachment_limit = media["chat_attachment_max_bytes"] or configured
    return max(1, min(attachment_limit, configured))


def _deliver_if_remote(room: dict, message_id: str) -> None:
    if not room.get("remote_peer_id"):
        return
    try: send_message(_root(),message_id)
    except Exception as exc: flash(f"Nachricht lokal gespeichert; Federation fehlgeschlagen: {exc}")


def _reply_payload(room_id: str) -> dict:
    reply_to=str(request.form.get("reply_to") or "").strip()
    if not reply_to:
        return {}
    try: original=_store().message(reply_to)
    except ValueError: return {}
    if original["room_id"] != room_id: return {}
    return {"reply": {"message_id": original["message_id"], "sender": original["sender_username"], "body": str(original.get("body") or "")[:240]}}


def _call_targets(room_id: str) -> list[dict]:
    rows=[]
    for participant in _store().participants(room_id):
        username=str(participant.get("username") or "")
        if participant.get("participant_kind")=="local" and username==_actor():
            continue
        try: uri=sip_uri(_root(),username,"video")
        except ValueError: uri=""
        rows.append({**participant,"sip_uri":uri})
    return rows


def _forward_rooms(current_room_id: str) -> list[dict]:
    store=_store(); rows=[]
    for room in store.rooms_for(_actor(),is_admin=False):
        if room["room_id"]==current_room_id or not store.is_participant(room["room_id"],_actor()):
            continue
        rows.append(room)
    return rows


def document_transfer_rooms(root, actor: str) -> list[dict]:
    """Rooms where this actor may post a document path or attachment."""
    return ChatStore(root).rooms_for(actor, is_admin=False)


def _attachment_file(attachment_id: str):
    store=_store()
    try: item=store.attachment(attachment_id)
    except ValueError: abort(404)
    _require_room(item["room_id"])
    if not item.get("document_id") or item.get("state")!="ready": abort(404)
    try:
        documents = DocumentStore(_root())
        document = documents.get_document(item["document_id"])
        logical_path = document["last_path"]
        if not attachment_policy(document):
            if not transferable(document) or not VirtualFileSystem.from_store(_root()).allows(_actor(), logical_path, "read"):
                abort(404)
        path = resolve_file_under(documents.root, logical_path)
    except (ValueError,OSError): abort(404)
    return item,path


@bp.get("")
@bp.get("/")
@login_required
def index():
    from .chat_stale_hints import suggest_stale_rooms

    store=_store(); rooms=store.rooms_for(_actor(),is_admin=_is_admin())
    for room in rooms: room["participants"]=store.participants(room["room_id"])
    return render_template("chat/index.html",rooms=rooms,users=_active_users(),peers=_send_peers(),chat_contacts=_chat_contacts(),
                           stale_hints=suggest_stale_rooms(rooms))


@bp.post("/contacts/<contact_id>/start")
@login_required
def start_contact_chat(contact_id: str):
    try:
        contact, target = _contact_chat_target(contact_id)
        store = _store()
        existing = store.direct_local_room(_actor(), target["username"])
        if existing is not None:
            return redirect(url_for("chat.room", room_id=existing["room_id"]))
        fields = contact.get("fields") if isinstance(contact.get("fields"), dict) else {}
        title = str(fields.get("display_name") or target["display_name"] or target["username"])[:200]
        room = store.create_room(title, _actor(), [target["username"]])
        return redirect(url_for("chat.room", room_id=room["room_id"]))
    except ValueError as exc:
        flash(str(exc))
        return redirect(url_for("chat.index"))


@bp.get("/status")
@login_required
def status_page():
    users = [
        user for user in _active_users()
        if user["username"] != _actor()
    ]
    return render_template(
        "chat/status.html",
        visible_statuses=_statuses().visible_for(_actor()),
        own_statuses=_statuses().own(_actor()),
        users=users,
        forward_rooms=_forward_rooms(""),
    )


@bp.post("/status")
@login_required
def publish_status():
    active = {user["username"] for user in _active_users() if user["username"] != _actor()}
    viewers = [value for value in request.form.getlist("viewers") if value in active]
    try:
        _statuses().publish(_actor(), request.form.get("body", ""), viewers=viewers)
        flash("Status veröffentlicht. Er läuft automatisch nach spätestens 24 Stunden ab.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("chat.status_page"))


@bp.post("/status/<status_id>/forward")
@login_required
def forward_status(status_id: str):
    try:
        status = _statuses().get_for_actor(status_id, _actor())
        target_id = str(request.form.get("target_room_id") or "").strip()
        _require_room(target_id)
        store = _store()
        if not store.is_participant(target_id, _actor()):
            abort(403)
        participants = store.participants(target_id)
        if any(item.get("participant_kind") != "local" for item in participants):
            raise ValueError("Status kann nicht an föderierte Teilnehmer weitergeleitet werden")
        audience = {str(status["owner"]), *[str(value) for value in status.get("viewers", [])]}
        target_users = {str(item.get("username") or "") for item in participants}
        if not target_users <= audience:
            raise ValueError("Der Zielchat enthält Teilnehmer außerhalb der Statusfreigabe")
        store.add_message(
            target_id,
            _actor(),
            str(status.get("body") or ""),
            message_type="request",
            payload={
                "share": {
                    "kind": "status",
                    "status_id": str(status["status_id"]),
                    "owner": str(status["owner"]),
                }
            },
        )
        flash("Status in den Chat weitergeleitet.")
        return redirect(url_for("chat.room", room_id=target_id) + "#latest")
    except (ValueError, PermissionError) as exc:
        flash(str(exc))
        return redirect(url_for("chat.status_page"))


@bp.post("/status/<status_id>/delete")
@login_required
def delete_status(status_id: str):
    try:
        _statuses().remove(status_id, _actor())
        flash("Status entfernt.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("chat.status_page"))


@bp.post("/rooms")
@login_required
def create_room():
    active={x["username"] for x in _active_users()}; selected=[x for x in request.form.getlist("local_users") if x in active]; peer_id=str(request.form.get("remote_peer_id") or "").strip()
    if peer_id and peer_id not in {x["peer_id"] for x in _send_peers()}:
        flash("Der gewählte Federation-Peer ist für Chat-Versand nicht freigegeben."); return redirect(url_for("chat.index"))
    remote_users=sorted({x.strip() for x in str(request.form.get("remote_users") or "").split(",") if x.strip()})
    try:
        room=_store().create_room(request.form.get("title","Chat"),_actor(),selected,remote_peer_id=peer_id,remote_users=remote_users)
        return redirect(url_for("chat.room",room_id=room["room_id"]))
    except ValueError as exc: flash(str(exc)); return redirect(url_for("chat.index"))


@bp.get("/rooms/<room_id>")
@login_required
def room(room_id: str):
    room_data=_require_room(room_id); store=_store(); messages=_display_messages(room_id); _mark_room_read(room_id,messages)
    from .chat_question_hints import suggest_open_questions
    return render_template(
        "chat/room.html",room=room_data,participants=store.participants(room_id),messages=messages,question_hints=suggest_open_questions(messages),
        may_send=store.is_participant(room_id,_actor()),share_choices=share_choices(_root(),_actor()),
        reactions=sorted(ALLOWED_REACTIONS),call_settings=call_settings(_root()),call_targets=_call_targets(room_id),
        forward_rooms=_forward_rooms(room_id),
    )


@bp.get("/rooms/<room_id>/messages-fragment")
@login_required
def messages_fragment(room_id: str):
    room_data=_require_room(room_id); messages=_display_messages(room_id); _mark_room_read(room_id,messages)
    return render_template(
        "chat/_messages.html",room=room_data,messages=messages,may_send=_store().is_participant(room_id,_actor()),
        reactions=sorted(ALLOWED_REACTIONS),forward_rooms=_forward_rooms(room_id),
    )


@bp.post("/rooms/<room_id>/messages")
@login_required
def post_message(room_id: str):
    room_data=_require_room(room_id); store=_store()
    if not store.is_participant(room_id,_actor()): abort(403)
    body=str(request.form.get("body") or "").strip(); files=[x for x in request.files.getlist("attachments") if x and x.filename]
    if len(files)>MAX_FILES_PER_MESSAGE: flash(f"Maximal {MAX_FILES_PER_MESSAGE} Anhänge pro Nachricht."); return redirect(url_for("chat.room",room_id=room_id))
    if not body and not files: flash("Nachricht oder Anhang fehlt."); return redirect(url_for("chat.room",room_id=room_id))
    visibility="chat" if request.form.get("private_files")=="1" else "documents"; message=store.add_message(room_id,_actor(),body,payload=_reply_payload(room_id)); limit=_file_limit()
    try:
        for upload in files:
            data=upload.read(limit+1)
            if len(data)>limit: raise ValueError(f"Anhang {upload.filename} überschreitet das Chat-Upload-Limit")
            aid=str(uuid.uuid4()); digest=hashlib.sha256(data).hexdigest(); document=save_attachment(_root(),data,upload.filename,_actor(),room_id=room_id,attachment_id=aid,local_users=store.local_users(room_id),admin_users=_admin_users(),visibility=visibility,max_bytes=limit)
            store.register_attachment(message["message_id"],aid,upload.filename,upload.mimetype or guessed_mime(upload.filename),len(data),digest,visibility,document_id=document["document_id"],state="ready")
        _deliver_if_remote(room_data,message["message_id"])
        return redirect(url_for("chat.room",room_id=room_id)+"#latest")
    except (ValueError,OSError,RuntimeError) as exc:
        flash(f"Nachricht wurde gespeichert, aber ein Anhang konnte nicht verarbeitet werden: {exc}"); return redirect(url_for("chat.room",room_id=room_id))


@bp.post("/rooms/<room_id>/share")
@login_required
def share_object(room_id: str):
    room_data=_require_room(room_id); store=_store()
    if not store.is_participant(room_id,_actor()): abort(403)
    try:
        kind=str(request.form.get("kind") or "").strip().casefold()
        reference = str(request.form.get("object_id") or "").strip()
        if kind == "document":
            # Document options may submit either catalog ID or a logical path.
            # DocumentStore resolves registered catalog entries only; never open
            # a user supplied path directly from this endpoint.
            reference = str(request.form.get("document_id") or request.form.get("path") or reference).strip()
            document = DocumentStore(_root()).get_document(reference)
            if not transferable(document):
                raise ValueError("Dieses geschützte oder nicht freigegebene Dokument kann nicht in den Chat übertragen werden")
            document_path = str(document.get("last_path") or "").strip()
            if not document_path:
                raise ValueError("Für dieses Dokument ist kein logischer Pfad verfügbar")
            access = VirtualFileSystem.from_store(_root())
            for username in store.local_users(room_id):
                if not access.allows(username, document_path, "read"):
                    raise ValueError("Nicht alle Chat-Teilnehmer dürfen auf dieses Dokument zugreifen")
            mode = request.form.get("mode", "file")
            if mode not in {"path", "file"}:
                abort(400)
            if mode == "path":
                message = store.add_message(room_id, _actor(), document_path, payload=_reply_payload(room_id))
                _deliver_if_remote(room_data, message["message_id"])
                return redirect(url_for("chat.room",room_id=room_id)+"#latest")
        card=build_share_card(_root(),kind,reference, _actor(),include_vcard=(kind=="contact" and request.form.get("include_vcard")=="1"))
        message_type="contact" if kind=="contact" else "request"
        if kind == "document":
            path = resolve_file_under(_root(), document_path)
            data_size = path.stat().st_size
            digest = str(document.get("sha256") or "").casefold()
            if len(digest) != 64:
                digest = sha256_file(path)
        message = store.add_message(
            room_id, _actor(), str(request.form.get("comment") or "").strip(),
            message_type=message_type, payload={"share": card, **_reply_payload(room_id)},
        )
        if kind == "document":
            store.register_attachment(
                message["message_id"], str(uuid.uuid4()), path.name, guessed_mime(path.name),
                data_size, digest, "chat", document_id=card["object_id"], state="ready",
            )
        _deliver_if_remote(room_data,message["message_id"])
        return redirect(url_for("chat.room",room_id=room_id)+"#latest")
    except (ValueError,OSError,RuntimeError) as exc:
        flash(f"Objekt konnte nicht geteilt werden: {exc}"); return redirect(url_for("chat.room",room_id=room_id))


@bp.get("/messages/<message_id>/contact.vcf")
@login_required
def contact_vcard(message_id: str):
    try:
        message = _store().message(message_id)
        _require_room(message["room_id"])
        share = message.get("payload", {}).get("share", {})
        if message.get("message_type") != "contact" or share.get("kind") != "contact":
            abort(404)
        card = str(share.get("vcard") or "")
        if not card.startswith("BEGIN:VCARD"):
            abort(404)
        filename = "contact.vcf"
        return Response(
            card,
            mimetype="text/vcard; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except (ValueError, PermissionError):
        abort(404)


@bp.post("/messages/<message_id>/reaction")
@login_required
def react(message_id: str):
    try:
        message=_store().message(message_id); _require_room(message["room_id"]); emoji=str(request.form.get("emoji") or ""); active=_features().toggle_reaction(message_id,_actor(),emoji)
        _sync_interaction(message["room_id"],"reaction",message_id=message_id,emoji=emoji,active=active)
        return redirect(url_for("chat.room",room_id=message["room_id"])+f"#message-{message_id}")
    except (ValueError,PermissionError) as exc:
        flash(str(exc)); return redirect(url_for("chat.index"))


@bp.post("/messages/<message_id>/retract")
@login_required
def retract_message(message_id: str):
    try:
        message=_store().message(message_id); _require_room(message["room_id"]); _features().retract(message_id,_actor(),is_admin=_is_admin()); _sync_interaction(message["room_id"],"retract",message_id=message_id)
        return redirect(url_for("chat.room",room_id=message["room_id"])+f"#message-{message_id}")
    except (ValueError,PermissionError) as exc:
        flash(str(exc)); return redirect(url_for("chat.index"))


@bp.post("/messages/<message_id>/forward")
@login_required
def forward_message(message_id: str):
    try:
        source=_store().message(message_id); _require_room(source["room_id"]); target_id=str(request.form.get("target_room_id") or "").strip(); target=_require_room(target_id); store=_store()
        if not store.is_participant(target_id,_actor()): abort(403)
        if message_id in _features().retracted_ids(source["room_id"]): raise ValueError("Zurückgezogene Nachrichten können nicht weitergeleitet werden")
        payload=dict(source.get("payload") or {}); payload.pop("reply",None); payload["forwarded_from"]={"message_id":source["message_id"],"sender":source["sender_username"]}
        forwarded=store.add_message(target_id,_actor(),source.get("body") or "",message_type=source.get("message_type") or "text",payload=payload)
        full=next((item for item in store.messages(source["room_id"],limit=1000) if item["message_id"]==source["message_id"]),source)
        for attachment in full.get("attachments",[]):
            if not attachment.get("document_id") or attachment.get("state")!="ready": continue
            store.register_attachment(forwarded["message_id"],str(uuid.uuid4()),attachment["filename"],attachment["mime_type"],attachment["size"],attachment["sha256"],"chat",document_id=attachment["document_id"],state="ready")
        _deliver_if_remote(target,forwarded["message_id"])
        return redirect(url_for("chat.room",room_id=target_id)+"#latest")
    except (ValueError,PermissionError,OSError,RuntimeError) as exc:
        flash(f"Nachricht konnte nicht weitergeleitet werden: {exc}"); return redirect(url_for("chat.index"))


@bp.post("/rooms/<room_id>/calls")
@login_required
def start_call(room_id: str):
    room_data=_require_room(room_id); store=_store()
    if not store.is_participant(room_id,_actor()): abort(403)
    call_type=str(request.form.get("call_type") or "audio").casefold(); target=str(request.form.get("target") or "").strip()
    try:
        allowed={str(row.get("username") or "") for row in store.participants(room_id) if not (row.get("participant_kind")=="local" and row.get("username")==_actor())}
        if target not in allowed: raise ValueError("Anrufziel ist kein Teilnehmer dieses Chats")
        uri=sip_uri(_root(),target,call_type)
        if not uri:
            raise ValueError("SIP-Server ist noch nicht konfiguriert. Unter Telefonie reicht zunächst Server + Standardport 5060/UDP.")
        message=store.add_message(room_id,_actor(),"",message_type="request",payload={"share":{"kind":"call","call_type":call_type,"target":target,"sip_uri":uri}})
        _deliver_if_remote(room_data,message["message_id"])
        return redirect(uri,code=303)
    except ValueError as exc:
        flash(str(exc)); return redirect(url_for("chat.room",room_id=room_id))


@bp.post("/messages/<message_id>/retry")
@login_required
def retry_message(message_id: str):
    try:
        message=_store().message(message_id); _require_room(message["room_id"])
        if not _store().is_participant(message["room_id"],_actor()): abort(403)
        send_message(_root(),message_id); flash("Federation-Zustellung abgeschlossen."); return redirect(url_for("chat.room",room_id=message["room_id"]))
    except (ValueError,PermissionError,OSError) as exc: flash(f"Erneute Zustellung fehlgeschlagen: {exc}"); return redirect(url_for("chat.index"))


@bp.get("/attachments/<attachment_id>")
@login_required
def attachment(attachment_id: str):
    item,path=_attachment_file(attachment_id)
    response=send_file(path,as_attachment=True,download_name=item["filename"],mimetype=item["mime_type"],conditional=True); response.headers["Cache-Control"]="private, no-store"; return response


@bp.get("/attachments/<attachment_id>/preview")
@login_required
def attachment_preview(attachment_id: str):
    item,path=_attachment_file(attachment_id); mime=str(item.get("mime_type") or "")
    if not mime.startswith(_PREVIEW_PREFIXES): abort(404)
    response=send_file(path,as_attachment=False,mimetype=mime,conditional=True); response.headers["Cache-Control"]="private, no-store"; response.headers["X-Content-Type-Options"]="nosniff"; return response


@bp.get("/rooms/<room_id>/state.json")
@login_required
def room_state(room_id: str):
    room_data=_require_room(room_id); messages=_display_messages(room_id); _mark_room_read(room_id,messages)
    return jsonify({"room_id":room_data["room_id"],"message_count":len(messages),"last_message_id":messages[-1]["message_id"] if messages else ""})


from .chat_agent_profiles import register_agent_profile_routes as _register_agent_profile_routes
_register_agent_profile_routes(bp)

from .chat_private_agent import register_private_agent_transcript_routes as _register_private_agent_transcript_routes
_register_private_agent_transcript_routes(bp)

from .chat_agent_first_turn import register_agent_local_first_turn as _register_agent_local_first_turn
_register_agent_local_first_turn(bp)

from .chat_agent_schedules import register_agent_schedule_routes as _register_agent_schedule_routes
_register_agent_schedule_routes(bp)
