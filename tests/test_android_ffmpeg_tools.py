"""Fixed APK FFmpeg tool paths, no writable-runtime or symlink fallback."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import android_ffmpeg_tools
from app.audio_dependencies import audio_dependencies
from app.component_runtime import resolve_command


@unittest.skipIf(os.name == "nt", "POSIX APK executable semantics")
class AndroidFfmpegToolsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.addCleanup(android_ffmpeg_tools.register_apk_directory, "")
        self.root = Path(temporary.name)
        self.native = self.root / "native"
        self.native.mkdir()
        android_ffmpeg_tools.register_apk_directory(str(self.native))
        self.environment = patch.dict(os.environ, {"SIMPLEOFFICE_ANDROID": "1"})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_only_fixed_executable_elfs_in_package_directory_are_selected(self):
        for name in ("ffmpeg", "ffprobe"):
            binary = self.native / f"lib{name}_tool.so"
            binary.write_bytes(b"\x7fELFfixture")
            binary.chmod(0o755)
            self.assertEqual(str(binary), resolve_command(name, self.root))
        self.assertIsNone(resolve_command("ffplay", self.root))

    def test_apk_ffmpeg_does_not_claim_desktop_audio_streaming(self):
        binary = self.native / "libffmpeg_tool.so"
        binary.write_bytes(b"\x7fELFfixture")
        binary.chmod(0o755)
        self.assertEqual(str(binary), resolve_command("ffmpeg", self.root))
        for service in ("sender", "receiver", "output"):
            row = next(item for item in audio_dependencies(service, {}, self.root)
                       if item["programs"] == ["ffmpeg"])
            self.assertFalse(row["available"])

    def test_missing_unsafe_and_unexecutable_files_do_not_use_host_or_managed_path(self):
        binary = self.native / "libffmpeg_tool.so"
        outside = self.root / "outside"
        outside.write_bytes(b"\x7fELFfixture")
        outside.chmod(0o755)
        with patch("app.component_runtime.shutil.which", return_value=str(outside)) as host:
            self.assertIsNone(resolve_command("ffmpeg", self.root))
            binary.symlink_to(outside)
            self.assertIsNone(resolve_command("ffmpeg", self.root))
            binary.unlink()
            binary.write_bytes(b"\x7fELFfixture")
            binary.chmod(0o600)
            self.assertIsNone(resolve_command("ffmpeg", self.root))
            binary.write_text("#!/bin/sh\n", encoding="utf-8")
            binary.chmod(0o755)
            self.assertIsNone(resolve_command("ffmpeg", self.root))
            host.assert_not_called()
