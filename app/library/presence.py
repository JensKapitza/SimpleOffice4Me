"""Physical observations on exact copies, independent of loans and assignments."""

from uuid import UUID


class PresenceRefused(ValueError):
    """An observation cannot produce the requested physical transition."""


def exact_copy_id(value: str) -> str:
    if not isinstance(value, str) or len(value) != 36:
        raise PresenceRefused("invalid_copy")
    try:
        identifier = str(UUID(value))
    except ValueError as exc:
        raise PresenceRefused("invalid_copy") from exc
    if value.lower() != identifier:
        raise PresenceRefused("invalid_copy")
    return identifier


def _box_location_id(state: dict, box_code: str) -> str:
    if "location_codes" in state:
        # The registry is introduced separately. Older libraries use exact primary
        # labels, but persisted history must never silently fall back to those labels.
        try:
            from .location_codes import resolve_code
        except ModuleNotFoundError as exc:
            if exc.name != f"{__package__}.location_codes":
                raise
            raise PresenceRefused("invalid_box") from exc
        try:
            resolution = resolve_code(state, box_code)
        except ValueError as exc:
            raise PresenceRefused("invalid_box") from exc
        if resolution["status"] != "single":
            raise PresenceRefused("invalid_box")
        location_id, = resolution["active"]
        return location_id
    boxes = [row for row in state["locations"] if isinstance(row, dict)
             and row.get("code") == box_code and row.get("location_id")]
    if len(boxes) != 1:
        raise PresenceRefused("invalid_box")
    return boxes[0]["location_id"]


def observe(state: dict, object_id: str, box_code: str, action: str, movement_id: str,
            *, actor: str, recorded_at: str, new_id: str) -> tuple[dict, bool]:
    """Apply one transition. Call inside the store's existing write lock."""
    object_id = exact_copy_id(object_id)
    if not actor or action not in ("take", "return"):
        raise PresenceRefused("invalid_action")
    if not isinstance(box_code, str) or not 1 <= len(box_code) <= 80:
        raise PresenceRefused("invalid_box")
    seen_at = _box_location_id(state, box_code)
    records = state.setdefault("presence", {})
    prior = records.get(object_id)
    if action == "take":
        if prior and not prior.get("returned_at"):
            if prior["expected_location_id"] != seen_at:
                return {**prior, "status": "wrong_box"}, False
            return {**prior, "status": "already_pending"}, False
        expected = state["assignments"].get(object_id, {}).get("location_id")
        if not expected:
            raise PresenceRefused("unassigned_copy")
        if expected != seen_at:
            return {"object_id": object_id, "expected_location_id": expected, "status": "wrong_box"}, False
        record = {
            "object_id": object_id, "movement_id": new_id, "expected_location_id": expected,
            "taken_by": actor, "taken_at": recorded_at, "returned_by": "", "returned_at": "",
        }
        status = "taken"
    else:
        if not prior or not movement_id or prior.get("movement_id") != movement_id:
            raise PresenceRefused("stale_movement")
        if prior["expected_location_id"] != seen_at:
            return {**prior, "status": "wrong_box"}, False
        if prior.get("returned_at"):
            return {**prior, "status": "already_returned"}, False
        record = {**prior, "returned_by": actor, "returned_at": recorded_at}
        status = "returned"
    records[object_id] = record
    return {**record, "status": status}, True


def recent_observations(events: list, limit: int = 20) -> list[dict]:
    """Only accepted physical events, newest first and bounded for the UI."""
    selected = []
    for row in reversed(events):
        if not isinstance(row, dict) or row.get("kind") not in ("physical_copy_taken", "physical_copy_returned"):
            continue
        detail = row.get("detail")
        if not isinstance(detail, dict) or not detail.get("object_id") or not detail.get("expected_location_id"):
            continue
        selected.append({
            "kind": row["kind"], "actor": row.get("actor", ""), "at": row.get("at", ""),
            "object_id": detail["object_id"], "location_id": detail["expected_location_id"],
        })
        if len(selected) >= limit:
            break
    return selected
