"""TLS trust roots for one operator-configured camera, isolated from app-wide trust."""
import os
from pathlib import Path
import ssl
import stat

_LIMIT = 64 * 1024
_BEGIN = "-----BEGIN CERTIFICATE-----"
_END = "-----END CERTIFICATE-----"


def _read_certificates(path):
    if not Path(path).is_absolute() or Path(path).is_symlink():
        raise ValueError("use an absolute local CA file")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as source:
        metadata = os.fstat(source.fileno())
        if not stat.S_ISREG(metadata.st_mode) or not 1 <= metadata.st_size <= _LIMIT:
            raise ValueError("invalid CA file size or type")
        raw = source.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ValueError("CA file too large")
    pem = raw.decode("ascii")
    blocks = pem.strip().split(_END)
    if not 2 <= len(blocks) <= 17 or blocks[-1].strip():
        raise ValueError("expected PEM certificates")
    if any(not block.lstrip().startswith(_BEGIN) or "-----" in block.lstrip()[len(_BEGIN):]
           for block in blocks[:-1]):
        raise ValueError("only PEM certificates are permitted")
    return pem


def camera_context(ca_file):
    """Use only the configured CA, retaining hostname and chain verification."""
    context = ssl.create_default_context(cadata=_read_certificates(ca_file))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context
