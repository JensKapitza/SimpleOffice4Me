"""Run the production loader and native speech provider inside a test-only APK."""
import hashlib
from pathlib import Path
import threading
import wave

from app import android_piper_backend as backend
from app.android_piper_loader import register_apk_provider
from app.kids_piper_assets import installed_model


def accept(directory):
    root = Path(directory)
    assert not backend.available()
    assert register_apk_provider(root)
    assert backend.available()
    model = installed_model(root)
    assert model

    hashes = []
    for index, text in enumerate(("Das ist ein Test.", "Piper spricht ohne Internet.")):
        target = root / f"native-piper-{index}.wav"
        backend.render(text, model, target)
        with wave.open(str(target), "rb") as pcm:
            assert (pcm.getnchannels(), pcm.getsampwidth(), pcm.getframerate()) == (1, 2, 22_050)
            frames = pcm.readframes(pcm.getnframes())
            assert len(frames) >= 22_050
            assert sum(abs(int.from_bytes(frames[i:i + 2], "little", signed=True)) > 64
                       for i in range(0, len(frames), 2)) >= 1000
            hashes.append(hashlib.sha256(frames).digest())
    assert hashes[0] != hashes[1]

    cancelled = threading.Event()
    cancelled.set()
    m = root / "cancelled.wav"
    try:
        backend.render("Dieser Text wird nicht gesprochen.", model, m, cancel_event=cancelled)
    except RuntimeError:
        assert not m.exists()
    else:
        raise AssertionError("Cancellation must not yield a playable WAV")
