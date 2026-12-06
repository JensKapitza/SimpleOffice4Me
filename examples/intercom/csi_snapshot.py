"""One local, bounded camera still; never triggered by a network input."""
import os
import re
import selectors
import subprocess
from time import monotonic

_CAMERA = "/usr/bin/rpicam-still"
_GSTREAMER = "/usr/bin/gst-launch-1.0"
BACKENDS = ("rpicam", "debian-libcamera", "debian-uvc")
_CSI_CAPS = "video/x-raw,format=NV12,colorimetry=bt709,width=640,height=480,framerate=15/1"
_UVC_CAPS = "video/x-raw,width=640,height=480"
_MAX_BYTES = 384 * 1024
_TIMEOUT_SECONDS = 4
_ARGS = ("--nopreview", "--timeout", "750", "--encoding", "jpg",
         "--width", "640", "--height", "480", "--quality", "75", "--output", "-")


def _looks_like_jpeg(data):
    # This is only an envelope check, not a decoder for untrusted network images.
    return len(data) >= 4 and data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9")


def _gstreamer_command(source, caps=_CSI_CAPS):
    return (_GSTREAMER, "-q", *source, "!", "queue", "max-size-buffers=1", "!", caps,
            "!", "videoconvert", "!", "jpegenc", "snapshot=true", "quality=75",
            "!", "fdsink", "fd=1", "sync=false")


def capture_command(backend, camera_id):
    if backend == "rpicam" and camera_id is None:
        return (_CAMERA, *_ARGS)
    if (backend == "debian-libcamera" and isinstance(camera_id, str)
            and re.fullmatch(r"[a-zA-Z0-9/][a-zA-Z0-9/._@-]{0,255}", camera_id)):
        # gst-launch parses a pipeline language. The camera identifier is
        # deliberately one token and cannot contain quoting, whitespace or operators.
        return _gstreamer_command(("libcamerasrc", f"camera-name={camera_id}"))
    if (backend == "debian-uvc" and isinstance(camera_id, str)
            and re.fullmatch(r"/dev/v4l/by-(?:id|path)/[a-zA-Z0-9][a-zA-Z0-9._:+-]{0,192}-video-index0", camera_id)):
        # Bind to a stable udev identity or physical port; never auto-select /dev/video0.
        return _gstreamer_command(("v4l2src", "num-buffers=1", f"device={camera_id}"), _UVC_CAPS)
    raise ValueError("invalid local camera backend or device identifier")


def capture_snapshot(backend="rpicam", camera_id=None):
    """Use exactly one explicitly selected local camera backend, never a fallback."""
    return _capture(capture_command(backend, camera_id))


def _capture(command):
    """Return one JPEG in memory or fail without preserving any image or logs."""
    deadline = monotonic() + _TIMEOUT_SECONDS
    try:
        # Fixed operator-installed executable, no shell, and no variable options from a request.
        with subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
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

    parser = ArgumentParser(description="Capture one temporary camera image to check this station")
    parser.add_argument("--camera-backend", choices=BACKENDS, default="rpicam")
    parser.add_argument("--camera-id", help="explicit local libcamera ID or stable UVC device path")
    args = parser.parse_args()
    try:
        capture_snapshot(args.camera_backend, args.camera_id)
    except (OSError, ValueError):
        print("Kamera: kein JPEG. Kamerazugriff und den gewählten lokalen Kameratreiber prüfen.", file=sys.stderr)
        return 1
    print("Kamera: ein JPEG erfasst, kein Bild gespeichert.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
