"""Read-only measurements from the running SimpleOffice instance."""
from __future__ import annotations

import shutil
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


def local_capability_catalog(
    root: str | Path, *, documents_allowed: bool, document_browser_url: str,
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
    return {
        "clock": {"kind": "status", "status": "available", "value": {
            "time": snapshot["time"], "timezone": snapshot["timezone"],
        }},
        "storage": storage,
        "smart": {"kind": "status", "status": "unavailable"},
        "documents": documents,
    }
