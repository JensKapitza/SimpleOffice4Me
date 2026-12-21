"""Small RFC-oriented helpers shared by vCard import/export code."""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from typing import Iterable


MAX_VCARD_BYTES = 16 * 1024 * 1024
MAX_CONTACT_PHOTO_BYTES = 8 * 1024 * 1024
# 8 MiB binary payloads expand to roughly 10.67 MiB in base64. Keep enough
# headroom for the property header/data-URI without silently truncating data.
MAX_RAW_PHOTO_LINE_CHARS = 4 * ((MAX_CONTACT_PHOTO_BYTES + 2) // 3) + 4096
MAX_VCARD_UID_BYTES = 2048
VCARD_VERSIONS = {"3.0", "4.0"}
# RFC 2426 section 4 allows an optional group on each outer marker.
_BEGIN_VCARD = re.compile(r"(?:[A-Za-z0-9-]+\.)?BEGIN:VCARD", re.ASCII | re.IGNORECASE)
_END_VCARD = re.compile(r"(?:[A-Za-z0-9-]+\.)?END:VCARD", re.ASCII | re.IGNORECASE)
_PROPERTY_IDENTIFIER = re.compile(r"(?:[A-Za-z0-9-]+\.)?([A-Za-z0-9-]+)")
_SAFE_RESOURCE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._~-]{0,127}$")


def has_disallowed_control(line: str) -> bool:
    """Reject ASCII controls other than HTAB in a logical content line."""
    return re.search(r"[\x00-\x08\x0a-\x1f\x7f]", line) is not None


def structured_tail_for_export(stored: str, name: str) -> str | None:
    """Return the encoded suffix only for the corresponding safe storage value."""
    prefix = name + ":;;"
    if not isinstance(stored, str) or not stored.startswith(prefix) or len(stored) > 4000:
        return None
    if has_disallowed_control(stored):
        return None
    return stored[len(prefix):]


def retain_structured_tail(raw_value: str, name: str) -> str:
    """Keep components after the first two, including escaped separators."""
    escaped = False
    separators = 0
    for index, character in enumerate(raw_value):
        if escaped:
            escaped = False
        elif character == "\\":
            escaped = True
        elif character == ";":
            separators += 1
            if separators == 2:
                tail = raw_value[index + 1:]
                if name == "N" and tail in {"", ";;"}:
                    return ""
                stored = name + ":;;" + tail
                if structured_tail_for_export(stored, name) is None:
                    raise ValueError("vCard structured components cannot be preserved without loss")
                return stored
    return ""


def name_tail_for_export(stored: str) -> str | None:
    return structured_tail_for_export(stored, "N")


def retain_name_tail(raw_value: str) -> str:
    return retain_structured_tail(raw_value, "N")


def split_content_line(line: str) -> tuple[str, str, str]:
    """Partition a content line at the first colon outside quoted parameters."""
    head, sep, value = line.partition(":")
    if '"' not in head:
        return head, sep, value
    quoted = False
    for index, character in enumerate(line):
        if character == '"':
            quoted = not quoted
        elif character == ":" and not quoted:
            return line[:index], ":", line[index + 1:]
    return line, "", ""


def split_property_header(header: str) -> list[str]:
    """Split a property header at semicolons outside quoted parameters."""
    parts = []
    start = 0
    quoted = False
    for index, character in enumerate(header):
        if character == '"':
            quoted = not quoted
        elif character == ";" and not quoted:
            parts.append(header[start:index])
            start = index + 1
    parts.append(header[start:])
    return parts


def address_type_tokens(header: str) -> list[str]:
    """Extract address types without treating quoted extension text as parameters."""
    types = []
    for parameter in split_property_header(header)[1:]:
        name, equals, value = parameter.partition("=")
        if equals and name.strip().upper() == "TYPE":
            types.extend(token for item in value.split(",") if (token := item.strip().strip('"').strip().casefold()))
        elif not equals and parameter.strip():
            types.append(parameter.strip().casefold())
    return types


