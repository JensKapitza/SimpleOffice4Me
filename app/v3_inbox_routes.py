"""Admin/user view for the optional universal inbox provenance layer."""
from __future__ import annotations

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for

from .auth import login_required
from .v3_capabilities import enabled
from .v3_inbox import InboxStore

bp=Blueprint("v3_inbox",__name__,url_prefix="/documents/inbox-v3")

@bp.after_request
def keep_inbox_responses_private(response):
    response.cache_control.private = True
    response.cache_control.no_store = True
    return response


@bp.app_context_processor
def inbox_capability_context():
    return {"v3_inbox_enabled": enabled("v3.inbox")}



@bp.get("")
@login_required
def index():
    from .inbox_stuck_hints import suggest_inbox_attention

    if not enabled("v3.inbox"):
        return render_template(
            "documents/v3_inbox.html",
            enabled=False,
            items=[],
            source="",
            status="",
        )
    store=InboxStore(current_app.config["DOCUMENT_ROOT"])
    source=request.args.get("source","").strip()
    status=request.args.get("status","").strip()
    items=store.list(
        actor=str(g.user["username"]),
        is_admin=bool(g.user["is_admin"]),
        source=source,
        status=status,
    )
    return render_template(
        "documents/v3_inbox.html",
        enabled=True,
        items=items,
        source=source,
        status=status,
        attention_hints=suggest_inbox_attention(items),
    )


@bp.get("/<item_id>")
@login_required
def detail(item_id):
    if not enabled("v3.inbox"):
        abort(404)
    store=InboxStore(current_app.config["DOCUMENT_ROOT"])
    try:
        item=store.get(item_id)
    except LookupError:
        abort(404)
    if item.actor != str(g.user["username"]) and not g.user["is_admin"]:
        abort(404)
    return render_template(
        "documents/v3_inbox_detail.html",
        item=item,
        steps=store.steps(item_id),
    )


@bp.post("/<item_id>/assign")
@login_required
def assign(item_id):
    if not enabled("v3.inbox"):
        abort(404)
    store=InboxStore(current_app.config["DOCUMENT_ROOT"])
    try:
        item=store.get(item_id)
        if item.actor != str(g.user["username"]) and not g.user["is_admin"]:
            abort(404)
        store.assign(
            item_id,
            request.form.get("target_type",""),
            request.form.get("target_id",""),
            str(g.user["username"]),
        )
    except (LookupError,ValueError):
        abort(400)
    return redirect(url_for("v3_inbox.detail",item_id=item_id))
