"""Authenticated quick-search JSON contract, without document navigation."""
from __future__ import annotations

import re

from peer_to_peer_safety import validate_local_browser_target, validate_same_origin_target
from route_inventory import QUICK_SEARCH_COLLECTION_ROUTE


def probe_quick_search_collection(api_request, *, base_url: str) -> dict[str, int]:
    validate_local_browser_target(base_url=base_url)
    shell_url = base_url.rstrip("/") + "/documents/quick-search"
    collection_url = base_url.rstrip("/") + QUICK_SEARCH_COLLECTION_ROUTE
    validate_same_origin_target(base_url=base_url, target_url=shell_url)
    validate_same_origin_target(base_url=base_url, target_url=collection_url)

    shell = api_request.get(shell_url, max_redirects=0)
    if (shell.status != 200 or shell.url != shell_url
            or not shell.headers.get("content-type", "").casefold().startswith("text/html")
            or shell.headers.get("cache-control") != "private, no-store"):
        raise RuntimeError("Quick-search authenticated HTML is unavailable")
    body = shell.text()
    collection = re.search(r'data-quick-collection="([^"]+)"', body)
    scope = re.search(r'data-quick-collection-scope="([0-9a-f]{64})"', body)
    if not collection or collection.group(1) != QUICK_SEARCH_COLLECTION_ROUTE or not scope:
        raise RuntimeError("Quick-search HTML lacks the expected scoped collection contract")

    value = scope.group(1)
    denied = api_request.get(collection_url, max_redirects=0)
    allowed = api_request.get(collection_url, headers={"X-Quick-Search-Scope": value}, max_redirects=0)
    for response, status, expected in ((denied, 404, {"items": []}),
                                       (allowed, 200, {"scope": value, "items": []})):
        if (response.status != status or response.url != collection_url
                or response.headers.get("content-type", "").split(";", 1)[0].casefold() != "application/json"
                or response.headers.get("cache-control") != "private, no-store"
                or response.headers.get("referrer-policy") != "no-referrer"
                or response.json() != expected):
            raise RuntimeError(f"Quick-search scoped JSON did not satisfy HTTP {status} contract")
    # Report status codes only; do not persist a user's scope value or payload.
    return {"shell": shell.status, "unscoped": denied.status, "scoped": allowed.status}
