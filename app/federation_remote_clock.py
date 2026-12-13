"""Read the local clock only for a directly authorized, authenticated peer."""
from __future__ import annotations

from flask import Blueprint, current_app, jsonify, request

from .federation_peer_auth import authenticate
from .federation_store import FederationStore
from .local_system_status import local_time
from .v2.federation_policy import FederationPolicyStore

bp = Blueprint("federation_remote_clock", __name__, url_prefix="/federation/v1/remote")
OBJECT_REF = "service:remote-clock"


@bp.after_request
def no_cache(response):
    response.cache_control.private = True
    response.cache_control.no_store = True
    return response


@bp.get("/clock")
def clock():
    # Fixed read-only request: it cannot select a destination, command, or file.
    if request.query_string or request.content_length not in (None, 0) or request.headers.get("Transfer-Encoding"):
        return jsonify(error="invalid_request"), 400
    root = current_app.config["DOCUMENT_ROOT"]
    try:
        peer_id = authenticate(root, request)
    except (TypeError, ValueError):
        return jsonify(error="peer_authentication_required"), 401

    peer = FederationStore(root).get_peer(peer_id)
    policy = peer.get("policy") if peer and peer.get("enabled") is True else None
    clock_policy = policy.get("remote_clock") if isinstance(policy, dict) else None
    if not isinstance(clock_policy, dict) or clock_policy.get("send") is not True:
        return jsonify(error="clock_not_shared"), 403

    decision = FederationPolicyStore(root).decision(
        [peer_id], scope="metadata", target_peer=peer_id, object_refs=(OBJECT_REF,),
    )
    if not decision.allowed:
        return jsonify(error="clock_not_shared"), 403

    now = local_time()
    return jsonify(version=1, kind="clock", time=now.isoformat(timespec="seconds"), timezone=now.tzname())
