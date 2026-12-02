"""Run unchanged with CPython or a real MicroPython Unix/board interpreter."""
from device_event_codec import MAX_COUNTER, decode_ack, decode_press, encode_ack, encode_press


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


if __name__ == "__main__":
    check()
    print("simpleoffice_portable_device_codec=pass")
