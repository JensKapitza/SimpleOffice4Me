"""Private in-process Piper provider for the embedded Android server.

No executable or voice is downloaded by this module. The APK runtime must
register a verified native implementation; a desktop CLI is not a substitute.
"""
from __future__ import annotations

import os
import stat
import threading
import time
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

MAX_INPUT_BYTES = 16 * 1024
MAX_OUTPUT_BYTES = 32 * 1024 * 1024
MAX_MODEL_BYTES = 256 * 1024 * 1024
MAX_CONFIG_BYTES = 1024 * 1024
MAX_SECONDS = 45


class _Provider(Protocol):
    def __call__(
        self, text: bytes, model: Path, config: Path,
        emit: Callable[[int, bytes], bool], stopped: Callable[[], bool],
    ) -> bool: ...


_provider: _Provider | None = None
_accepts_model: Callable[[Path], bool] | None = None
_synthesis_slot = threading.Lock()


def register_provider(provider: _Provider, *, accepts: Callable[[Path], bool] | None = None) -> None:
    """Register from platform startup only, never from an HTTP or WebView request."""
    global _provider, _accepts_model
    if not callable(provider):
        raise TypeError("Expected an Android Piper provider")
    _accepts_model = accepts
    _provider = provider


def available() -> bool:
    return _provider is not None


def supports_model(model: str | Path) -> bool:
    return available() and (_accepts_model is None or _accepts_model(Path(model)))


def _check_file(path: Path, limit: int) -> None:
    if path.is_symlink():
        raise ValueError("Piper voice files must not be symbolic links")
    status = path.stat()
    if not stat.S_ISREG(status.st_mode) or not 1 <= status.st_size <= limit:
        raise ValueError("Invalid Piper voice file")


def render(text: str, model: str, output: Path, *, cancel_event=None) -> None:
    """Write bounded mono PCM to a new private WAV or fail without leaving it."""
    provider = _provider
    if provider is None:
        raise RuntimeError("Bundled Android Piper is unavailable")
    encoded = text.encode("utf-8")
    if not 1 <= len(encoded) <= MAX_INPUT_BYTES or b"\0" in encoded:
        raise ValueError("Invalid Piper input")

    model_path = Path(model)
    if not model_path.is_absolute() or model_path.suffix.casefold() != ".onnx":
        raise ValueError("Invalid Piper model path")
    if not supports_model(model_path):
        raise RuntimeError("Bundled Android Piper does not support this voice")
    config_path = model_path.with_name(model_path.name + ".json")
    _check_file(model_path, MAX_MODEL_BYTES)
    _check_file(config_path, MAX_CONFIG_BYTES)

    deadline = time.monotonic() + MAX_SECONDS

    def stopped() -> bool:
        return (cancel_event is not None and cancel_event.is_set()) or time.monotonic() >= deadline

    if stopped():
        raise RuntimeError("Piper synthesis cancelled")
    if not _synthesis_slot.acquire(blocking=False):
        raise RuntimeError("Android Piper is busy")
    created = False
    complete = False
    try:
        # The caller provides a new path in its private temporary directory.
        fd = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        created = True
        with os.fdopen(fd, "wb") as stream, wave.open(stream, "wb") as wav:
            size = 0
            sample_rate = 0
            rejected = False
            wav.setnchannels(1)
            wav.setsampwidth(2)
            # Establish a valid WAV header even if the native provider fails
            # before sending any samples; the incomplete file is deleted.
            wav.setframerate(22_050)

            def emit(rate: int, pcm: bytes) -> bool:
                nonlocal size, sample_rate, rejected
                if (rejected or stopped() or not 8_000 <= rate <= 48_000
                        or (sample_rate and sample_rate != rate) or len(pcm) % 2
                        or size + len(pcm) > MAX_OUTPUT_BYTES - 44):
                    rejected = True
                    return False
                if not pcm:
                    return True
                if not sample_rate:
                    sample_rate = rate
                    wav.setframerate(rate)
                wav.writeframesraw(pcm)
                size += len(pcm)
                return True

            rendered = provider(encoded, model_path, config_path, emit, stopped)
            if stopped():
                raise RuntimeError("Piper synthesis cancelled")
            if not rendered or rejected or not size:
                raise RuntimeError("Android Piper failed to render speech")
        complete = True
    finally:
        _synthesis_slot.release()
        if created and not complete:
            output.unlink(missing_ok=True)
