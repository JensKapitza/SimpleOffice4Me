"""Versioned, geometry-only scan templates scoped to an authorized folder."""

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import uuid

from .document_store_core import CONTROL_DIR, atomic_json_write
from .file_lock import exclusive_file_lock

_MAX_VERSIONS = 32
_MAX_TARGETS = 24
_MAX_LEDGER_BYTES = 512 * 1024
_ID = re.compile(r"[0-9a-f]{32,64}")
_REGION_TYPES = frozenset({"folio", "identity", "balance", "booking_table"})


@dataclass(frozen=True)
class FolderScanRevision:
    version: int
    digest: str
    layout: dict


@dataclass(frozen=True)
class FolderScanTarget:
    folder_id: str
    label: str


class FolderScanProfileConflict(ValueError):
    """The editor's expected version is no longer current."""


class FolderScanGeometryRequired(ValueError):
    """Legacy payloads cannot replace explicitly configured statement geometry."""


def _bounds(value) -> list[float]:
    if not isinstance(value, (tuple, list)) or len(value) != 4 or any(
        type(item) not in {int, float} or not 0 <= item <= 1 or not math.isfinite(item)
        for item in value
    ) or not (value[0] < value[2] and value[1] < value[3]):
        raise ValueError("invalid template region")
    return [float(item) for item in value]


def _statement_geometry(value) -> dict:
    from .finance_scan_rows import parse_statement_rows

    keys = {"booking_band", "columns", "folio", "opening", "closing"}
    if (not isinstance(value, dict) or set(value) - keys
            or not {"booking_band", "columns", "folio"} <= set(value)):
        raise ValueError("invalid statement geometry")
    raw_columns = value["columns"]
    if not isinstance(raw_columns, dict) or not 1 <= len(raw_columns) <= 10:
        raise ValueError("invalid statement columns")

    def interval(raw):
        if not isinstance(raw, (list, tuple)) or len(raw) != 2:
            raise ValueError("invalid statement interval")
        return _bounds([raw[0], 0, raw[1], 1])[::2]

    band = interval(value["booking_band"])
    columns = {key: interval(bounds) for key, bounds in raw_columns.items()}
    parse_statement_rows((), columns, top=band[0], bottom=band[1])
    result = {"booking_band": band, "columns": columns}
    for key in ("folio", "opening", "closing"):
        if key not in value:
            continue
        bounds = _bounds(value[key])
        if not (bounds[3] <= band[0] or bounds[1] >= band[1]):
            raise ValueError("statement field overlaps booking area")
        result[key] = bounds
    return result


def clean_scan_layout(layout: object) -> dict:
    """Accept only known layout fields; reject documents, labels, and raw values."""
    if (not isinstance(layout, dict) or set(layout) - {"version", "groups", "regions", "statement"}
            or type(layout.get("version")) is not int or layout["version"] not in {1, 2}
            or ("statement" in layout) != (layout["version"] == 2)):
        raise ValueError("invalid template layout")
    raw_groups, raw_regions = layout.get("groups", []), layout.get("regions", [])
    if (not isinstance(raw_groups, list) or not isinstance(raw_regions, list)
            or len(raw_groups) > 40 or len(raw_regions) > 24
            or (layout["version"] == 1 and not (raw_groups or raw_regions))):
        raise ValueError("invalid template count")
    groups, regions = [], []
    assigned = set()
    for data in raw_groups:
        if (not isinstance(data, dict) or set(data) != {"kind", "bounds", "lines"}
                or data["kind"] != "booking_group" or not isinstance(data["lines"], list)
                or not 2 <= len(data["lines"]) <= 20):
            raise ValueError("invalid template group")
        lines = sorted((_bounds(coords) for coords in data["lines"]), key=lambda line: (line[1], line[0]))
        keys = {tuple(line) for line in lines}
        if len(keys) != len(lines) or keys & assigned:
            raise ValueError("the same line was assigned more than once")
        assigned |= keys
        frame = [min(row[0] for row in lines), min(row[1] for row in lines),
                 max(row[2] for row in lines), max(row[3] for row in lines)]
        if _bounds(data["bounds"]) != frame:
            raise ValueError("template group envelope differs from its member lines")
        groups.append({"kind": "booking_group", "bounds": frame, "lines": lines})
    for data in raw_regions:
        if (not isinstance(data, dict) or set(data) != {"kind", "bounds"}
                or not isinstance(data["kind"], str) or data["kind"] not in _REGION_TYPES):
            raise ValueError("invalid template region kind")
        regions.append({"kind": data["kind"], "bounds": _bounds(data["bounds"])})
    canonical = {"version": layout["version"], "groups": groups, "regions": regions}
    if layout["version"] == 2:
        canonical["statement"] = _statement_geometry(layout["statement"])
    return canonical


