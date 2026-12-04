"""One phase of a disposable, offline native Debian image storage check."""
from os import geteuid, uname
from pathlib import Path
import sys

from debian_event_storage import DebianEventStorage
from device_event_codec import DeviceOutbox, encode_ack


def require(condition):
    if not condition:
        raise RuntimeError("unexpected state in image outbox check")


def run(directory, phase):
    storage = DebianEventStorage(directory)
    pending = DeviceOutbox(storage.load, storage.replace)
    if phase == "write":
        storage.initialize()
        require(pending.queue("fixture-button") == b"SO1 1 fixture-button\n")
    elif phase == "ack":
        require(pending.pending() == b"SO1 1 fixture-button\n")
        require(pending.acknowledge(encode_ack(1, "b" * 32)) == "b" * 32)
    elif phase == "next":
        require(pending.pending() is None)
        require(pending.queue("fixture-second") == b"SO1 2 fixture-second\n")
    else:
        raise ValueError("unrecognized image test phase")


def main():
    directory, phase, expected_arch = sys.argv[1:]
    if expected_arch not in {"aarch64", "x86_64"}:
        raise ValueError("unsupported image outbox architecture")
    if geteuid() != 65534:
        raise RuntimeError("image outbox check requires the unprivileged fixture user")
    if uname().machine != expected_arch:
        raise RuntimeError("image outbox architecture does not match the selected profile")
    run(Path(directory), phase)
    print(f"scanstation_image_outbox_phase={phase}; arch={expected_arch}", flush=True)


if __name__ == "__main__":
    main()
