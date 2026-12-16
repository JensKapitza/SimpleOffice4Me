"""Run the production loader and native speech provider inside a test-only APK."""
import hashlib
import json
from pathlib import Path
import threading
import wave

from app import android_piper_backend as backend
from app.android_piper_loader import register_apk_provider
from app.kids_piper_assets import installed_model


def accept(directory):
    root = Path(directory)
    assert not backend.available(), "Provider was active before bootstrap"
    assert register_apk_provider(root, required=True), "Provider registration did not succeed"
    assert backend.available(), "Provider not active after registration"
    model = installed_model(root)
    assert model, "The installed voice or its configuration did not match the pinned digest"
    config = json.loads(Path(str(model) + ".json").read_text(encoding="utf-8"))
    rate = config["audio"]["sample_rate"]
    assert type(rate) is int and 8_000 <= rate <= 48_000, "Unusable sample rate in verified voice config"

    hashes = []
    for index, text in enumerate(("Das ist ein Test.", "Piper spricht ohne Internet.")):
        target = root / f"native-piper-{index}.wav"
        backend.render(text, model, target)
        with wave.open(str(target), "rb") as pcm:
            fmt = (pcm.getnchannels(), pcm.getsampwidth(), pcm.getframerate())
            assert fmt == (1, 2, rate), f"WAV {index + 1} format {fmt} does not match verified voice rate {rate}"
            frames = pcm.readframes(pcm.getnframes())
            assert len(frames) >= rate, f"WAV {index + 1} shorter than 0.5 s ({len(frames)} PCM bytes)"
            audible = sum(abs(int.from_bytes(frames[i:i + 2], "little", signed=True)) > 64
                          for i in range(0, len(frames), 2))
            assert audible >= 1000, f"WAV {index + 1} had only {audible} non-silent samples"
            hashes.append(hashlib.sha256(frames).digest())
    assert hashes[0] != hashes[1], "Distinct test sentences returned identical PCM"

    cancelled = threading.Event()
    cancelled.set()
    m = root / "cancelled.wav"
    try:
        backend.render("Dieser Text wird nicht gesprochen.", model, m, cancel_event=cancelled)
    except RuntimeError:
        assert not m.exists(), "Cancelled test left a WAV file"
    else:
        raise AssertionError("Cancellation must not yield a playable WAV")
