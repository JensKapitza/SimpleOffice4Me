"""Bounds and fail-closed behavior before a device-native acceptance run."""
from __future__ import annotations

import os
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from app import android_piper_backend as backend


class AndroidPiperBackendTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        for attribute in ("_provider", "_accepts_model"):
            replacement = patch.object(backend, attribute, None)
            replacement.start()
            self.addCleanup(replacement.stop)
        directory = Path(temporary.name)
        model = directory / "voice.onnx"
        model.write_bytes(b"fixture")
        (directory / "voice.onnx.json").write_text("{}", encoding="utf-8")
        self.model = str(model)
        self.output = directory / "test.wav"

    def test_missing_provider_fails_without_audio(self):
        model, output = self.model, self.output
        self.assertFalse(backend.available())
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            backend.render("Hallo.", model, output)
        self.assertFalse(output.exists())


    def test_native_provider_writes_private_wav(self):
        model, output = self.model, self.output
        samples = b"\x00\x01" * 250

        def synth(text, model_path, config, emit, stopped):
            self.assertEqual(text, "Grüße.".encode())
            self.assertEqual(str(model_path), model)
            self.assertEqual(config.name, "voice.onnx.json")
            return not stopped() and emit(22050, samples)

        backend.register_provider(synth)
        backend.render("Grüße.", model, output)
        if os.name != "nt":
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        with wave.open(str(output), "rb") as wav:
            self.assertEqual(wav.getframerate(), 22050)
            self.assertEqual(wav.readframes(250), samples)


    def test_rejected_native_output_cannot_be_published(self):
        model, output = self.model, self.output

        def synth(text, model_path, config, emit, stopped):
            self.assertTrue(emit(22050, b"\x00\x01"))
            self.assertFalse(emit(44100, b"\x00\x01"))
            return True

        backend.register_provider(synth)
        with self.assertRaisesRegex(RuntimeError, "failed to render"):
            backend.render("Hallo.", model, output)
        self.assertFalse(output.exists())


    def test_cancel_after_native_chunk_removes_partial_output(self):
        model, output = self.model, self.output
        cancel = threading.Event()

        def synth(text, model_path, config, emit, stopped):
            self.assertTrue(emit(22050, b"\x00\x01"))
            cancel.set()
            self.assertTrue(stopped())
            self.assertFalse(emit(22050, b"\x00\x01"))
            return False

        backend.register_provider(synth)
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            backend.render("Hallo.", model, output, cancel_event=cancel)
        self.assertFalse(output.exists())


    def test_existing_path_is_not_overwritten(self):
        model, output = self.model, self.output
        output.write_bytes(b"first")
        backend.register_provider(lambda *_: False)
        with self.assertRaises(FileExistsError):
            backend.render("Hallo.", model, output)
        self.assertEqual(output.read_bytes(), b"first")
