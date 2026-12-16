"""Local audio renderer for SimpleOffice output nodes.

TTS uses the installed Piper CLI on desktop and a native in-process provider
inside a supported Android APK. Common notification sounds are generated as WAV.
"""
from __future__ import annotations

import hashlib
import math
import os
import shutil
import struct
import sys
import subprocess
import wave
import tempfile
import time
from pathlib import Path
from contextlib import contextmanager
from typing import Iterable

from . import android_piper_backend
from .component_runtime import resolve_command

SAMPLE_RATE = 48_000


def _stored_piper_model(document_root: object) -> str:
    """Read the persisted Piper model path; empty means not configured."""
    if document_root is None:
        return ""
    try:
        from .settings_store import SettingsStore

        model = SettingsStore(document_root).settings()["media"].get("piper_model", "")
        return model if isinstance(model, str) else ""
    except (OSError, ValueError):
        return ""


def _cache_key(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


def _tone_samples(sequence: Iterable[tuple[float, float, float]]) -> list[int]:
    samples: list[int] = []
    amplitude = 0.38 * 32767
    for frequency, duration, gain in sequence:
        count = max(1, int(SAMPLE_RATE * duration))
        for index in range(count):
            if frequency <= 0:
                samples.append(0)
                continue
            fade = min(1.0, index / 400, (count - index) / 400)
            value = amplitude * gain * fade * math.sin(2 * math.pi * frequency * index / SAMPLE_RATE)
            samples.append(int(max(-32767, min(32767, value))))
    return samples


def _preset_sequence(name: str) -> list[tuple[float, float, float]]:
    presets = {
        "gong": [(659.25, 0.35, 1.0), (0, 0.08, 0), (523.25, 0.75, 0.9)],
        "doorbell": [(784.0, 0.22, 1.0), (0, 0.12, 0), (659.25, 0.45, 0.9)],
        "alarm.fire": [(880.0, 0.25, 1.0), (660.0, 0.25, 1.0)] * 6,
        "alarm.warning": [(440.0, 0.45, 1.0), (0, 0.18, 0)] * 5,
        "baby.cry": [(520.0, 0.20, 0.55), (690.0, 0.25, 0.7), (570.0, 0.22, 0.6), (0, 0.15, 0)] * 3,
    }
    if name not in presets:
        raise ValueError("Unbekannter Audio-Preset")
    return presets[name]


def render_preset(name: str, cache_dir: str | Path) -> Path:
    root = Path(cache_dir)
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"preset-{_cache_key(name)}.wav"
    if target.exists():
        return target
    samples = _tone_samples(_preset_sequence(name))
    with wave.open(str(target), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(SAMPLE_RATE)
        output.writeframes(b"".join(struct.pack("<h", value) for value in samples))
    return target


def render_tts(text: str, voice: str, cache_dir: str | Path, *, model: str | None = None, document_root: object = None, cancel_event=None) -> Path:
    root = Path(cache_dir)
    root.mkdir(parents=True, exist_ok=True)
    selected_model = str(model or _stored_piper_model(document_root)).strip()
    if not selected_model:
        raise RuntimeError("Piper-Modell fehlt: Modellpfad in den Medien-Einstellungen hinterlegen")
    if hasattr(sys, "getandroidapilevel"):
        # Never try a downloaded Linux executable in the APK. Keep old CLI WAVs
        # out of the native provider's private cache namespace.
        if not android_piper_backend.available():
            raise RuntimeError("Piper-Engine ist nicht im Android-Paket verfügbar")
        target = root / f"tts-{_cache_key(text, voice, selected_model, 'android-piper-v1')}.wav"
        if target.exists():
            return target
        with tempfile.TemporaryDirectory(prefix="tts-render-", dir=root) as temporary:
            output = Path(temporary) / "speech.wav"
            android_piper_backend.render(text, selected_model, output, cancel_event=cancel_event)
            os.replace(output, target)
        return target

    piper = resolve_command("piper", document_root)
    if not piper:
        raise RuntimeError("Piper ist nicht installiert")
    target = root / f"tts-{_cache_key(text, voice, selected_model)}.wav"
    if target.exists():
        return target
    with tempfile.TemporaryDirectory(prefix="tts-render-", dir=root) as temporary:
        output = Path(temporary) / "speech.wav"
        # ONNX Runtime's 1DS provider reads the opt-out at startup. Scope it to Piper.
        process = subprocess.Popen([piper, "--model", selected_model, "--output_file", str(output)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={**os.environ, "ORT_DISABLE_TELEMETRY": "1"})
        deadline = time.monotonic() + 45
        input_data = text.encode("utf-8")
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("Spracherzeugung abgebrochen")
                if time.monotonic() >= deadline:
                    raise TimeoutError("Spracherzeugung dauert zu lange")
                try:
                    process.communicate(input=input_data, timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    input_data = None
            if process.returncode != 0:
                raise RuntimeError("Spracherzeugung fehlgeschlagen")
            if output.stat().st_size > 32 * 1024 * 1024:
                raise ValueError("Erzeugte Sprachdatei ist zu groß")
            with wave.open(str(output), "rb") as audio:
                if audio.getnframes() == 0:
                    raise ValueError("Sprachdatei ist leer")
            os.chmod(output, 0o600)
            os.replace(output, target)
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
    return target


@contextmanager
def attenuated_audio(path: str | Path, volume: int, *, cancel_event=None):
    """Apply per-output PCM gain without changing the source or system mixer."""
    if type(volume) is not int or not 0 <= volume <= 100:
        raise ValueError("Lautstärke muss zwischen 0 und 100 liegen")
    source = Path(path)
    if volume == 100:
        yield source
        return
    # Private directory also protects the WAV while wave.open creates its header.
    with tempfile.TemporaryDirectory(prefix="playback-", dir=source.parent) as temporary:
        target = Path(temporary) / "audio.wav"
        with wave.open(str(source), "rb") as incoming, wave.open(str(target), "wb") as outgoing:
            width = incoming.getsampwidth()
            channels = incoming.getnchannels()
            if width not in (1, 2, 3, 4) or incoming.getcomptype() != "NONE":
                raise ValueError("Lautstärkeanpassung benötigt PCM-WAV")
            remaining = incoming.getnframes() * channels * width
            if remaining > 32 * 1024 * 1024:
                raise ValueError("Audiodatei ist zu groß")
            outgoing.setparams(incoming.getparams())
            while remaining:
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("Lautstärkeanpassung abgebrochen")
                data = incoming.readframes(min(4096, remaining // (channels * width)))
                if not data or len(data) % (channels * width):
                    raise ValueError("Audiodatei ist unvollständig")
                remaining -= len(data)
                scaled = bytearray(len(data))
                for offset in range(0, len(data), width):
                    sample = int.from_bytes(data[offset:offset + width], "little", signed=width > 1)
                    if width == 1:
                        sample -= 128
                    # Truncate toward zero symmetrically, including negative samples.
                    value = (abs(sample) * volume // 100) * (-1 if sample < 0 else 1)
                    if width == 1:
                        value += 128
                    scaled[offset:offset + width] = value.to_bytes(width, "little", signed=width > 1)
                outgoing.writeframesraw(scaled)
        os.chmod(target, 0o600)
        yield target


def playback_command(path: str | Path, device: str = "", document_root=None) -> list[str]:
    file_path = str(Path(path))
    if shutil.which("pw-play"):
        command = ["pw-play"]
        if device:
            command.extend(["--target", device])
        return command + [file_path]
    if shutil.which("aplay"):
        command = ["aplay", "-q"]
        if device:
            command.extend(["-D", device])
        return command + [file_path]
    ffplay = resolve_command("ffplay", document_root)
    if ffplay:
        if device and device != "default":
            raise RuntimeError("FFplay kann das gewählte Gerät nicht gezielt ansprechen; Systemstandard wählen oder einen gerätefähigen Player verwenden")
        return [ffplay, "-nodisp", "-autoexit", "-loglevel", "error", file_path]
    raise RuntimeError("Kein Audio-Player gefunden (pw-play, aplay oder ffplay)")


def play_file(path: str | Path, device: str = "") -> None:
    subprocess.run(playback_command(path, device), check=True, timeout=300)


def prune_tts_cache(cache_dir: str | Path, *, max_files=64, max_bytes=128 * 1024 * 1024):
    """Bound generated speech retention; never remove unrelated assets."""
    files = [path for path in Path(cache_dir).glob("tts-*.wav") if not path.is_symlink() and path.is_file()]
    files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    kept_bytes = 0
    for index, path in enumerate(files):
        size = path.stat().st_size
        if index >= max_files or kept_bytes + size > max_bytes:
            path.unlink()
        else:
            kept_bytes += size
