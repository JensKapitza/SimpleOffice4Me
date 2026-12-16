"""Run in the ordinary APK process on a disposable Android instance only."""
import json
import os
from pathlib import Path
import tempfile
import wave

from app import android_piper_backend, android_piper_loader, kids_piper_assets, optional_local_setup
from app.audio_output_engine import render_tts

root = Path(os.environ["SIMPLEOFFICE_DOCUMENT_ROOT"])
if not android_piper_backend.available():
    # Diagnose the absent production registration without allowing this test
    # to pass after any second or test-only attempt.
    android_piper_loader.register_apk_provider(root, required=True)
    raise AssertionError("Native Piper only registered on retry after ordinary app startup")
fixture_dir = kids_piper_assets._voice_dir(root)
fixture_dir.mkdir(parents=True, exist_ok=True)
assert not any(fixture_dir.iterdir()), "Expected a new disposable app profile"


def verify_installed_apk():
    assert optional_local_setup.piper_engine_available(root), "Setup does not report the native engine"
    assert optional_local_setup.reader_choice_available(root), "Reader does not offer the verified voice"
    model = kids_piper_assets.installed_model(root)
    assert model and android_piper_backend.supports_model(model), "Provider rejected the installed voice"
    config = json.loads(Path(str(model) + ".json").read_text(encoding="utf-8"))
    rate = config["audio"]["sample_rate"]
    assert type(rate) is int and 8_000 <= rate <= 48_000, "Unusable sample rate in verified voice config"
    with tempfile.TemporaryDirectory(dir=root) as work:
        outputs = []
        for text in ("So klingt Piper ohne Internet.", "Piper liest auch diesen zweiten Satz."):
            output = render_tts(text, "de-DE", work, model=model, document_root=root)
            with wave.open(str(output), "rb") as wav:
                fmt = (wav.getnchannels(), wav.getsampwidth(), wav.getframerate())
                assert fmt == (1, 2, rate), f"WAV format {fmt} does not match verified voice rate {rate}"
                frames = wav.readframes(wav.getnframes())
                assert len(frames) >= rate, f"WAV shorter than 0.5 s ({len(frames)} PCM bytes)"
                audible = sum(abs(int.from_bytes(frames[i:i + 2], "little", signed=True)) > 64
                              for i in range(0, len(frames), 2))
                assert audible >= 1000 and len(set(frames)) >= 40, "WAV lacks enough non-silent PCM"
                outputs.append(frames)
        assert outputs[0] != outputs[1], "Distinct test sentences returned identical PCM"
