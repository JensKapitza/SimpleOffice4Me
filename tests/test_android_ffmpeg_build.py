"""Check the real Android FFmpeg ELF-check loop with disposable command fixtures."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


_BUILD = Path(__file__).resolve().parents[1] / "tools" / "build_android_ffmpeg.sh"


@unittest.skipUnless(os.name == "posix" and all(shutil.which(x) for x in ("bash", "yes", "head")),
                     "POSIX build-tool fixture required")
class AndroidFfmpegBuildTests(unittest.TestCase):
    def _verify(self, machine="X86-64", linker="/system/bin/linker64"):
        source = _BUILD.read_text(encoding="utf-8")
        loop = source[source.index("for executable in ffmpeg ffprobe; do"):
                      source.index("# FFmpeg's Android configure branch")]
        with tempfile.TemporaryDirectory() as name:
            work = Path(name)
            (work / "install/bin").mkdir(parents=True)
            (work / "stage").mkdir()
            for exe in ("ffmpeg", "ffprobe"):
                (work / "install/bin" / exe).write_bytes(b"synthetic executable")
            probe = work / "llvm-readelf"
            probe.write_text(
                "#!/usr/bin/env bash\n"
                "if [[ \"$1\" == -h ]]; then\n"
                "  printf '  Machine: %s\\n' \"$MACHINE_FIXTURE\"\n"
                "  yes filler | head -n 90000 || exit 74\n"
                "else\n"
                "  printf '  [Requesting program interpreter: %s]\\n' \"$LINKER_FIXTURE\"\n"
                "fi\n",
                encoding="utf-8",
            )
            probe.chmod(0o700)
            return subprocess.run(
                ["bash", "-c", 'set -euo pipefail\nwork="$1"\nbin="$work"\nmachine=X86-64\n' + loop,
                 "elf-fixture", name],
                env={**os.environ, "MACHINE_FIXTURE": machine, "LINKER_FIXTURE": linker},
                capture_output=True, text=True, timeout=5, check=False,
            )

    def test_reads_complete_tool_output_and_accepts_expected_abi(self):
        result = self._verify()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Verified Android executable: ffmpeg", result.stdout)
        self.assertIn("Verified Android executable: ffprobe", result.stdout)

    def test_wrong_abi_still_fails_closed(self):
        result = self._verify(machine="AArch64")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Unexpected Android executable ABI", result.stderr)

    def test_wrong_interpreter_still_fails_closed(self):
        result = self._verify(linker="/system/bin/linker64_wrong")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Unexpected Android interpreter", result.stderr)
