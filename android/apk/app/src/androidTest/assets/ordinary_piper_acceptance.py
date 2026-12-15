"""Run in the ordinary APK process on a disposable Android instance only."""
import os
from pathlib import Path
import tempfile
import wave

from app import android_piper_backend, kids_piper_assets, optional_local_setup
from app.audio_output_engine import render_tts

root = Path(os.environ["SIMPLEOFFICE_DOCUMENT_ROOT"])
assert android_piper_backend.available(), "Piper did not register in ordinary app startup"
fixture_dir = kids_piper_assets._voice_dir(root)
fixture_dir.mkdir(parents=True, exist_ok=True)
assert not any(fixture_dir.iterdir()), "Expected a new disposable app profile"


def verify_installed_apk():
    assert optional_local_setup.piper_engine_available(root)
    assert optional_local_setup.reader_choice_available(root)
    model = kids_piper_assets.installed_model(root)
    assert model and android_piper_backend.supports_model(model)
    with tempfile.TemporaryDirectory(dir=root) as work:
        outputs = []
        for text in ("So klingt Piper ohne Internet.", "Piper liest auch diesen zweiten Satz."):
            output = render_tts(text, "de-DE", work, model=model, document_root=root)
            with wave.open(str(output), "rb") as wav:
                assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 22050)
                frames = wav.readframes(wav.getnframes())
                assert len(frames) >= 22050 and len(set(frames)) >= 40
                outputs.append(frames)
        assert outputs[0] != outputs[1]