def property_signature(line: str) -> str:
    """Normalize a property header without splitting quoted parameter values."""
    header, separator, _ = split_content_line(line)
    if not separator:
        return line
    property_part, *parameters = split_property_header(header)
    normalized_parameters = []
    for parameter in parameters:
        if not parameter.strip():
            continue
        name, equals, value = parameter.partition("=")
        name = name.strip().upper()
        # Only normalize known case-insensitive tokens. Extension parameters,
        # text and URIs may carry case-sensitive data (RFC 6350 sections 3.3, 5).
        if name in {"TYPE", "VALUE", "LANGUAGE", "CALSCALE", "ENCODING", "CHARSET"}:
            value = value.upper()
        normalized_parameters.append(name + equals + value)
    normalized_parameters.sort()
    return ";".join((property_part.strip().upper(), *normalized_parameters))


def matched_raw_property_keys(existing: dict[str, str], incoming: Iterable[str]) -> set[str]:
    """Reserve exact matches, then pair only unambiguous remaining occurrences."""
    remaining = Counter(incoming)
    matched = set()
    for key, line in existing.items():
        if remaining[line] > 0:
            remaining[line] -= 1
            matched.add(key)
    signatures: Counter[str] = Counter()
    for line, count in remaining.items():
        if count:
            signatures[property_signature(line)] += count
    unmatched = [(key, property_signature(line)) for key, line in existing.items() if key not in matched]
    existing_signatures = Counter(signature for _, signature in unmatched)
    for key, signature in unmatched:
        if signatures[signature] == 1 and existing_signatures[signature] == 1:
            matched.add(key)
    return matched


def property_name(line: str) -> str:
    header = str(line).partition(":")[0]
    # RFC 2426 section 4 and RFC 6350 section 3.3 allow one ASCII group.
    match = _PROPERTY_IDENTIFIER.fullmatch(header.split(";", 1)[0])
    return match.group(1).upper() if match else ""


def unfold_vcard_lines(card: str) -> list[str]:
    if not isinstance(card, str):
        raise ValueError("vCard must be text")
    if len(card.encode("utf-8")) > MAX_VCARD_BYTES:
        raise ValueError("vCard is too large")
    physical = card.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines: list[str] = []
    parts: list[str] = []
    for physical_line in physical:
        if physical_line.startswith((" ", "\t")):
            if not parts or not parts[0]:
                raise ValueError("vCard continuation has no previous line")
            if len(physical_line) == 1:
                raise ValueError("vCard continuation is empty")
            parts.append(physical_line[1:])
        else:
            if parts:
                lines.append("".join(parts))
            parts = [physical_line]
    if parts:
        lines.append("".join(parts))
    while lines and not lines[-1]:
        lines.pop()
    if lines and lines[0].startswith("\ufeff"):
        lines[0] = lines[0].lstrip("\ufeff")
    return lines


def _physical_line_groups(content: str) -> Iterable[list[str]]:
    """Keep physical lines together until their logical content is complete."""
    parts: list[str] = []
    for line in content.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if parts and line.startswith((" ", "\t")):
            parts.append(line)
        else:
            if parts:
                yield parts
            parts = [line]
    if parts:
        yield parts


def split_vcard_file(content: str) -> list[str]:
    """Split a file into complete cards without accepting stray data."""
    # A UTF-8 signature is file metadata, not part of the first vCard.
    content = content.removeprefix("\ufeff")
    cards: list[str] = []
    current: list[str] | None = None
    for physical in _physical_line_groups(content):
        line = physical[0] + "".join(fragment[1:] for fragment in physical[1:])
        if _BEGIN_VCARD.fullmatch(line):
            if current is not None:
                raise ValueError("nested BEGIN:VCARD is not allowed")
            current = physical
        elif current is not None:
            current.extend(physical)
            if _END_VCARD.fullmatch(line):
                cards.append("\r\n".join(current) + "\r\n")
                current = None
        elif line.strip():
            raise ValueError("unexpected data outside vCard records")
    if current is not None:
        raise ValueError("unterminated vCard record")
    if not cards:
        raise ValueError("no vCard records found")
    return cards


