"""Convert address-book LDIF exports into the existing vCard import pipeline."""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from collections import defaultdict

from .vcard_utils import MAX_CONTACT_PHOTO_BYTES, serialize_folded

MAX_LDIF_BYTES = 16 * 1024 * 1024
MAX_LDIF_RECORDS = 1000
MAX_CONVERTED_BYTES = 32 * 1024 * 1024
_ATTRIBUTE = re.compile(r"[a-zA-Z][a-zA-Z0-9-]{0,59}(?:;binary)?")
_BINARY_PHOTO = {"jpegphoto", "photo"}
_SECRET_ATTRIBUTES = {"userpassword", "authpassword", "unicodepwd", "sambantpassword", "sambalmpassword"}


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,")


def _records(payload: bytes) -> list[dict[str, list[bytes]]]:
    if len(payload) > MAX_LDIF_BYTES:
        raise ValueError("LDIF exceeds 16 MiB")
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("LDIF must use UTF-8 or base64-encoded attributes") from exc
    lines: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.startswith(" "):
            if not lines or not lines[-1]:
                raise ValueError("LDIF continuation without a preceding line")
            lines[-1] += line[1:]
        else:
            lines.append(line)
    result: list[dict[str, list[bytes]]] = []
    current: dict[str, list[bytes]] = defaultdict(list)
    for line in [*lines, ""]:
        if not line:
            if current:
                if "dn" not in current or len(current["dn"]) != 1:
                    raise ValueError("each LDIF record must have exactly one DN")
                result.append(dict(current))
                if len(result) > MAX_LDIF_RECORDS:
                    raise ValueError("LDIF exceeds 1000 records")
                current = defaultdict(list)
            continue
        if line.startswith("#"):
            continue
        if not current and not result and line.casefold() == "version: 1":
            continue
        attr, sep, rest = line.partition(":")
        if not sep or not _ATTRIBUTE.fullmatch(attr):
            raise ValueError("invalid LDIF attribute")
        key = attr.lower().removesuffix(";binary")
        if key in _SECRET_ATTRIBUTES or key in {"changetype", "control"}:
            raise ValueError("LDIF change records and credentials are not supported")
        if rest.startswith("<"):
            raise ValueError("external LDIF value URLs are not supported")
        if rest.startswith(":"):
            try:
                value = base64.b64decode(rest[1:].strip(), validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ValueError("invalid LDIF base64 value") from exc
        else:
            value = rest.lstrip(" ").encode("utf-8")
        current[key].append(value)
    if not result:
        raise ValueError("no LDIF contact records found")
    return result


def _text(raw: bytes) -> str:
    try:
        value = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("non-text LDIF attribute cannot be converted") from exc
    if "\x00" in value or any(ord(char) < 32 and char not in "\r\n\t" for char in value):
        raise ValueError("LDIF attribute contains unsupported control characters")
    return value


def convert_ldif(payload: bytes, actor: str, source_book: str) -> tuple[str, dict]:
    """Return vCard text and a bounded preview; perform no I/O."""
    book = " ".join(source_book.split())
    if not actor.strip() or not book or len(book) > 100 or any(ord(char) < 32 for char in book):
        raise ValueError("a stable source address-book name (1-100 characters) is required")
    records = _records(payload)
    cards: list[str] = []
    rows: list[dict] = []
    seen: set[str] = set()
    retained: set[str] = set()
    size = 0
    for record in records:
        def values(*keys: str) -> list[str]:
            return [_text(raw) for key in keys for raw in record.get(key, []) if raw]

        def first(*keys: str) -> str:
            return next(iter(values(*keys)), "")

        dn = first("dn").strip()
        if not dn or dn in seen:
            raise ValueError("empty or duplicate LDIF distinguished name")
        seen.add(dn)
        classes = {value.casefold() for value in values("objectclass")}
        if classes & {"groupofnames", "groupofuniquenames", "groupofurls", "posixgroup"} or any(key in record for key in ("member", "uniquemember", "memberurl")):
            raise ValueError("LDIF contains a distribution list; preserve it separately before importing contacts")
        name = first("displayname", "cn") or " ".join(filter(None, (first("givenname"), first("sn")))) or first("mail")
        if not name.strip():
            raise ValueError("LDIF contact has no display name, personal name or email")
        uid = "ldif-" + hashlib.sha256(("\x00".join((actor, book, dn))).encode("utf-8")).hexdigest()
        lines = ["BEGIN:VCARD", "VERSION:3.0", "UID:" + uid, "FN:" + _escape(name),
                 "N:" + ";".join(_escape(item) for item in (first("sn"), first("givenname"), "", "", "")),
                 "X-SIMPLEOFFICE-GROUP:" + _escape(book)]
        # Keep the original attributes, including LDAP identity and vendor extensions,
        # in bounded vCard extension fields. No silent truncation.
        for key, raw_values in sorted(record.items()):
            if key in _BINARY_PHOTO:
                continue
            for raw in raw_values:
                value = _text(raw)
                line = "X-LDIF-" + key.upper() + ":" + _escape(value)
                if len(line) > 4000 or "BEGIN:VCARD" in line.upper() or "END:VCARD" in line.upper():
                    raise ValueError("LDIF attribute cannot be retained safely in the contact store")
                lines.append(line)
                retained.add(key)
        for key, attr in (("NICKNAME", ("mozillanickname", "nickname")),
                          ("TITLE", ("title",)), ("NOTE", ("description", "notes")),
                          ("URL", ("mozillaworkurl", "labeleduri", "url"))):
            value = first(*attr)
            if value:
                lines.append(key + ":" + _escape(value))
        org = (first("o", "organizationname"), first("ou", "departmentnumber", "department"))
        if any(org):
            lines.append("ORG:" + ";".join(_escape(value) for value in org))
        birthday = first("birthdate")
        if not birthday and re.fullmatch(r"(?:\d{4}-|--)\d{2}-\d{2}|\d{8}", first("birthday")):
            birthday = first("birthday")
        if not birthday:
            year, month, day = first("birthyear"), first("birthmonth"), first("birthday")
            if month.isdigit() and day.isdigit() and (not year or year.isdigit()):
                birthday = (year.zfill(4) + "-" if year else "--") + month.zfill(2) + "-" + day.zfill(2)
        if birthday and re.fullmatch(r"(?:\d{4}-|--)\d{2}-\d{2}|\d{8}", birthday):
            lines.append("BDAY:" + birthday)
        emails = list(dict.fromkeys(values("mail", "mozillasecondemail", "xmozillasecondemail")))
        lines.extend("EMAIL:" + _escape(value) for value in emails)
        for kind, attrs in (("WORK", ("telephonenumber",)), ("HOME", ("homephone",)),
                            ("CELL", ("mobile", "cellphone")), ("FAX", ("facsimiletelephonenumber",)),
                            ("PAGER", ("pager",))):
            lines.extend("TEL;TYPE=" + kind + ":" + _escape(value) for value in values(*attrs))
        for kind, attrs in (
            ("WORK", ("postofficebox", "mozillaworkstreet2", "street", "l", "st", "postalcode", "c")),
            ("HOME", ("", "mozillahomestreet2", "mozillahomestreet", "mozillahomelocalityname", "mozillahomestate", "mozillahomepostalcode", "mozillahomecountryname")),
        ):
            parts = [first(attr) if attr else "" for attr in attrs]
            if any(parts):
                lines.append("ADR;TYPE=" + kind + ":" + ";".join(_escape(part) for part in parts))
        photos = [photo for key in _BINARY_PHOTO for photo in record.get(key, [])]
        if len(photos) > 1:
            raise ValueError("multiple LDIF contact photos require separate review")
        if photos:
            photo = photos[0]
            if not photo or len(photo) > MAX_CONTACT_PHOTO_BYTES:
                raise ValueError("LDIF contact photo exceeds supported size")
            if photo.startswith(b"\xff\xd8\xff"):
                kind = "JPEG"
            elif photo.startswith(b"\x89PNG\r\n\x1a\n"):
                kind = "PNG"
            elif photo.startswith((b"GIF87a", b"GIF89a")):
                kind = "GIF"
            elif photo.startswith(b"RIFF") and photo[8:12] == b"WEBP":
                kind = "WEBP"
            else:
                raise ValueError("unsupported LDIF contact photo")
            lines.append("PHOTO;ENCODING=b;TYPE=" + kind + ":" + base64.b64encode(photo).decode("ascii"))
        lines.append("END:VCARD")
        card = serialize_folded(lines)
        size += len(card.encode("utf-8"))
        if size > MAX_CONVERTED_BYTES:
            raise ValueError("converted vCards exceed 32 MiB")
        cards.append(card)
        if len(rows) < 100:
            rows.append({"name": name, "email": ", ".join(emails), "phone": first("telephonenumber", "mobile", "homephone"), "uid": uid})
    return "".join(cards), {"total": len(cards), "rows": rows, "book": book, "retained_attributes": sorted(retained)}
