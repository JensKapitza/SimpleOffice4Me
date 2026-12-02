"""Run unchanged with CPython or a real MicroPython Unix/board interpreter."""
from device_event_codec import (
    MAX_COUNTER, MAX_FRAME, NEW_OUTBOX, DeviceOutbox, decode_ack, decode_press, encode_ack, encode_press,
)


def rejects(function, *args):
    try:
        function(*args)
    except ValueError:
        return
    raise AssertionError("invalid frame accepted")


def check():
    press = encode_press(17, "button-2")
    assert press == b"SO1 17 button-2\n"
    assert decode_press(press) == (17, "button-2")
    assert decode_press(encode_press(MAX_COUNTER, "end")) == (MAX_COUNTER, "end")
    event = "e07b001581a8f220c3d61a302dd34fb2"
    receipt = encode_ack(17, event)
    assert decode_ack(receipt, 17) == event
    for invalid in (
        b"SO1 17 button-2 floor-4\n", b"SO1 017 button-2\n", b"SO1 +17 button-2\n",
        b"SO1 17 button-2\r\n", b"SO1 17 button-2\nSO1 18 x\n", b"SO1 17 \x00\n",
        b"SO1 17 \xff\n", b"SO1 17 " + b"x" * 97 + b"\n", b"SO0 17 button-2\n",
    ):
        rejects(decode_press, invalid)
    rejects(encode_press, True, "button-2")
    rejects(encode_press, 0, "button-2")
    rejects(encode_ack, 17, event.upper())
    rejects(decode_ack, receipt, 18)
    rejects(decode_ack, press, 17)


def check_outbox():
    state = [NEW_OUTBOX]
    event_id = "e07b001581a8f220c3d61a302dd34fb2"

    def load():
        return state[0]

    def replace(value):
        state[0] = value

    def fail_before_replace(_):
        raise OSError("synthetic write failure")

    def fail_after_replace(value):
        replace(value)
        raise OSError("synthetic uncertain write")

    def interrupted(write, action, argument):
        try:
            getattr(DeviceOutbox(load, write), action)(argument)
        except OSError:
            return
        raise AssertionError("an interrupted write must not appear successful")

    interrupted(fail_before_replace, "queue", "button-2")
    outbox = DeviceOutbox(load, replace)
    assert outbox.pending() is None
    interrupted(fail_after_replace, "queue", "button-2")
    resumed = DeviceOutbox(load, replace)
    original = resumed.pending()
    assert original == b"SO1 1 button-2\n"
    rejects(resumed.queue, "button-4")
    rejects(resumed.acknowledge, encode_ack(2, event_id))
    receipt = encode_ack(1, event_id)
    interrupted(fail_before_replace, "acknowledge", receipt)
    assert resumed.pending() == original
    interrupted(fail_after_replace, "acknowledge", receipt)
    assert DeviceOutbox(load, replace).pending() is None
    assert resumed.queue("button-4") == b"SO1 2 button-4\n"
    rejects(resumed.acknowledge, receipt)
    assert resumed.pending() == b"SO1 2 button-4\n"

    for bad_state in (None, b"", b"SO1-IDLE 0 -\n", b"SO1-IDLE 3 button-2\n"):
        state[0] = bad_state
        rejects(resumed.pending)
        rejects(resumed.queue, "button-2")
        assert state[0] == bad_state

    state[0] = encode_press(MAX_COUNTER, "last")
    assert resumed.acknowledge(encode_ack(MAX_COUNTER, event_id)) == event_id
    assert resumed.pending() is None
    rejects(resumed.queue, "button-2")
    rejects(resumed.acknowledge, receipt)


def check_file_reopen(path, phase):
    """Use a synthetic file in a private guest directory; not a storage adapter."""
    import os

    def load():
        with open(path, "rb") as handle:
            return handle.read(MAX_FRAME + 1)

    def replace_fixture(value):
        staged = path + ".staged"
        with open(staged, "wb") as handle:
            assert handle.write(value) == len(value)
        os.rename(staged, path)

    outbox = DeviceOutbox(load, replace_fixture)
    if phase == "write":
        replace_fixture(NEW_OUTBOX)
        assert outbox.queue("button-2") == b"SO1 1 button-2\n"
    elif phase == "resume":
        assert outbox.pending() == b"SO1 1 button-2\n"
        event_id = "e07b001581a8f220c3d61a302dd34fb2"
        rejects(outbox.acknowledge, encode_ack(2, event_id))
        assert outbox.pending() == b"SO1 1 button-2\n"
        assert outbox.acknowledge(encode_ack(1, event_id)) == event_id
    elif phase == "next":
        assert outbox.pending() is None
        assert outbox.queue("button-4") == b"SO1 2 button-4\n"
    else:
        raise ValueError("unrecognized test phase")
    print("simpleoffice_guest_file_phase=" + phase)


if __name__ == "__main__":
    import sys

    if len(sys.argv) == 4 and sys.argv[1] == "--guest-file-fixture":
        check_file_reopen(sys.argv[2], sys.argv[3])
    else:
        check()
        check_outbox()
        print("simpleoffice_portable_device_codec=pass")
