"""Bounds and fail-closed behavior before a device-native acceptance run."""
from __future__ import annotations

import os
import threading
import wave

import pytest

from app import android_piper_backend as backend


@pytest.fixture
def voice(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "_provider", None)
    model = tmp_path / "voice.onnx"
    config = tmp_path / "voice.onnx.json"
    model.write_bytes(b"fixture")
    config.write_text("{}")
    return str(model), tmp_path / "test.wav"


def test_missing_provider_fails_without_audio(voice):
    model, output = voice
    assert not backend.available()
    with pytest.raises(RuntimeError, match="unavailable"):
        backend.render("Hallo.", model, output)
    assert not output.exists()


def test_native_provider_writes_private_wav(voice):
    model, output = voice
    samples = b"\x00\x01" * 250
    def synth(text, model_path, config, emit, stopped):
        assert text == "Grüße.".encode()
        assert str(model_path) == model
        assert config.name == "voice.onnx.json"
        return not stopped() and emit(22050, samples)
    backend.register_provider(synth)
    backend.render("Grüße.", model, output)
    if os.name != "nt":
        assert output.stat().st_mode & 0o777 == 0o600
    with wave.open(str(output), "rb") as wav:
        assert wav.getframerate() == 22050
        assert wav.readframes(250) == samples


def test_rejected_native_output_cannot_be_published(voice):
    model, output = voice
    def synth(text, model_path, config, emit, stopped):
        assert emit(22050, b"\x00\x01")
        assert not emit(44100, b"\x00\x01")
        return True
    backend.register_provider(synth)
    with pytest.raises(RuntimeError, match="failed to render"):
        backend.render("Hallo.", model, output)
    assert not output.exists()


def test_cancel_after_native_chunk_removes_partial_output(voice):
    model, output = voice
    cancel = threading.Event()
    def synth(text, model_path, config, emit, stopped):
        assert emit(22050, b"\x00\x01")
        cancel.set()
        assert stopped() and not emit(22050, b"\x00\x01")
        return False
    backend.register_provider(synth)
    with pytest.raises(RuntimeError, match="cancelled"):
        backend.render("Hallo.", model, output, cancel_event=cancel)
    assert not output.exists()


def test_existing_path_is_not_overwritten(voice):
    model, output = voice
    output.write_bytes(b"first")
    backend.register_provider(lambda *_: False)
    with pytest.raises(FileExistsError):
        backend.render("Hallo.", model, output)
    assert output.read_bytes() == b"first"
