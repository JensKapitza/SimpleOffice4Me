"""Private document case memberships, independent of folders and tags."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import unicodedata
from uuid import uuid4

from .document_store_core import CONTROL_DIR, atomic_json_write
from .file_lock import exclusive_file_lock
from .safe_paths import SAFE_DOCUMENT_ID

_CASE_ID = re.compile(r"[0-9a-f]{32}")
MAX_CASES = 200
MAX_MEMBERS = 500
MAX_BATCH = 50
MAX_TITLE = 120
MAX_TAG = 80
CASE_STATUSES = ("open", "in_progress", "closed")


class CaseStatusChanged(Exception):
    """The submitted status no longer matches the current case status."""


def candidate_tags(document: dict) -> tuple[str, ...]:
    tags = document.get("tags")
    if not isinstance(tags, list):
        return ()
    return tuple({
        unicodedata.normalize("NFC", value.strip())
        for value in tags
        if isinstance(value, str) and 0 < len(value.strip()) <= MAX_TAG
        and not any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
    })


def tag_cloud(documents, limit: int = 40) -> list[tuple[str, int, str]]:
    """Aggregate only the already authorized documents passed by the caller."""
    counts: dict[str, int] = {}
    labels: dict[str, str] = {}
    for document in documents:
        keys = {}
        for tag in sorted(candidate_tags(document)):
            keys.setdefault(tag.casefold(), tag)
        for key, label in keys.items():
            counts[key] = counts.get(key, 0) + 1
            labels.setdefault(key, label)
    ordered = sorted(counts, key=lambda key: (-counts[key], key))
    return [(labels[key], counts[key], key) for key in ordered[:limit]]


class DocumentCases:
    def __init__(self, root: str | Path, actor: str):
        if not isinstance(actor, str) or not actor:
            raise ValueError("case owner required")
        actor_key = hashlib.sha256(actor.encode("utf-8")).hexdigest()
        self.path = Path(root) / CONTROL_DIR / "document-cases" / f"{actor_key}.json"

    def _load(self) -> dict:
        try:
            with self.path.open("r", encoding="utf-8") as source:
                raw = source.read(24 * 1024 * 1024 + 1)
        except FileNotFoundError:
            return {}
        if len(raw) > 24 * 1024 * 1024:
            raise ValueError("case index too large")
        records = json.loads(raw)
        if not isinstance(records, dict) or len(records) > MAX_CASES:
            raise ValueError("invalid case index")
        for key, record in records.items():
            if (not _CASE_ID.fullmatch(key) or not isinstance(record, dict)
                    or not isinstance(record.get("title"), str)
                    or not 1 <= len(record["title"]) <= MAX_TITLE
                    or record.get("status") not in (None, *CASE_STATUSES)
                    or not isinstance(record.get("members"), list)
                    or len(record["members"]) > MAX_MEMBERS
                    or any(not isinstance(member, str) or not SAFE_DOCUMENT_ID.fullmatch(member)
                           for member in record["members"])):
                raise ValueError("invalid case record")
        return records

    def _save(self, records: dict) -> None:
        atomic_json_write(self.path, records)

    def summaries(self, *, include_status: bool = False) -> list[dict]:
        rows = []
        for case_id, item in self._load().items():
            row = {"id": case_id, "title": item["title"]}
            if include_status:
                row["status"] = item.get("status")
            rows.append(row)
        return sorted(rows, key=lambda item: (item["title"].casefold(), item["id"]))

    @staticmethod
    def _find(records, case_id: str) -> dict:
        if not _CASE_ID.fullmatch(case_id) or case_id not in records:
            raise KeyError(case_id)
        return records[case_id]

    def get(self, case_id: str) -> dict:
        return self._find(self._load(), case_id)

    def create(self, title: str) -> str:
        title = unicodedata.normalize("NFC", title.strip())
        if not 1 <= len(title) <= MAX_TITLE or any(ord(char) < 32 or ord(char) == 127 for char in title):
            raise ValueError("invalid case title")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(self.path.with_suffix(".lock")):
            records = self._load()
            if len(records) >= MAX_CASES:
                raise ValueError("case limit reached")
            case_id = uuid4().hex
            records[case_id] = {"title": title, "members": []}
            self._save(records)
            return case_id

    def set_status(self, case_id: str, expected: str | None, status: str) -> None:
        """Compare and set only this case's status under the membership lock."""
        if expected not in (None, *CASE_STATUSES) or status not in CASE_STATUSES:
            raise ValueError("invalid case status")
        self.get(case_id)
        with exclusive_file_lock(self.path.with_suffix(".lock")):
            records = self._load()
            case = self._find(records, case_id)
            if case.get("status") != expected:
                raise CaseStatusChanged()
            if status != expected:
                case["status"] = status
                self._save(records)

    def add(self, case_id: str, document_ids: list[str], visible) -> int:
        if not 1 <= len(document_ids) <= MAX_BATCH or any(
            not SAFE_DOCUMENT_ID.fullmatch(value) for value in document_ids
        ):
            raise ValueError("invalid selection")
        self.get(case_id)
        with exclusive_file_lock(self.path.with_suffix(".lock")):
            records = self._load()
            case = self._find(records, case_id)
            selected = list(dict.fromkeys(document_ids))
            if not all(visible(value) for value in selected):
                raise PermissionError("selected document unavailable")
            members = list(dict.fromkeys(case["members"] + selected))
            if len(members) > MAX_MEMBERS:
                raise ValueError("case member limit reached")
            added = len(members) - len(case["members"])
            if added > 0:
                case["members"] = members
                self._save(records)
            return max(0, added)

    def remove(self, case_id: str, document_id: str, visible) -> None:
        if not SAFE_DOCUMENT_ID.fullmatch(document_id):
            raise ValueError("invalid selection")
        self.get(case_id)
        with exclusive_file_lock(self.path.with_suffix(".lock")):
            records = self._load()
            case = self._find(records, case_id)
            if not visible(document_id):
                raise PermissionError("selected document unavailable")
            if document_id in case["members"]:
                case["members"] = [value for value in case["members"] if value != document_id]
                self._save(records)
