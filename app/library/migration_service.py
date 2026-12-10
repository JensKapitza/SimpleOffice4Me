"""Preview and idempotently add mapped books to the existing object catalog."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from uuid import UUID

from ..file_lock import exclusive_file_lock
from ..object_store import ObjectStore
from .migration_csv import CSV_KEYSPACE, CsvMigrationError, PlannedBook, edition_identity, import_plan

SAMPLE_ROWS = 30
BLOCKED_STATES = {"invalid", "conflicting_source_key", "changed_source_record"}


def _entries(store: ObjectStore, content: bytes, mapping: Mapping[str, str], actor: str, principal: str,
             source: str, delimiter: str, keyspace: UUID):
    return import_plan(content, mapping, principal, source,
                       lambda copy_id: store.library_import_fingerprint(copy_id, actor), delimiter=delimiter,
                       keyspace=keyspace)


def preview_import(root: Path, content: bytes, mapping: Mapping[str, str], actor: str, principal: str,
                   source: str, *, delimiter: str = ",", keyspace: UUID = CSV_KEYSPACE,
                   classify: Callable[[PlannedBook], PlannedBook] | None = None
                   ) -> tuple[Counter[str], list[PlannedBook]]:
    """Only inspect; never initialize storage or keep a copy of the upload."""
    summary: Counter[str] = Counter()
    example = []
    additional_problems = []
    for entry in _entries(ObjectStore(root), content, mapping, actor, principal, source, delimiter, keyspace):
        if classify is not None:
            entry = classify(entry)
        summary[entry.state] += 1
        if len(example) < SAMPLE_ROWS:
            example.append(entry)
        elif entry.state in BLOCKED_STATES and len(additional_problems) < SAMPLE_ROWS:
            additional_problems.append(entry)
    return summary, example + additional_problems


def _candidate(entry: PlannedBook, principal: str, source: str, keyspace: UUID) -> tuple[str, str, dict]:
    row = entry.row.fields
    work, edition = edition_identity(principal, source, entry, keyspace=keyspace)
    fields = {key: value for key, value in row.items() if key not in {"copy_key", "title", "location", "shelf_code"}}
    fields.update(library_work_id=work, library_edition_id=edition, library_copy_id=entry.identity)
    # Keep old shelf codes as labels. Never attach an item to an unrelated
    # structured shelf merely because the external code happens to match.
    if row.get("shelf_code"):
        fields["library_location_code"] = row["shelf_code"]
    values = {"name": row["title"], "identifier": row.get("isbn", ""), "description": row.get("description", ""),
              "location": row.get("location", ""), "tags": ["buch", "isbn"] if "isbn" in row else ["buch"],
              "fields": fields}
    return entry.identity, entry.row.fingerprint(), values


def commit_import(root: Path, content: bytes, mapping: Mapping[str, str], actor: str, principal: str,
                  source: str, *, delimiter: str = ",", valid_only: bool = False,
                  keyspace: UUID = CSV_KEYSPACE,
                  classify: Callable[[PlannedBook], PlannedBook] | None = None,
                  approve_plan: Callable[[list[PlannedBook]], bool] | None = None) -> Counter[str]:
    """Recompute on confirmation. Never change, move or share an existing book."""
    store = ObjectStore(root)
    with exclusive_file_lock(store.directory / ".library-csv-write.lock"):
        if classify is not None:
            # One classified snapshot keeps the preflight counts and actual
            # candidates identical; rechecks during creation still guard IDs.
            planned = [classify(entry) for entry in _entries(store, content, mapping, actor, principal,
                                                             source, delimiter, keyspace)]
            summary = Counter(entry.state for entry in planned)
        else:
            planned = None
            summary, _ = preview_import(root, content, mapping, actor, principal, source,
                                        delimiter=delimiter, keyspace=keyspace)
        if not valid_only and any(summary[state] for state in BLOCKED_STATES):
            raise CsvMigrationError("confirm_valid_only")
        if approve_plan is not None and planned is not None and not approve_plan(planned):
            raise CsvMigrationError("preview_changed")
        if count := summary.pop("new", 0):
            entries = planned if planned is not None else _entries(store, content, mapping, actor, principal, source,
                                                                    delimiter, keyspace)
            candidates = (_candidate(entry, principal, source, keyspace) for entry in entries if entry.state == "new")
            summary.update(store.create_library_imports(candidates, actor, count=count))
    return summary