def validate_single_vcard(card: str) -> tuple[list[str], str]:
    """Validate one complete vCard 3.0/4.0 envelope before parsing fields."""
    lines = unfold_vcard_lines(card)
    if not lines:
        raise ValueError("empty vCard")
    begins = [index for index, line in enumerate(lines) if _BEGIN_VCARD.fullmatch(line)]
    ends = [index for index, line in enumerate(lines) if _END_VCARD.fullmatch(line)]
    if begins != [0] or ends != [len(lines) - 1]:
        raise ValueError("vCard must contain exactly one complete BEGIN:VCARD/END:VCARD record")

    # Interior structural properties must never reach consumers that skip
    # BEGIN/END. This includes malformed, grouped and parameterized markers.
    if any(property_name(line) in {"BEGIN", "END"} for line in lines[1:-1]):
        raise ValueError("unexpected vCard envelope property inside record")
    if any(has_disallowed_control(line) for line in lines[1:-1]):
        raise ValueError("vCard property contains a disallowed control character")
    if any(not property_name(line) or not split_content_line(line)[1] for line in lines[1:-1]):
        raise ValueError("vCard property is malformed")

    if sum(property_name(line) == "BDAY" for line in lines[1:-1]) > 1:
        raise ValueError("vCard contains more than one BDAY property")

    versions = [
        (index, line.partition(":")[2].strip())
        for index, line in enumerate(lines)
        if property_name(line) == "VERSION"
    ]
    if len(versions) != 1:
        raise ValueError("vCard must contain exactly one VERSION property")
    version_index, version = versions[0]
    if version not in VCARD_VERSIONS:
        raise ValueError("only vCard 3.0 and 4.0 are supported")
    if version == "4.0" and (lines[0].upper() != "BEGIN:VCARD" or lines[-1].upper() != "END:VCARD"):
        raise ValueError("vCard 4.0 requires ungrouped BEGIN:VCARD and END:VCARD")
    if version == "4.0" and lines[version_index].upper() != "VERSION:4.0":
        raise ValueError("vCard 4.0 requires an unadorned VERSION:4.0 property")
    if version_index != 1:
        if version == "4.0":
            raise ValueError("VERSION must immediately follow BEGIN:VCARD")
        # RFC 2426 permits VERSION anywhere inside a vCard 3.0. Normalize
        # its position for consumers that parse the properties from index 2.
        lines.insert(1, lines.pop(version_index))
    if not any(property_name(line) == "FN" for line in lines[2:-1]):
        raise ValueError("vCard requires an FN property")
    return lines, version


def safe_resource_id(uid: str) -> str:
    """Map arbitrary RFC UID text to a URL-safe stable local resource id."""
    value = str(uid or "").strip()
    if not value:
        return ""
    if len(value.encode("utf-8")) > MAX_VCARD_UID_BYTES:
        raise ValueError("vCard UID is too long")
    if _SAFE_RESOURCE_ID.fullmatch(value) and value not in {".", ".."}:
        return value
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]
    return f"vcard-{digest}"


def fold_content_line(line: str, limit: int = 75) -> list[str]:
    """Fold one UTF-8 content line without splitting a code point."""
    text = str(line)
    if not text:
        return [""]
    chunks: list[str] = []
    current = ""
    current_bytes = 0
    capacity = limit
    for char in text:
        size = len(char.encode("utf-8"))
        if size > capacity and current:
            chunks.append(current)
            current = ""
            current_bytes = 0
            capacity = limit - 1
        if size > capacity:
            # A Unicode scalar is at most four UTF-8 bytes, so this can only
            # happen with an invalid tiny custom limit.
            raise ValueError("vCard fold limit is too small")
        if current_bytes + size > capacity:
            chunks.append(current)
            current = char
            current_bytes = size
            capacity = limit - 1
        else:
            current += char
            current_bytes += size
    if current or not chunks:
        chunks.append(current)
    return [chunks[0], *[" " + chunk for chunk in chunks[1:]]]


def serialize_folded(lines: Iterable[str]) -> str:
    physical: list[str] = []
    for line in lines:
        physical.extend(fold_content_line(str(line)))
    return "\r\n".join([*physical, ""])
