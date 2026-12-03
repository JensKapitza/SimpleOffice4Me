"""Local Debian speaker adapter; configure only from trusted station files."""
from io import BytesIO
import os
import re
import stat
import subprocess
import wave


_APLAY = "/usr/bin/aplay"
_PCM = re.compile(r"(?:hw|plughw):(?:CARD=)?[A-Za-z0-9_]{1,24},(?:DEV=)?[0-9]{1,2}")
_MAX_BYTES = 640_000
_MAX_SECONDS = 3


def _load_tone(path):
    # Refuse symlinks/non-regular files (including FIFOs) and bound the read.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
            raise ValueError("Invalid local chime file")
        data = file.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise ValueError("Local chime file is too large")
    try:
        with wave.open(BytesIO(data), "rb") as wav:
            channels, width, rate, count, compression, _ = wav.getparams()
            if (channels not in (1, 2) or width not in (1, 2)
                    or not 8000 <= rate <= 48000 or not 0 < count <= rate * _MAX_SECONDS
                    or compression != "NONE"):
                raise ValueError("Unsupported chime format or duration")
            samples = wav.readframes(count)
    except (wave.Error, EOFError):
        raise ValueError("Invalid chime WAV") from None
    if len(samples) != count * width * channels:
        raise ValueError("Truncated chime WAV")
    return channels, {1: "U8", 2: "S16_LE"}[width], rate, samples


class AlsaChime:
    def __init__(self, pcm, path, *, report=None):
        if not isinstance(pcm, str) or _PCM.fullmatch(pcm) is None:
            raise ValueError("Choose an explicit hardware ALSA PCM")
        channels, sample_format, rate, self._samples = _load_tone(path)
        self._report = report
        self._unavailable = False
        # No shell, PATH search, peer-provided parameters or implicit device fallback.
        self._command = (
            _APLAY, "--quiet", "--nonblock", f"--device={pcm}", "--file-type=raw",
            f"--channels={channels}", f"--format={sample_format}", f"--rate={rate}",
        )

    def __call__(self):
        try:
            subprocess.run(
                self._command, input=self._samples, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, check=True, timeout=_MAX_SECONDS + 1,
            )
        except (OSError, subprocess.SubprocessError):
            if not self._unavailable:
                self._unavailable = True
                if self._report is not None:
                    self._report(False)
            raise OSError("Configured ALSA output is not available") from None
        if self._unavailable:
            self._unavailable = False
            if self._report is not None:
                self._report(True)


def main():
    """Operator-only smoke check, runnable as the intended station user."""
    from argparse import ArgumentParser

    parser = ArgumentParser(description="Test the configured local ALSA chime")
    parser.add_argument("pcm", help="Explicit hw: or plughw: ALSA device")
    parser.add_argument("wav", help="Local PCM WAV, up to three seconds")
    args = parser.parse_args()
    try:
        AlsaChime(args.pcm, args.wav)()
    except (OSError, ValueError):
        parser.exit(1, "Chime unavailable: check the local WAV and the ALSA device.\n")


if __name__ == "__main__":
    main()
