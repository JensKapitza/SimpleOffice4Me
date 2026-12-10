"""Verify Quick Share media in the normal APK with synthetic PCM and real Android Files."""
from __future__ import annotations

import hashlib
import re
import subprocess
import tempfile
from pathlib import Path

from tools.android_folder_picker_acceptance import drawer_trigger, exact_text, safe_emulator
from tools.android_sms_download_acceptance import APP, system_save, wait_for

TARGET = "/sdcard/Download/bild.png"
DOWNLOAD_LABELS = {"downloads", "download"}


def feed_png(page, part):
    # Replace only the microphone source in the disposable WebView. Use the actual
    # renderer, codec, source verification, download click, native bridge and SAF.
    return bytes(page.evaluate("""async part => {
      const sender = new AudioContext({sampleRate: 48000});
      const canvas = document.createElement('canvas');
      canvas.width = canvas.height = 2;
      const paint = canvas.getContext('2d');
      paint.fillStyle = '#d20';
      paint.fillRect(0, 0, 2, 2);
      const bytes = Uint8Array.from(atob(canvas.toDataURL('image/png').split(',')[1]), c => c.charCodeAt(0));
      const codec = window.AcousticMediaCodec;
      const profile = codec.profile(sender.sampleRate, 'audible');
      const all = await codec.frames(bytes);
      if (all.length < 2) throw Error('fixture must contain multiple frames');
      const frames = part === 'first' ? all.slice(0, 1) : all.slice(1);
      const wave = sender.createBuffer(1, 24000 + frames.length * profile.packetSamples + 4096, sender.sampleRate);
      frames.forEach((frame, i) => wave.getChannelData(0).set(codec.wave(frame, profile),
        24000 + i * profile.packetSamples));
      const audioIn = sender.createMediaStreamDestination();
      const source = sender.createBufferSource();
      source.buffer = wave; source.connect(audioIn);
      source.onended = () => { sender.close().catch(() => {}); };
      Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
        configurable: true, value: async () => {
          await sender.resume(); source.start(); return audioIn.stream;
        }
      });
      window.__simpleofficeMediaFixture = audioIn.stream;
      return Array.from(bytes);
    }""", part))


def choose_downloads(device):
    save = device.wait_node(system_save, "Android Files save button")
    nodes = device.nodes()
    if not any(exact_text(n, DOWNLOAD_LABELS) for n in nodes):
        drawer = next((node for node in nodes if drawer_trigger(node)), None)
        if drawer is not None:
            device.click(drawer)
            device.click(device.wait_node(lambda node: exact_text(node, DOWNLOAD_LABELS), "Android Downloads"))
            save = device.wait_node(system_save, "Save in Android Downloads")
    return save


def saved_digest(device, expected_size):
    with tempfile.TemporaryDirectory(prefix="simpleoffice-media-bytes-") as tmp:
        target = Path(tmp) / "fixture.png"

        def finished():
            try:
                device.adb("shell", "test", "-s", TARGET)
                device.adb("pull", TARGET, str(target))
            except subprocess.CalledProcessError:
                return None
            if target.stat().st_size != expected_size:
                return None
            return hashlib.sha256(target.read_bytes()).digest()

        return wait_for(finished, "complete locally saved media bytes", 40)


def verify_media(page, device, origin, serial):
    from playwright.sync_api import expect

    if not safe_emulator(serial, device.adb("shell", "getprop", "ro.hardware").strip()):
        raise AssertionError("Acoustic media acceptance requires a newly provisioned emulator")
    device.adb("shell", "test", "!", "-e", TARGET)
    page.goto(origin + "/quick-share", wait_until="domcontentloaded")
    page.wait_for_function(
        "() => typeof window.SimpleOfficeAcousticMedia?.save === 'function' && "
        "typeof window.AcousticMediaCodec?.frames === 'function'"
    )
    panel = page.locator("[data-acoustic-media]")
    panel.locator("summary").click()
    panel.locator("[data-media-band]").select_option("audible")
    original = feed_png(page, "first")
    panel.locator("[data-media-receive]").click()
    page.wait_for_function("document.querySelector(\'[data-media-progress]\').value === 1")
    panel.locator("[data-media-stop]").click()
    expect(panel.locator("[data-media-resume]")).to_be_visible()
    expect(panel.locator("[data-media-save]")).to_be_hidden()
    if feed_png(page, "remaining") != original:
        raise AssertionError("Synthetic PNG changed between receive sessions")
    panel.locator("[data-media-resume]").click()
    expect(panel.locator("[data-media-status]")).to_contain_text(re.compile("Datei geprüft|File verified", re.I))
    page.wait_for_function("document.querySelector('[data-media-preview]').naturalWidth === 2")
    expect(panel.locator("[data-media-stop]")).to_be_disabled()
    if not page.evaluate("__simpleofficeMediaFixture.getTracks().every(t => t.readyState === 'ended')"):
        raise AssertionError("Receiver's microphone stream was not stopped")
    save = panel.locator("[data-media-save]")
    save.click()
    device.wait_node(system_save, "Android Files opened for a verified media file")
    device.adb("shell", "input", "keyevent", "KEYCODE_BACK")
    device.wait_node(lambda node: node.get("package") == APP, "return from canceled media picker")
    wait_for(lambda: "picker-canceled" in device.download_phases(), "Android save canceled", 15)
    device.adb("shell", "test", "!", "-e", TARGET)
    print("simpleoffice_android_acoustic_media_cancel=pass", flush=True)
    save.click()
    device.click(choose_downloads(device))
    if saved_digest(device, len(original)) != hashlib.sha256(original).digest():
        raise AssertionError("Android Files did not preserve the synthetic PNG bytes")
    print("simpleoffice_android_acoustic_media_save=pass", flush=True)
