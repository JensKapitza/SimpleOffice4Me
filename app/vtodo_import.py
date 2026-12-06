"""Read bounded iCalendar task exports without writing or sending invitations."""

from __future__ import annotations

import hashlib
import re

MAX_TASK_IMPORT_BYTES = 1024 * 1024
MAX_TASK_IMPORT_RECORDS = 200
_COMPONENT = re.compile(r"(?:BEGIN|END):([A-Z0-9-]+)", re.IGNORECASE)


def parse_task_export(content: str) -> tuple[list[dict], int]:
    from .caldav import _parse_vtodo

    if len(content.encode("utf-8")) > MAX_TASK_IMPORT_BYTES:
        raise ValueError("task export exceeds 1 MiB")
    physical = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines: list[str] = []
    for line in physical:
        if line.startswith((" ", "\t")):
            if not lines or not lines[-1]:
                raise ValueError("invalid iCalendar continuation")
            lines[-1] += line[1:]
        else:
            lines.append(line)
    while lines and not lines[-1]:
        lines.pop()
    if not lines or lines[0].upper() != "BEGIN:VCALENDAR" or lines[-1].upper() != "END:VCALENDAR":
        raise ValueError("expected one complete VCALENDAR")
    header: list[str] = []
    components: list[tuple[str, list[str]]] = []
    stack: list[str] = []
    current: list[str] = []
    for line in lines[1:-1]:
        match = _COMPONENT.fullmatch(line)
        if match and line.upper().startswith("BEGIN:"):
            kind = match.group(1).upper()
            if kind == "VCALENDAR":
                raise ValueError("nested VCALENDAR is not supported")
            if not stack:
                current = []
            stack.append(kind)
            current.append(line)
        elif match:
            kind = match.group(1).upper()
            if not stack or stack[-1] != kind:
                raise ValueError("unbalanced iCalendar component")
            current.append(line)
            stack.pop()
            if not stack:
                components.append((kind, current))
        elif stack:
            current.append(line)
        elif line:
            header.append(line)
    if stack:
        raise ValueError("unterminated iCalendar component")
    if sum(line.upper() == "VERSION:2.0" for line in header) != 1:
        raise ValueError("iCalendar VERSION:2.0 is required")
    unsupported = {kind for kind, _ in components} - {"VEVENT", "VTODO", "VTIMEZONE"}
    if unsupported:
        raise ValueError("unsupported top-level iCalendar component")
    tasks = [body for kind, body in components if kind == "VTODO"]
    if not tasks or len(tasks) > MAX_TASK_IMPORT_RECORDS:
        raise ValueError("task export must contain 1-200 VTODO records")
    zones = [line for kind, body in components if kind == "VTIMEZONE" for line in body]
    parsed: list[dict] = []
    seen: set[str] = set()
    for body in tasks:
        if any(line.partition(":")[0].split(";", 1)[0].upper() == "RECURRENCE-ID" for line in body):
            raise ValueError("standalone VTODO recurrence exceptions require manual migration")
        # No scheduling method, foreign event, or local application resource link
        # is copied into the new task resource.
        resource = "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0",
                                  "PRODID:-//SimpleOffice4Me//Task import//EN",
                                  *zones, *body, "END:VCALENDAR", ""])
        values = _parse_vtodo(resource)
        uid = values["uid"]
        if len(uid.encode("utf-8")) > 2048 or any(ord(char) < 32 for char in uid) or uid in seen:
            raise ValueError("invalid or duplicate VTODO UID")
        if any(values.get(key) for key in ("project_id", "contact_id", "document_ids")):
            raise ValueError("foreign SimpleOffice document, project or contact links require manual mapping")
        seen.add(uid)
        values["migration_source_sha256"] = hashlib.sha256(resource.encode("utf-8")).hexdigest()
        parsed.append(values)
    return parsed, sum(kind == "VEVENT" for kind, _ in components)
