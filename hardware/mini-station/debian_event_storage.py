"""Debian CPython storage for one outbox in an existing private enrollment directory.

The station must serialize calls and provide an app-owned directory under a
trusted parent. This module does not provision devices, choose destinations,
or provide SD-card power-loss guarantees beyond Linux's filesystem contract.
"""
import os
import stat

from device_event_codec import MAX_FRAME, NEW_OUTBOX

_STATE = "pending"
_TEMPORARY = ".pending-write"
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


class DebianEventStorage:
    def __init__(self, directory):
        self._directory = directory

    def _open_directory(self):
        fd = os.open(self._directory, _READ_FLAGS | os.O_DIRECTORY)
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            os.close(fd)
            raise PermissionError("outbox directory is not private")
        return fd

    @staticmethod
    def _open_state(directory):
        fd = os.open(_STATE, _READ_FLAGS, dir_fd=directory)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            os.close(fd)
            raise PermissionError("outbox file is not private")
        return fd

    def load(self):
        directory = self._open_directory()
        try:
            with os.fdopen(self._open_state(directory), "rb") as stream:
                value = stream.read(MAX_FRAME + 1)
            if not 1 <= len(value) <= MAX_FRAME:
                raise ValueError("invalid outbox file size")
            # A prior replace may have changed the visible name before a failed
            # directory fsync. Do not expose that state for sending until synced.
            os.fsync(directory)
            return value
        finally:
            os.close(directory)

    def initialize(self):
        """For explicit enrollment only; an existing state is never adopted or reset."""
        self._write(NEW_OUTBOX, initialize=True)

    def replace(self, value):
        self._write(value, initialize=False)

    def _write(self, value, *, initialize):
        if type(value) is not bytes or not 1 <= len(value) <= MAX_FRAME:
            raise ValueError("invalid outbox file size")
        directory = self._open_directory()
        created = False
        try:
            if not initialize:
                os.close(self._open_state(directory))
            else:
                try:
                    os.stat(_STATE, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise FileExistsError("outbox already exists")
            try:
                # The serialized writer can discard a pre-replace crash remnant.
                os.unlink(_TEMPORARY, dir_fd=directory)
            except FileNotFoundError:
                pass
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            fd = os.open(_TEMPORARY, flags, 0o600, dir_fd=directory)
            created = True
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(value)
                stream.flush()
                os.fsync(stream.fileno())
            if initialize:
                os.link(_TEMPORARY, _STATE, src_dir_fd=directory, dst_dir_fd=directory)
                os.unlink(_TEMPORARY, dir_fd=directory)
            else:
                os.replace(_TEMPORARY, _STATE, src_dir_fd=directory, dst_dir_fd=directory)
            created = False
            os.fsync(directory)
        finally:
            try:
                if created:
                    os.unlink(_TEMPORARY, dir_fd=directory)
            finally:
                os.close(directory)
