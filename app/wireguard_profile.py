"""Conservative parsing and short-lived storage for WireGuard profile editing."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
import time
import base64
from typing import Iterable


MAX_PROFILE_BYTES = 64 * 1024
MAX_DRAFT_RECORD_BYTES = MAX_PROFILE_BYTES * 6 + 4096
MAX_PROFILE_LINES = 512
MAX_LINE_LENGTH = 4096
DRAFT_TTL_SECONDS = 15 * 60
MAX_DRAFTS = 64

EDITABLE_INTERFACE = ("Address", "DNS", "MTU", "Table")
EDITABLE_PEER = ("PublicKey", "AllowedIPs", "Endpoint", "PersistentKeepalive")
SECRET_KEYS = {"privatekey", "presharedkey"}
HOOK_KEYS = {"preup", "postup", "predown", "postdown"}
SUPPORTED_KEYS = {
    "interface": {key.casefold() for key in (*EDITABLE_INTERFACE, "PrivateKey")},
    "peer": {key.casefold() for key in (*EDITABLE_PEER, "PresharedKey")},
}
CANONICAL_EDITABLE = {
    "interface": {key.casefold(): key for key in EDITABLE_INTERFACE},
    "peer": {key.casefold(): key for key in EDITABLE_PEER},
}
_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_DRAFT_ID = re.compile(r"^[0-9a-f]{32}$")


class ProfileError(ValueError):
    """Invalid or unsafe WireGuard profile input."""


@dataclass(frozen=True)
class ParsedProfile:
    lines: tuple[str, ...] = field(repr=False)
    interface: dict[str, str]
    peers: tuple[dict[str, str], ...]
    hidden_secrets: tuple[str, ...]
    unsupported: tuple[str, ...]
    hooks: tuple[str, ...]


def parse_profile(payload: bytes) -> ParsedProfile:
    if not isinstance(payload, bytes) or len(payload) > MAX_PROFILE_BYTES:
        raise ProfileError("Profile is too large")
    if b"\x00" in payload:
        raise ProfileError("Profile contains binary data")
    try:
        text = payload.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise ProfileError("Profile must be UTF-8 text") from exc
    if any((ord(char) < 32 and char not in "\r\n\t") or ord(char) == 127
           or char in "\x85\u2028\u2029" for char in text):
        raise ProfileError("Profile contains invalid control characters")
    lines = text.splitlines()
    if len(lines) > MAX_PROFILE_LINES or any(len(line) > MAX_LINE_LENGTH for line in lines):
        raise ProfileError("Profile has too many or too long lines")

    interface: dict[str, str] = {}
    peers: list[dict[str, str]] = []
    unsupported: list[str] = []
    hidden: list[str] = []
    hooks: list[str] = []
    section = ""
    has_interface = False
    seen: set[tuple[int, str]] = set()
    for number, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            name = stripped[1:-1].strip().casefold()
            if name == "interface":
                if section or has_interface or peers:
                    raise ProfileError("Profile must have one Interface section before Peer sections")
                has_interface = True
                interface = {}
                section = "interface"
            elif name == "peer":
                if not has_interface:
                    raise ProfileError("Peer section must follow Interface")
                peers.append({})
                section = "peer"
            else:
                raise ProfileError(f"Unsupported section on line {number}")
            continue
        if not section or "=" not in line:
            raise ProfileError(f"Invalid setting on line {number}")
        key, value = (part.strip() for part in line.split("=", 1))
        if not _KEY.fullmatch(key) or not value or any(ord(char) < 32 for char in value):
            raise ProfileError(f"Invalid setting on line {number}")
        normalized = key.casefold()
        section_id = 0 if section == "interface" else len(peers)
        marker = (section_id, normalized)
        if marker in seen:
            raise ProfileError(f"Duplicate setting on line {number}")
        seen.add(marker)
        if normalized in SECRET_KEYS:
            if normalized not in SUPPORTED_KEYS[section]:
                raise ProfileError(f"Invalid secret setting on line {number}")
            _validate_wireguard_key(value, key)
            hidden.append(f"{section.title()} · {key}")
            continue
        target = interface if section == "interface" else peers[-1]
        if normalized in HOOK_KEYS:
            hooks.append(f"{section.title()} · {key}")
            continue
        if normalized not in SUPPORTED_KEYS[section]:
            unsupported.append(f"{section.title()} · {key}")
            continue
        target[CANONICAL_EDITABLE[section][normalized]] = value

    if not has_interface or not any(key.casefold() == "privatekey" for key in _section_keys(lines, "interface")):
        raise ProfileError("Interface section with a PrivateKey is required")
    for index, peer in enumerate(peers, start=1):
        if not any(key.casefold() == "publickey" for key in peer):
            raise ProfileError(f"Peer {index} is missing PublicKey")
    if not peers:
        raise ProfileError("At least one Peer section is required")
    for key, value in interface.items():
        canonical = next((name for name in EDITABLE_INTERFACE if name.casefold() == key.casefold()), None)
        if canonical:
            _validate_value(canonical, value)
        elif key.casefold() == "publickey":
            _validate_wireguard_key(value, key)
    for peer in peers:
        for key, value in peer.items():
            canonical = next((name for name in EDITABLE_PEER if name.casefold() == key.casefold()), None)
            if canonical:
                _validate_value(canonical, value)
    return ParsedProfile(tuple(lines), interface, tuple(peers), tuple(hidden), tuple(unsupported), tuple(hooks))


def _section_keys(lines: Iterable[str], wanted: str) -> list[str]:
    current = ""
    found = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            current = stripped[1:-1].strip().casefold()
        elif current == wanted and "=" in line:
            found.append(line.split("=", 1)[0].strip())
    return found


def update_profile(parsed: ParsedProfile, interface: dict[str, str], peers: list[dict[str, str]]) -> bytes:
    if parsed.hooks:
        raise ProfileError("Profiles containing command hooks cannot be exported")
    if len(peers) != len(parsed.peers):
        raise ProfileError("Peer count cannot be changed in this editor")
    values: dict[tuple[int, str], tuple[str, str]] = {}
    for key in EDITABLE_INTERFACE:
        if key in interface:
            value = _validate_value(key, interface[key])
            values[(0, key.casefold())] = (key, value)
    for peer_index, peer in enumerate(peers, start=1):
        for key in EDITABLE_PEER:
            if key in peer:
                value = _validate_value(key, peer[key])
                values[(peer_index, key.casefold())] = (key, value)

    current_section = ""
    section_number = 0
    present: set[tuple[int, str]] = set()
    for line in parsed.lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            current_section = stripped[1:-1].strip().casefold()
            if current_section == "peer":
                section_number += 1
            continue
        if current_section in {"interface", "peer"} and "=" in line and not stripped.startswith(("#", ";")):
            key = line.split("=", 1)[0].strip().casefold()
            present.add((0 if current_section == "interface" else section_number, key))

    additions: dict[int, list[tuple[str, str]]] = {}
    for marker, (key, value) in values.items():
        if marker not in present and value:
            additions.setdefault(marker[0], []).append((key, value))

    lines: list[str] = []
    current_section = ""
    section_number = 0
    for line in parsed.lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            current_section = stripped[1:-1].strip().casefold()
            if current_section == "peer":
                section_number += 1
            lines.append(line)
            section_id = 0 if current_section == "interface" else section_number
            for key, value in additions.get(section_id, ()):
                lines.append(f"{key} = {value}")
            continue
        marker = None
        if current_section in {"interface", "peer"} and "=" in line and not stripped.startswith(("#", ";")):
            key_id = line.split("=", 1)[0].strip().casefold()
            marker = (0 if current_section == "interface" else section_number, key_id)
        if marker in values:
            key, value = values[marker]
            if value:
                lines.append(f"{key} = {value}")
        else:
            lines.append(line)
    output = "\n".join(lines).rstrip() + "\n"
    encoded = output.encode("utf-8")
    if len(encoded) > MAX_PROFILE_BYTES:
        raise ProfileError("Edited profile exceeds the size limit")
    parse_profile(encoded)
    return encoded


def _validate_value(key: str, raw: object) -> str:
    raw_text = str(raw or "")
    if any(ord(char) < 32 or ord(char) == 127 or char in "\x85\u2028\u2029" for char in raw_text):
        raise ProfileError(f"Invalid value for {key}")
    value = raw_text.strip()
    if not value:
        return ""
    if len(value) > 1024:
        raise ProfileError(f"Invalid value for {key}")
    if key in {"Address", "AllowedIPs"}:
        import ipaddress

        for item in value.split(","):
            try:
                ipaddress.ip_interface(item.strip()) if key == "Address" else ipaddress.ip_network(item.strip(), strict=False)
            except ValueError as exc:
                raise ProfileError(f"Invalid IP prefix in {key}") from exc
    if key == "MTU" or key == "PersistentKeepalive":
        if not value.isascii() or not value.isdecimal() or int(value) > 65535:
            raise ProfileError(f"Invalid number for {key}")
    if key == "Table" and value.casefold() not in {"off", "auto"}:
        if not value.isascii() or not value.isdecimal() or int(value) > 2**31 - 1:
            raise ProfileError("Table must be 'off' or a table number")
    if key == "DNS":
        for item in value.split(","):
            candidate = item.strip()
            if not candidate:
                raise ProfileError("Invalid DNS value")
            import ipaddress

            try:
                ipaddress.ip_address(candidate)
            except ValueError:
                if not re.fullmatch(r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", candidate):
                    raise ProfileError("Invalid DNS value")
    if key == "Endpoint":
        candidate = value
        if candidate.startswith("["):
            match = re.fullmatch(r"\[([^]]+)\]:(\d{1,5})", candidate)
            if not match:
                raise ProfileError("Endpoint must include a host and port")
            try:
                import ipaddress
                ipaddress.IPv6Address(match.group(1))
            except ValueError as exc:
                raise ProfileError("Invalid IPv6 endpoint") from exc
            port = int(match.group(2))
        else:
            match = re.fullmatch(r"([^:]+):(\d{1,5})", candidate)
            if not match:
                raise ProfileError("Endpoint must include a host and port")
            host, port_text = match.groups()
            if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
                raise ProfileError("Invalid endpoint host")
            port = int(port_text)
        if not 1 <= port <= 65535:
            raise ProfileError("Endpoint port must be between 1 and 65535")
    if key == "PublicKey":
        _validate_wireguard_key(value, key)
    return value


def _validate_wireguard_key(value: str, key: str) -> None:
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise ProfileError(f"Invalid WireGuard key in {key}") from exc
    if len(decoded) != 32:
        raise ProfileError(f"Invalid WireGuard key in {key}")


class DraftStore:
    """Short-lived private server-side storage; browser receives only random IDs."""

    def __init__(self, directory: Path, *, clock=time.time):
        self.directory = Path(directory)
        self.clock = clock

    def _prepare(self) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.directory.is_symlink() or not self.directory.is_dir():
            raise ProfileError("Unsafe draft storage")
        os.chmod(self.directory, 0o700)
        self._purge()

    def _existing_path(self, draft_id: str) -> Path:
        if not _DRAFT_ID.fullmatch(draft_id):
            raise ProfileError("Invalid draft")
        # Match an opaque ID to a server-side directory entry; never construct
        # a filesystem path from a request parameter.
        for path in self.directory.glob("*.json"):
            if path.stem == draft_id and not path.is_symlink() and path.is_file():
                return path
        raise ProfileError("Draft is unavailable")

    def _purge(self, maximum: int = MAX_DRAFTS) -> None:
        cutoff = self.clock() - DRAFT_TTL_SECONDS
        entries = []
        for path in self.directory.glob("*.json"):
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode):
                entries.append((info.st_mtime, path))
        for index, (modified, path) in enumerate(sorted(entries, key=lambda row: row[0], reverse=True)):
            if modified < cutoff or index >= maximum:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass

    def create(self, owner_id: int, payload: bytes) -> str:
        parse_profile(payload)
        self._prepare()
        self._purge(MAX_DRAFTS - 1)
        draft_id = secrets.token_hex(16)
        destination = self.directory / f"{draft_id}.json"
        temporary = self.directory / f".{draft_id}.tmp"
        content = json.dumps({"owner": int(owner_id), "created": self.clock(),
                              "payload": payload.decode("utf-8-sig")}, ensure_ascii=False).encode("utf-8")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
            os.chmod(destination, 0o600)
        finally:
            temporary.unlink(missing_ok=True)
        return draft_id

    def read(self, draft_id: str, owner_id: int) -> bytes:
        self._prepare()
        return self._read_path(self._existing_path(draft_id), owner_id)

    def _read_path(self, path: Path, owner_id: int) -> bytes:
        fd = None
        try:
            checked = path.lstat()
            if not stat.S_ISREG(checked.st_mode) or checked.st_size > MAX_DRAFT_RECORD_BYTES:
                raise ProfileError("Draft is unavailable")
            flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                     | getattr(os, "O_BINARY", 0))
            fd = os.open(path, flags)
            opened = os.fstat(fd)
            if (not stat.S_ISREG(opened.st_mode) or (checked.st_dev, checked.st_ino) != (opened.st_dev, opened.st_ino)
                    or opened.st_size > MAX_DRAFT_RECORD_BYTES):
                raise ProfileError("Draft is unavailable")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(MAX_DRAFT_RECORD_BYTES + 1)
            after = os.fstat(fd)
            current = path.lstat()
            if (len(raw) > MAX_DRAFT_RECORD_BYTES or len(raw) != opened.st_size
                    or not stat.S_ISREG(current.st_mode)
                    or (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino)
                    or (after.st_size, after.st_mtime_ns) != (opened.st_size, opened.st_mtime_ns)
                    or (current.st_size, current.st_mtime_ns) != (opened.st_size, opened.st_mtime_ns)):
                raise ProfileError("Draft is unavailable")
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict) or type(data.get("owner")) is not int or data["owner"] != int(owner_id):
                raise ProfileError("Draft is unavailable")
            created = data.get("created")
            if type(created) not in (int, float):
                raise ProfileError("Draft is unavailable")
            age = self.clock() - created
            if not math.isfinite(age) or not 0 <= age < DRAFT_TTL_SECONDS:
                raise ProfileError("Draft is unavailable")
            payload = data.get("payload")
            if not isinstance(payload, str):
                raise ProfileError("Draft is unavailable")
            encoded = payload.encode("utf-8")
            if len(encoded) > MAX_PROFILE_BYTES:
                raise ProfileError("Draft is unavailable")
            return encoded
        except (OSError, ValueError, TypeError, OverflowError, RecursionError) as exc:
            raise ProfileError("Draft is unavailable") from exc
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError as exc:
                    raise ProfileError("Draft is unavailable") from exc

    def delete(self, draft_id: str, owner_id: int) -> None:
        self._prepare()
        path = self._existing_path(draft_id)
        self._read_path(path, owner_id)
        try:
            path.unlink()
        except FileNotFoundError as exc:
            raise ProfileError("Draft is unavailable") from exc
