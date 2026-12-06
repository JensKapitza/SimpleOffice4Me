"""Verify installed Debian armel tools on QEMU ARM1176, without radio or camera."""
import os
import subprocess


def run(*args, expected=(), ceiling=262_144):
    env = {**os.environ, "HOME": "/tmp", "GST_REGISTRY": "/tmp/simpleoffice-armel-gst.bin",
           "GST_REGISTRY_FORK": "no"}
    result = subprocess.run(
        ["/simpleoffice-qemu", "-cpu", "arm1176", *args], env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=40, check=False,
    )
    if result.returncode or len(result.stdout) > ceiling or any(x not in result.stdout for x in expected):
        command = args[0]
        raise RuntimeError(f"Debian armel local-tool test failed: {command}; exit={result.returncode}")
    return result.stdout


def main():
    run("/usr/sbin/iw", "--version", expected=(b"iw version",))
    run("/usr/sbin/wpa_supplicant", "-v", expected=(b"wpa_supplicant",))
    # Neither tool starts a service or attempts to associate to an access point.
    print("trixie_armel_usb_wlan_userspace=pass; radio=not_exercised", flush=True)
    # Check the system CPython v2 API used by door_gpio.py. No /dev/gpiochip
    # access and no service enablement are required to build the image.
    run("/usr/bin/gpioinfo", "--version", expected=(b"libgpiod",))
    run("/usr/bin/python3", "-I", "-B", "-c",
        "import gpiod; from gpiod.line import Bias, Direction; "
        "assert callable(gpiod.request_lines); "
        "gpiod.LineSettings(direction=Direction.INPUT, bias=Bias.PULL_UP, active_low=True)")
    print("trixie_armel_gpio_userspace=pass; api=libgpiod_v2; physical_gpio=not_exercised", flush=True)
    run("/usr/bin/gst-inspect-1.0", "libcamerasrc", expected=(b"libcamerasrc",))
    run("/usr/bin/gst-inspect-1.0", "v4l2src", expected=(b"v4l2src",))
    jpg = run(
        "/usr/bin/gst-launch-1.0", "-q", "videotestsrc", "num-buffers=1", "!",
        "video/x-raw,format=NV12,colorimetry=bt709,width=640,height=480,framerate=15/1",
        "!", "videoconvert", "!", "jpegenc", "snapshot=true", "quality=75", "!", "fdsink", "fd=1",
        "sync=false", ceiling=384 * 1024,
    )
    if not (len(jpg) > 4 and jpg.startswith(b"\xff\xd8") and jpg.endswith(b"\xff\xd9")):
        raise RuntimeError("The armel JPEG fixture did not produce a complete frame")
    print("trixie_armel_jpeg=pass; source=synthetic; physical_camera=not_exercised", flush=True)


if __name__ == "__main__":
    main()
