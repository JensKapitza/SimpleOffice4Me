"""Read-only measurements from the running SimpleOffice instance."""
from __future__ import annotations

import json
import os
import shutil
import stat
import time
from datetime import datetime
from pathlib import Path


def is_local_agent_selection(agent_ids: list[str]) -> bool:
    """Accept only the default or a single explicit local source."""
    return agent_ids in ([], ["local"])


def local_time() -> datetime:
    return datetime.now().astimezone()


def document_storage_usage(root: str | Path):
    # Never enumerate mounts or accept a path supplied by the browser.
    return shutil.disk_usage(root)


def local_capabilities(root: str | Path, *, documents_allowed: bool) -> dict:
    now = local_time()
    result = {
        "time": now.isoformat(timespec="seconds"),
        "timezone": now.tzname(),
        "storage_status": "denied",
        "storage": None,
    }
    if not documents_allowed:
        return result
    try:
        result["storage"] = document_storage_usage(root)
    except OSError:
        result["storage_status"] = "unavailable"
    else:
        result["storage_status"] = "available"
    return result


_SMART_REPORT_TTL = 120
_SMART_REPORT_MAX_BYTES = 4096


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate SMART report field")
    return fields


def _configured_smart_health() -> dict | None:
    # Deployment-owned normalized report only: no request path or disk command.
    path = os.environ.get("SIMPLEOFFICE_SMART_STATUS_FILE", "")
    if not path or not Path(path).is_absolute() or "\x00" in path:
        return None
    try:
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        descriptor = os.open(path, flags)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                return None
            # Keep ownership even if constructing the buffered stream fails.
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                raw = stream.read(_SMART_REPORT_MAX_BYTES + 1)
        finally:
            os.close(descriptor)
        if len(raw) > _SMART_REPORT_MAX_BYTES:
            return None
        report = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (OSError, ValueError, RecursionError, AttributeError):
        return None
    now = int(time.time())
    if (type(report) is not dict or set(report) != {"schema", "checked_at", "healthy"}
            or type(report["schema"]) is not int or report["schema"] != 1
            or type(report["checked_at"]) is not int
            or not 1 <= report["checked_at"] <= now < report["checked_at"] + _SMART_REPORT_TTL
            or type(report["healthy"]) is not int or report["healthy"] not in (0, 1)):
        return None
    return {"healthy": report["healthy"], "checked_at": report["checked_at"]}


def local_capability_catalog(
    root: str | Path, *, documents_allowed: bool, document_browser_url: str,
    smart_allowed: bool = False,
) -> dict:
    """Describe local capabilities using the same measurements for HTML and JSON."""
    snapshot = local_capabilities(root, documents_allowed=documents_allowed)
    storage = {"kind": "status", "status": snapshot["storage_status"]}
    if snapshot["storage"] is not None:
        usage = snapshot["storage"]
        storage["value"] = {"total": usage.total, "used": usage.used, "free": usage.free}
    documents = {"kind": "web", "status": "denied"}
    if documents_allowed:
        documents.update(status="available", href=document_browser_url)
    smart = {"kind": "status", "status": "unavailable"}
    if smart_allowed and (health := _configured_smart_health()) is not None:
        smart.update(status="available", value=health)
    return {
        "clock": {"kind": "status", "status": "available", "value": {
            "time": snapshot["time"], "timezone": snapshot["timezone"],
        }},
        "storage": storage,
        "smart": smart,
        "documents": documents,
    }
