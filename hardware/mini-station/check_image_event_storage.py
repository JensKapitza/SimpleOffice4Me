"""One phase of a disposable, offline ARM64 image storage check."""
import os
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
    directory, phase = sys.argv[1:]
    require(os.geteuid() == 65534 and os.uname().machine == "aarch64")
    run(Path(directory), phase)
    print("scanstation_arm_outbox_phase=" + phase, flush=True)


if __name__ == "__main__":
    main()