def _unique_pairs(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate template field")
        values[key] = value
    return values


def parse_scan_profile_json(raw: str) -> dict:
    if len(raw.encode("utf-8")) > 64 * 1024:
        raise ValueError("template payload is too large")
    return clean_scan_layout(json.loads(raw, object_pairs_hook=_unique_pairs))


def _encode(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")


class FolderScanProfiles:
    """Callers must first resolve and authorize the folder and derive its opaque ID."""

    def __init__(self, root: Path):
        self.directory = Path(root) / CONTROL_DIR / "finance-scan-profiles"

    def _targets_path(self, owner: str) -> Path:
        if not isinstance(owner, str) or not re.fullmatch(r"user:[1-9][0-9]{0,18}", owner):
            raise ValueError("invalid authorized folder owner")
        key = hashlib.sha256(_encode(owner)).hexdigest()
        return self.directory / f"targets-{key}.json"

    def targets(self, owner: str) -> tuple[FolderScanTarget, ...]:
        """Named internal intake slots, never paths or filesystem bindings."""
        records = self._load(self._targets_path(owner))
        if len(records) > _MAX_TARGETS:
            raise ValueError("too many scan intake folders")
        result = []
        for record in records:
            if (not isinstance(record, dict) or set(record) != {"folder_id", "label"}
                    or not isinstance(record["folder_id"], str)
                    or not re.fullmatch(r"[a-f0-9]{32}", record["folder_id"])
                    or not isinstance(record["label"], str) or not 1 <= len(record["label"]) <= 80):
                raise ValueError("invalid scan intake folder")
            result.append(FolderScanTarget(**record))
        return tuple(result)

    def create_target(self, owner: str, label: str) -> FolderScanTarget:
        label = " ".join(label.split()) if isinstance(label, str) else ""
        if (not 1 <= len(label) <= 80 or not all(c.isprintable() for c in label)
                or "/" in label or "\\" in label):
            raise ValueError("invalid scan intake folder name")
        path = self._targets_path(owner)
        with exclusive_file_lock(self.directory / ".lock"):
            existing = self.targets(owner)
            if len(existing) >= _MAX_TARGETS:
                raise ValueError("too many scan intake folders")
            if any(row.label.casefold() == label.casefold() for row in existing):
                raise ValueError("a scan intake folder with that name exists")
            created = FolderScanTarget(uuid.uuid4().hex, label)
            atomic_json_write(path, [vars(row) for row in (*existing, created)])
        return created

    def _path(self, owner: str, folder_id: str, profile_id: str) -> Path:
        if (not isinstance(owner, str) or not owner.strip() or len(owner) > 120
                or not isinstance(folder_id, str) or not isinstance(profile_id, str)
                or not _ID.fullmatch(folder_id) or not _ID.fullmatch(profile_id)):
            raise ValueError("invalid scan profile identity")
        key = hashlib.sha256(_encode([owner, folder_id, profile_id])).hexdigest()
        return self.directory / f"{key}.json"

    @staticmethod
    def _load(path: Path) -> list[dict]:
        try:
            with path.open("rb") as stream:
                raw = stream.read(_MAX_LEDGER_BYTES + 1)
        except FileNotFoundError:
            return []
        if len(raw) > _MAX_LEDGER_BYTES:
            raise ValueError("template history exceeds size limit")
        try:
            result = json.loads(raw, object_pairs_hook=_unique_pairs)
        except (UnicodeError, RecursionError, ValueError):
            raise ValueError("invalid template history") from None
        if not isinstance(result, list) or len(result) > _MAX_VERSIONS:
            raise ValueError("invalid template history")
        return result

    @staticmethod
    def _decode(entry: dict, version: int) -> FolderScanRevision:
        if not isinstance(entry, dict) or set(entry) != {"digest", "layout"}:
            raise ValueError("invalid template history entry")
        layout = clean_scan_layout(entry["layout"])
        digest = hashlib.sha256(_encode(layout)).hexdigest()
        if entry["digest"] != digest:
            raise ValueError("template snapshot checksum mismatch")
        return FolderScanRevision(version, digest, layout)

    def read(self, owner: str, folder_id: str, profile_id: str, *, version: int | None = None) -> FolderScanRevision | None:
        entries = self._load(self._path(owner, folder_id, profile_id))
        index = len(entries) if version is None else version
        if type(index) is not int or not 1 <= index <= len(entries):
            return None
        return self._decode(entries[index - 1], index)

    def save(
        self, owner: str, folder_id: str, profile_id: str, layout, *, expected_version: int,
    ) -> FolderScanRevision:
        cleaned = clean_scan_layout(layout)
        digest = hashlib.sha256(_encode(cleaned)).hexdigest()
        path = self._path(owner, folder_id, profile_id)
        with exclusive_file_lock(self.directory / ".lock"):
            entries = self._load(path)
            if type(expected_version) is not int or expected_version != len(entries):
                raise FolderScanProfileConflict("the folder scan template changed")
            if entries:
                previous = self._decode(entries[-1], len(entries))
                if previous.layout["version"] == 2 and cleaned["version"] == 1:
                    raise FolderScanGeometryRequired("structured statement geometry cannot be dropped")
                if previous.digest == digest:
                    return previous
            if len(entries) >= _MAX_VERSIONS:
                raise ValueError("template version limit reached")
            entries.append({"digest": digest, "layout": cleaned})
            # atomic_json_write serializes with indentation; bound its output, not just
            # the shorter canonical bytes used for each revision's checksum.
            payload = (json.dumps(entries, ensure_ascii=False, indent=2) + "\n")
            if len(payload.replace("\n", "\r\n").encode("utf-8")) > _MAX_LEDGER_BYTES:
                raise ValueError("template history exceeds size limit")
            atomic_json_write(path, entries)
        return FolderScanRevision(len(entries), digest, cleaned)
