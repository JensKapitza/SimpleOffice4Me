"""Private offline preparation slice. Use a trusted staging root, not raw SD I/O."""
import hashlib
import os
from pathlib import Path
import re
import subprocess


def _openssl(*args, **kwargs):
    return subprocess.run(["openssl", *args], check=True, timeout=10,
                          stderr=subprocess.PIPE, **kwargs)


def public_fingerprint(key: Path) -> str:
    """Hash canonical SubjectPublicKeyInfo, not the user-facing station label."""
    result = _openssl("pkey", "-in", str(key), "-pubout", "-outform", "DER",
                      stdout=subprocess.PIPE)
    return hashlib.sha256(result.stdout).hexdigest()


def prepare_station(root: Path, slot: str) -> str:
    """Prepare a fresh key in a new directory. Return only its public fingerprint.

    Each invocation targets a new physical-media staging directory. Any existing
    identity or incomplete prior preparation requires deliberate recovery.
    """
    if not isinstance(slot, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", slot):
        raise ValueError("invalid station slot")
    target = root / slot
    target.mkdir(mode=0o700, exist_ok=False)
    key = target / "station.key"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(key, flags, 0o600), "wb") as stream:
        _openssl("genpkey", "-algorithm", "EC", "-pkeyopt",
                 "ec_paramgen_curve:prime256v1", stdout=stream)
        stream.flush()
        os.fsync(stream.fileno())
    fingerprint = public_fingerprint(key)
    for directory in (target, root):
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    return fingerprint
