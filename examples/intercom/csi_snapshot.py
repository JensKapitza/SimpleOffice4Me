"""One local, bounded CSI still; never triggered by a network input."""
import os
import selectors
import subprocess
from time import monotonic

_CAMERA = "/usr/bin/rpicam-still"
_MAX_BYTES = 384 * 1024
_TIMEOUT_SECONDS = 4
_ARGS = ("--nopreview", "--timeout", "750", "--encoding", "jpg",
         "--width", "640", "--height", "480", "--quality", "75", "--output", "-")


def _looks_like_jpeg(data):
    # This is only an envelope check, not a decoder for untrusted network images.
    return len(data) >= 4 and data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9")


def capture_snapshot():
    """Return one JPEG in memory or fail without preserving any image or logs."""
    deadline = monotonic() + _TIMEOUT_SECONDS
    try:
        # Fixed operator-installed executable, no shell, and no variable options from a request.
        with subprocess.Popen(
            (_CAMERA, *_ARGS), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as process:
            try:
                image = _read_output(process.stdout, deadline)
                remaining = deadline - monotonic()
                if remaining <= 0 or process.wait(timeout=remaining) != 0 or not _looks_like_jpeg(image):
                    raise OSError("Unusable still")
                return bytes(image)
            finally:
                if process.poll() is None:
                    process.kill()
    except (OSError, subprocess.SubprocessError):
        raise OSError("CSI snapshot unavailable") from None


def _read_output(pipe, deadline):
    image = bytearray()
    with selectors.DefaultSelector() as ready:
        ready.register(pipe, selectors.EVENT_READ)
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0 or not ready.select(remaining):
                raise OSError("CSI read deadline")
            chunk = os.read(pipe.fileno(), min(16 * 1024, _MAX_BYTES + 1 - len(image)))
            if not chunk:
                return image
            image += chunk
            if len(image) > _MAX_BYTES:
                raise OSError("CSI output exceeds limit")


def main():
    """No image, logs, network connection or camera details are emitted."""
    from argparse import ArgumentParser
    import sys

    ArgumentParser(description="Capture one temporary CSI image to check this station").parse_args()
    try:
        capture_snapshot()
    except OSError:
        print("CSI: kein JPEG. Kamerazugriff und rpicam-still auf der Station prüfen.", file=sys.stderr)
        return 1
    print("CSI: ein JPEG erfasst, kein Bild gespeichert.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
