"""Authenticated local-only display for a single enrolled floor."""
import hmac
import os
import re
import stat
import struct
from threading import Lock
from time import monotonic

_MAX_IMAGE = 384 * 1024
_HEADER = struct.Struct("!II")  # JPEG byte count, then milliseconds of display lease.
_PAGE = """<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Etagenbild</title><link rel="stylesheet" href="/etage/layout.css">
<script defer src="/etage/anzeige.js"></script></head><body>
<h1>Etagenbild</h1><p id="status" role="status">Warte auf einen Klingelruf.</p>
<img id="frame" hidden alt="Foto vom aktuellen Klingelruf"></body></html>"""
_STYLE = "body{font-family:system-ui;margin:1.5rem}img{width:min(100%,52rem);height:auto}"
_SCRIPT = """const photo = document.getElementById("frame");
const statusLine = document.getElementById("status");
let current = null, timer = null, generation = 0, suspended = false;
function clearPhoto(message) {
  clearTimeout(timer);
  timer = null;
  photo.hidden = true;
  photo.removeAttribute("src");
  if (current) URL.revokeObjectURL(current);
  current = null;
  statusLine.textContent = message;
}
async function refresh() {
  const started = performance.now();
  const requestedGeneration = generation;
  try {
    if (document.hidden || suspended) return;
    const response = await fetch("/etage/bild", {cache:"no-store", signal:AbortSignal.timeout(900)});
    if (requestedGeneration !== generation || suspended) return;
    if (response.status !== 200 || document.hidden) {
      clearPhoto("Kein aktives Etagenbild.");
      return;
    }
    const jpeg = await response.blob();
    const millis = Number(response.headers.get("X-Intercom-View-Millis")) - (performance.now() - started);
    if (requestedGeneration !== generation || suspended) return;
    if (!(millis > 0 && millis <= 2000) || document.hidden) {
      clearPhoto("Kein aktives Etagenbild.");
      return;
    }
    clearPhoto("");
    current = URL.createObjectURL(jpeg);
    photo.src = current;
    photo.hidden = false;
    timer = setTimeout(() => clearPhoto("Kein aktives Etagenbild."), millis);
  } catch {
    clearPhoto("Kein aktives Etagenbild.");
  } finally {
    setTimeout(refresh, 650);
  }
}
function invalidatePhoto() {
  generation += 1;
  clearPhoto("Kein aktives Etagenbild.");
}
document.addEventListener("visibilitychange", () => {
  if (document.hidden) invalidatePhoto();
});
window.addEventListener("pagehide", () => {
  suspended = true;
  invalidatePhoto();
});
window.addEventListener("pageshow", () => { suspended = false; });
refresh();
"""


def read_display_key(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > 129):
            raise ValueError("Etagenzugang muss eine private Schlüsseldatei sein.")
        key = stream.read(130).removesuffix(b"\n")
    if re.fullmatch(rb"[A-Za-z0-9_-]{32,128}", key) is None:
        raise ValueError("Ungültiger Etagenzugang.")
    return key


class LocalDisplayChannel:
    """Only the already-owned child can provide an image for this display."""
    def __init__(self, channel):
        self._channel = channel
        self._lock = Lock()

    def _read(self, size, deadline):
        data = bytearray()
        while len(data) < size:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("display relay is not responding")
            self._channel.settimeout(remaining)
            part = self._channel.recv(min(size - len(data), 16384))
            if not part:
                raise OSError("display relay closed")
            data.extend(part)
        return bytes(data)

    def picture(self):
        if not self._lock.acquire(timeout=0.1):
            return None
        try:
            started = monotonic()
            deadline = started + 0.6
            self._channel.settimeout(0.6)
            self._channel.sendall(b"J")
            length, millis = _HEADER.unpack(self._read(_HEADER.size, deadline))
            if length == 0 and millis == 0:
                return None
            if not (1 <= length <= _MAX_IMAGE and 1 <= millis <= 2000):
                raise ValueError("invalid private display frame")
            jpeg = self._read(length, deadline)
            lease = millis - int(1000 * (monotonic() - started))
            return (jpeg, lease) if lease > 0 else None
        except (OSError, ValueError):
            # Never reuse a connection with uncertain framing.
            self._channel.close()
            return None
        finally:
            self._lock.release()


def register_display(app, key_file, picture):
    from flask import Response, abort, request

    def authorize():
        if request.remote_addr not in ("127.0.0.1", "::1") or request.headers.get(
            "Sec-Fetch-Site", "none",
        ) not in ("none", "same-origin"):
            abort(404)
        try:
            key = read_display_key(key_file)
        except (OSError, ValueError):
            abort(404)
        auth = request.authorization
        if auth is None or auth.type != "basic" or auth.username != "etage" or not hmac.compare_digest(
            (auth.password or "").encode("utf-8"), key,
        ):
            return Response("Etagenzugang erforderlich.", 401,
                            {"WWW-Authenticate": 'Basic realm="Etagenbild", charset="UTF-8"'})
        return None

    @app.get("/etage")
    def floor_page():
        denied = authorize()
        return denied if denied is not None else Response(_PAGE, mimetype="text/html")

    @app.get("/etage/layout.css")
    def floor_layout():
        denied = authorize()
        return denied if denied is not None else Response(_STYLE, mimetype="text/css")

    @app.get("/etage/anzeige.js")
    def floor_script():
        denied = authorize()
        return denied if denied is not None else Response(_SCRIPT, mimetype="text/javascript")

    @app.get("/etage/bild")
    def floor_picture():
        denied = authorize()
        if denied is not None:
            return denied
        # Reject navigation / embed attempts apart from the enrolled same-origin display.
        if request.headers.get("Sec-Fetch-Mode") not in (None, "cors", "same-origin"):
            abort(404)
        image = picture()
        if image is None:
            return Response(status=204)
        jpeg, millis = image
        return Response(jpeg, mimetype="image/jpeg", headers={"X-Intercom-View-Millis": str(millis)})
