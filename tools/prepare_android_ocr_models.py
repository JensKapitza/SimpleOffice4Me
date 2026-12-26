#!/usr/bin/env python3
"""Stage pinned tessdata_fast models for inclusion in the Android APK."""
from __future__ import annotations

import argparse
import hashlib
import os
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

COMMIT = "65727574dfcd264acbb0c3e07860e4e9e9b22185"  # Signed 4.1.0 tag
BASE = f"https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/{COMMIT}"
MODELS = {
    "deu.traineddata": (1525436, "19d219bbb6672c869d20a9636c6816a81eb9a71796cb93ebe0cb1530e2cdb22d"),
    "eng.traineddata": (4113088, "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2"),
}


_RETRY_DELAYS_SECONDS = (1, 2, 8, 24)
_TRANSIENT_HTTP_CODES = frozenset({429, 500, 502, 503, 504})


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "Unexpected OCR model redirect", headers, fp)


def _verified(content: bytes, size: int, digest: str) -> bool:
    return len(content) == size and hashlib.sha256(content).hexdigest() == digest


def _download(opener: urllib.request.OpenerDirector, url: str, size: int) -> bytes:
    def fetch() -> bytes:
        with opener.open(url, timeout=30) as response:
            return response.read(size + 1)

    for delay in _RETRY_DELAYS_SECONDS:
        try:
            return fetch()
        except urllib.error.HTTPError as error:
            if error.code not in _TRANSIENT_HTTP_CODES:
                raise
            error.close()
        except urllib.error.URLError as error:
            if not isinstance(error.reason, TimeoutError):
                raise
        except TimeoutError:
            pass
        time.sleep(delay)
    return fetch()


def _verified_local(path: Path, size: int, digest: str) -> bytes | None:
    """A cache hit is merely a source of bytes, not a verification result."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
            return None
        with path.open("rb") as source:
            data = source.read(size + 1)
    except OSError:
        return None
    return data if _verified(data, size, digest) else None


def stage_models(destination: Path, *, cache: Path | None = None) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    opener = urllib.request.build_opener(NoRedirect())
    for name, (size, digest) in MODELS.items():
        target = destination / name
        if _verified_local(target, size, digest) is not None:
            continue
        data = _verified_local(cache / name, size, digest) if cache else None
        if data is None:
            data = _download(opener, f"{BASE}/{name}", size)
        if not _verified(data, size, digest):
            raise RuntimeError(f"Pinned OCR model {name} failed size/SHA-256 verification")
        staging = None
        try:
            with tempfile.NamedTemporaryFile(dir=destination, delete=False) as output:
                staging = Path(output.name)
                output.write(data)
            os.replace(staging, target)
        finally:
            if staging is not None:
                staging.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    cache = os.environ.get("SIMPLEOFFICE_ANDROID_OCR_MODEL_CACHE")
    stage_models(parser.parse_args().output, cache=Path(cache) if cache else None)


if __name__ == "__main__":
    main()
