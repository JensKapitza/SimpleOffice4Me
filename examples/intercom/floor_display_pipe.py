"""One inherited, non-listening Unix socket for the owned floor-display process."""
from contextlib import contextmanager
import socket
import sqlite3
import struct
from threading import Event, Thread

from floor_access import Viewer

_HEADER = struct.Struct("!II")  # JPEG byte count, then milliseconds of display lease.


def _serve(channel, receiver, viewer, stopped):
    channel.settimeout(0.25)
    while not stopped.is_set():
        try:
            request = channel.recv(1)
        except TimeoutError:
            continue
        if request != b"J":
            return
        try:
            image, millis = (receiver.display_lease(viewer) if receiver else None) or (b"", 0)
        except sqlite3.Error:
            image, millis = b"", 0
        channel.sendall(_HEADER.pack(len(image), millis) + image)


@contextmanager
def private_display_pipe(fd, receiver, scope):
    if fd is None:
        yield
        return
    with socket.socket(fileno=fd) as channel:
        # Accept only an already connected AF_UNIX stream provided by the local supervisor.
        if channel.family != socket.AF_UNIX or channel.type != socket.SOCK_STREAM:
            raise ValueError("display pipe must be private")
        channel.getpeername()
        stopped = Event()
        viewer = Viewer(scope, True, True)

        def serve():
            try:
                _serve(channel, receiver, viewer, stopped)
            except OSError:
                pass  # The display must never affect ringing.

        worker = Thread(target=serve, name="floor-display", daemon=True)
        worker.start()
        try:
            yield
        finally:
            stopped.set()
            try:
                channel.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            worker.join(timeout=1)
