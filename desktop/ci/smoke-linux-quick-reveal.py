"""Packaged Linux Quick Search -> Electron IPC -> real Thunar smoke (disposable runner)."""
from __future__ import annotations

import base64
import errno
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

MARKER = "QuickRevealNativeSynthetic.txt"
PAYLOAD = "QuickRevealNativeSynthetic plain text"
FILE_MANAGER = "org.freedesktop.FileManager1"


def wait_until(check, message, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = check()
        if result:
            return result
        time.sleep(0.2)
    raise RuntimeError(message)


def setup_environment(root):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("SIMPLEOFFICE_", "ELECTRON_", "PYTHON", "APPIMAGE", "APPDIR"))}
    for path in (root / "home", root / "config", root / "data", root / "cache",
                 root / "profile", root / "home/Documents"):
        path.mkdir()
    (root / "config/user-dirs.dirs").write_text('XDG_DOCUMENTS_DIR="$HOME/Documents"\n', encoding="utf-8")
    env.update(HOME=str(root / "home"), XDG_CONFIG_HOME=str(root / "config"),
               XDG_DATA_HOME=str(root / "data"), XDG_CACHE_HOME=str(root / "cache"),
               SIMPLEOFFICE_ERROR_REPORTING="0", SIMPLEOFFICE_LOG_STDERR_ONLY="1")
    return env


def establish_login(page, origin):
    from playwright.sync_api import expect

    password = secrets.token_urlsafe(24) + "9a!"
    page.goto(origin + "/auth/register", wait_until="domcontentloaded")
    page.locator("#username").fill("quick-reveal-smoke")
    page.locator("#password").fill(password)
    page.locator("form").filter(has=page.locator("#password")).locator("[type=submit]").click()
    page.goto(origin + "/documents/", wait_until="domcontentloaded")
    if urlsplit(page.url).path == "/auth/login":
        page.locator("#username").fill("quick-reveal-smoke")
        page.locator("#password").fill(password)
        page.locator("form").filter(has=page.locator("#password")).locator("[type=submit]").click()
    page.goto(origin + "/documents/", wait_until="domcontentloaded")
    expect(page).to_have_url(re.compile(r"/documents/?$"))


def create_original(page):
    stored = page.evaluate("""async ({name, data}) => {
      const field = document.querySelector('#document-upload-form [name="_csrf_token"]')
        || document.querySelector('input[name="_csrf_token"]');
      const body = new FormData();
      body.set('files', new File([data], name, {type: 'text/plain'}));
      body.set('batch_upload', '1');
      body.set('relative_paths', JSON.stringify(['fixture/nested/' + name]));
      if (field) body.set('_csrf_token', field.value);
      const response = await fetch('/documents/upload', {method: 'POST', body});
      return response.ok && (await response.json()).stored === 1;
    }""", {"name": MARKER, "data": PAYLOAD})
    if not stored:
        raise RuntimeError("The packaged backend did not save the synthetic original")


def verify_reveal(page, origin, document_home, bus_log):
    from playwright.sync_api import expect

    establish_login(page, origin)
    create_original(page)
    candidates = [p for p in document_home.rglob(MARKER) if p.is_file()]
    if len(candidates) != 1 or candidates[0].read_text() != PAYLOAD:
        raise RuntimeError("Synthetic original not found in isolated document root")
    expected = candidates[0].as_uri()
    page.goto(origin + "/documents/quick-search", wait_until="domcontentloaded")
    page.locator("#quick-search-query").fill("QuickRevealNativeSynthetic")
    page.locator("[data-quick-preview-open]").first.click()
    button = page.get_by_role("button", name=re.compile("Im Dateimanager anzeigen|Show in file manager"))
    expect(button).to_be_visible(timeout=15_000)
    button.click()
    wait_until(lambda: expected in bus_log.read_text(errors="replace"),
               "No exact original URI seen on real FileManager1 ShowItems")
    wait_until(lambda: subprocess.run(["xdotool", "search", "--onlyvisible", "--class", "thunar"],
                                      capture_output=True, check=False).returncode == 0,
               "Thunar did not open a window")
    print("simpleoffice_linux_quick_search_native_reveal=pass", flush=True)


def verify_local_ocr(page, origin, root, document_home):
    # Explicitly provisioned host OCR tools, real packaged backend, two
    # unrelated pixel-only words; neither word is in the original filenames.
    from linux_ocr_fixture import OCR_NAME, OCR_WORD, PHOTO_NAME, PHOTO_WORD, photo_fixture, raster_fixture

    # The renderer and OCR language list must be callable inside the
    # packaged process, not merely present on the runner before launch.
    from playwright.sync_api import expect

    page.goto(origin + "/setup/optional#document-runtime-check", wait_until="domcontentloaded")
    card = page.locator("#document-runtime-check")
    expect(card).to_be_visible()
    for tool in ("tesseract", "pdftoppm"):
        expect(card.locator(f'[data-document-check="{tool}"]')).to_have_attribute("data-state", "detected")
    with page.expect_navigation(wait_until="domcontentloaded"):
        card.locator("form button").click()
    for tool in ("tesseract", "pdftoppm"):
        expect(card.locator(f'[data-document-check="{tool}"]')).to_have_attribute("data-state", "checked")
    for language in ("deu", "eng"):
        expect(card.locator(f'[data-document-check="{language}"]')).to_have_attribute("data-state", "present")
    expect(card.locator('[data-document-check="import"]')).to_have_attribute("data-state", "not_tested")
    print("simpleoffice_linux_appimage_ocr_tools_and_languages=pass", flush=True)

    def verify(name, word, payload, photo=False):
        page.goto(origin + ("/documents/images" if photo else "/documents/"), wait_until="domcontentloaded")
        result = page.evaluate("""
          async ({name, encoded, photo}) => {
            const field = document.querySelector('#document-upload-form [name="_csrf_token"]')
              || document.querySelector('input[name="_csrf_token"]');
            const bytes = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
            const body = new FormData();
            body.set(photo ? 'file' : 'files', new File([bytes], name, {type: photo ? 'image/png' : 'application/pdf'}));
            body.set(photo ? 'run_ocr' : 'batch_upload', '1');
            if (field) body.set('_csrf_token', field.value);
            const response = await fetch(photo ? '/documents/photos/upload' : '/documents/upload', {method: 'POST', body});
            if (!response.ok) return null;
            const data = await response.json();
            return photo ? (data.document_id ? {id: data.document_id} : null)
                         : (data.stored === 1 ? {id: ''} : null);
          }
        """, {"name": name, "encoded": base64.b64encode(payload).decode("ascii"), "photo": photo})
        if result is None:
            raise RuntimeError("The packaged backend did not save the synthetic OCR original")
        candidates = [p for p in document_home.rglob(name) if p.is_file()]
        if len(candidates) != 1 or candidates[0].read_bytes() != payload:
            raise RuntimeError("The packaged backend changed or duplicated an OCR original")

        def recognized():
            return page.evaluate("""
              async ({name, word, expected}) => {
                const response = await fetch('/documents/quick-search/api?q=' + encodeURIComponent(word) + '&type=document');
                if (!response.ok) return false;
                const hits = (await response.json()).matches || [];
                return hits.length === 1 && String(hits[0].label).split("/").pop() === name &&
                       Boolean(hits[0].ref) && (!expected || hits[0].ref === expected);
              }
            """, {"name": name, "word": word, "expected": result.get("id", "")})

        wait_until(recognized, "Pixel-only word was not recognized for the expected document", seconds=90)
        if candidates[0].read_bytes() != payload:
            raise RuntimeError("OCR changed the original file")

    verify(PHOTO_NAME, PHOTO_WORD, photo_fixture(root), photo=True)
    print("simpleoffice_linux_appimage_photo_ocr_search=pass", flush=True)
    verify(OCR_NAME, OCR_WORD, raster_fixture(root))
    print("simpleoffice_linux_appimage_raster_ocr_search=pass", flush=True)


def open_renderer(playwright, profile, process):
    def port():
        if process.poll() is not None:
            raise RuntimeError(f"Packaged Electron quit too early (exit {process.returncode})")
        port_file = profile / "DevToolsActivePort"
        return port_file.read_text().splitlines()[0] if port_file.exists() and port_file.stat().st_size else None
    renderer_port = wait_until(port, "No loopback renderer inspector")
    if not renderer_port.isdecimal():
        raise RuntimeError("Invalid inspector port")
    return playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{renderer_port}", timeout=15_000)


def backend_page(browser, process):
    session = browser.new_browser_cdp_session()
    try:
        def find():
            if process.poll() is not None:
                raise RuntimeError(f"Packaged Electron quit during backend startup (exit {process.returncode})")
            # A real CDP call pumps target/navigation events in the synchronous
            # client; time.sleep followed only by cached page.url does not.
            listed = session.send("Target.getTargets")["targetInfos"]
            candidates = {target["url"] for target in listed if target.get("type") == "page"}
            for context in browser.contexts:
                for page in context.pages:
                    url = urlsplit(page.url)
                    if page.url in candidates and url.scheme == "http" and url.hostname == "127.0.0.1" and url.port:
                        return page, f"http://127.0.0.1:{url.port}"
            return None
        return wait_until(find, "Packaged backend did not reach a loopback page", seconds=90)
    finally:
        session.detach()


def stop_process(process):
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(5)


def launch_desktop(binary, profile, root, env, output, isolated_fallback=False):
    flags = ["--disable-dev-shm-usage", "--remote-debugging-address=127.0.0.1",
             "--remote-debugging-port=0", "--user-data-dir=" + str(profile)]
    if isolated_fallback:
        # Only the disposable hosted VM, never the packaged app or a user's machine.
        flags.append("--no-sandbox")
    return subprocess.Popen([str(binary), *flags], cwd=root, env=env,
                            stdout=output, stderr=subprocess.STDOUT, start_new_session=True)


def startup_failure_kind(path):
    log = path.read_text(errors="replace")[-16384:]
    if re.search(r"No usable sandbox|Failed to move to new namespace|SUID sandbox helper binary", log, re.I):
        return "runner-sandbox"
    if re.search(r"error while loading shared libraries", log, re.I):
        library = re.search(r"loading shared libraries: (lib[\w.+-]+\.so[\w.+-]*)", log)
        return "shared-library:" + (library.group(1) if library else "unknown")
    if re.search(
        r"Python backend start failed|Python-Backend antwortet nicht|"
        r"Python-Backend wurde nicht innerhalb des Startlimits bereit", log, re.I,
    ):
        return "backend-start"
    if "Traceback (most recent call last)" in log:
        return "backend-traceback"
    if re.search(r"Missing X server|failed to initialize.*platform", log, re.I):
        return "runner-display"
    return "unclassified"


def verify_piper_first_start(page, origin, document_home):
    """Actual packaged startup installs its own engine; voice is an explicit action."""
    from playwright.sync_api import expect
    import io
    import wave

    page.goto(origin + "/setup/optional#piper-engine", wait_until="domcontentloaded")
    expect(page.locator("#desktop-piper-first-start")).to_be_visible()

    def job_ready(feature):
        def probe():
            state = page.evaluate("""async feature => {
              const response = await fetch('/setup/optional/progress');
              return response.ok ? (await response.json())[feature] : null;
            }""", feature)
            if state in ("failed", "cancelled"):
                raise RuntimeError(f"Packaged Piper setup failed: {feature}")
            if state == "ready":
                return True
            time.sleep(1)
            return False
        return probe

    wait_until(job_ready("piper-engine"), "First-start Piper engine never became ready", seconds=420)
    wrappers = list(document_home.rglob(".simpleoffice-meta/components/bin/piper"))
    if len(wrappers) != 1 or not wrappers[0].is_file():
        raise RuntimeError("Managed Piper wrapper was not published in the persistent profile")
    print("simpleoffice_linux_appimage_piper_first_start=pass", flush=True)

    page.reload(wait_until="domcontentloaded")
    download = page.locator('#voice-package button[name="feature"][value="voice-package"]')
    expect(download).to_be_visible()
    with page.expect_navigation(wait_until="domcontentloaded"):
        download.click()
    wait_until(job_ready("voice-package"), "Explicit verified German voice did not become ready", seconds=180)
    page.reload(wait_until="domcontentloaded")
    activate = page.locator("#kids-voice form button[type=submit]")
    expect(activate).to_be_visible()
    csrf = page.locator('#kids-voice form input[name="_csrf_token"]').input_value()
    with page.expect_navigation(wait_until="domcontentloaded"):
        activate.click()
    result = page.evaluate("""async ({csrf}) => {
      const response = await fetch('/kids/lernen/sprache', {
        method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
        body: JSON.stringify({text: 'Gehe nach oben, dann nach links.', lang: 'de-DE', purpose: 'instructions'})
      });
      if (!response.ok) return {status: response.status};
      const bytes = new Uint8Array(await response.arrayBuffer());
      let data = '';
      for (let offset=0; offset<bytes.length; offset+=8192)
        data += String.fromCharCode(...bytes.slice(offset, offset+8192));
      return {status: response.status, type: response.headers.get('Content-Type'),
              cache: response.headers.get('Cache-Control'), wav: btoa(data)};
    }""", {"csrf": csrf})
    if result.get("status") != 200 or "audio/wav" not in (result.get("type") or "") or "no-store" not in (result.get("cache") or ""):
        raise RuntimeError("Packaged Piper did not return private dynamic German speech")
    with wave.open(io.BytesIO(base64.b64decode(result["wav"])), "rb") as audio:
        if audio.getnframes() <= 0 or not any(audio.readframes(audio.getnframes())):
            raise RuntimeError("Packaged Piper WAV has no speech samples")
    print("simpleoffice_linux_appimage_piper_german_wav=pass", flush=True)
    return wrappers[0]


def configure_packaged_input(binary, env, *, appimage=False):
    """Distinguish a real AppImage artifact from an unpacked Electron folder."""
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise RuntimeError("Expected an executable packaged input")
    if appimage:
        if binary.name != "SimpleOffice4Me-Linux-x86_64.AppImage":
            raise RuntimeError("Expected the exact installable AppImage")
        # CI deliberately uses the AppImage runtime's extract-and-run mode;
        # this still launches the real distributable bytes, not linux-unpacked.
        env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
        return "appimage-extract-and-run"
    if not (binary.parent / "resources/app.asar").is_file():
        raise RuntimeError("Expected the packaged Electron binary")
    return "linux-unpacked"


def cleanup_workspace(workspace):
    # A private bus service or renderer can finish its final write just as
    # dbus-run-session exits. Retry only ENOTEMPTY, never hide other failures.
    for attempt in range(5):
        try:
            workspace.cleanup()
            return
        except OSError as exc:
            if exc.errno != errno.ENOTEMPTY or attempt == 4:
                raise
            time.sleep(0.2)


def run_isolated_session(binary, *, appimage=False, ocr=False, piper=False):
    # Own the temporary profile outside the bus. Its activated services must
    # lose their private bus before we remove the directories they can use.
    workspace = tempfile.TemporaryDirectory(prefix="simpleoffice-native-reveal-")
    try:
        command = ["dbus-run-session", "--", sys.executable, str(Path(__file__).resolve()),
                   "--session-root", workspace.name]
        if appimage:
            command.append("--appimage")
        if ocr:
            command.append("--ocr")
        if piper:
            command.append("--piper")
        command.append(str(binary))
        subprocess.run(command, check=True)
    finally:
        cleanup_workspace(workspace)
    print("simpleoffice_linux_smoke_workspace_cleanup=pass", flush=True)


def main(binary, root, *, appimage=False, ocr=False, piper=False):
    if sys.platform != "linux" or os.getenv("GITHUB_ACTIONS") != "true" or not os.getenv("DISPLAY"):
        raise RuntimeError("Only for an isolated Linux GitHub Actions display")
    if (ocr or piper) and not appimage:
        raise RuntimeError("OCR/Piper acceptance requires the exact AppImage artifact")
    commands = ("thunar", "dbus-monitor", "xdotool") + (("pdftoppm", "pdftotext", "tesseract") if ocr else ())
    for command in commands:
        if not shutil.which(command):
            raise RuntimeError(f"Missing runner dependency: {command}")
    # Browser tooling is required for the actual packaged smoke, not for
    # importing the standard-library startup diagnosis in ordinary test jobs.
    from playwright.sync_api import sync_playwright

    env = setup_environment(root)
    collision_marker = root / "unrelated-piper-ran"
    if piper:
        fixture_bin = root / "unrelated-bin"
        fixture_bin.mkdir()
        unrelated = fixture_bin / "piper"
        unrelated.write_text('#!/bin/sh\nprintf "unexpected host program\n" > "$SO_PIPER_COLLISION_MARKER"\nexit 69\n',
                             encoding="utf-8")
        unrelated.chmod(0o700)
        env["PATH"] = str(fixture_bin) + os.pathsep + env.get("PATH", "")
        env["SO_PIPER_COLLISION_MARKER"] = str(collision_marker)
        if shutil.which("piper", path=env["PATH"]) != str(unrelated):
            raise RuntimeError("The synthetic host Piper collision is not first on PATH")
    input_kind = configure_packaged_input(binary, env, appimage=appimage)
    print("packaged_electron_input=" + input_kind, flush=True)
    bus_log = root / "file-manager.log"
    with bus_log.open("w") as bus_output, (root / "electron.log").open("w") as electron_output:
        manager = subprocess.Popen(["thunar", "--daemon"], env=env, start_new_session=True)
        monitor = app = None
        piper_wrapper = None
        try:
            monitor = subprocess.Popen(["stdbuf", "-oL", "dbus-monitor", "--session",
                f"type='method_call',interface='{FILE_MANAGER}',member='ShowItems'"],
                stdout=bus_output, stderr=subprocess.STDOUT, env=env, start_new_session=True)
            app = launch_desktop(binary, root / "profile", root, env, electron_output)
            with sync_playwright() as playwright:
                try:
                    browser = open_renderer(playwright, root / "profile", app)
                except RuntimeError:
                    kind = startup_failure_kind(root / "electron.log")
                    print("packaged_electron_startup_kind=" + kind, flush=True)
                    if (app.poll() is None or kind != "runner-sandbox"
                            or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"):
                        raise
                    fallback = root / "profile-fallback"
                    fallback.mkdir()
                    print("Retrying once in the disposable VM after a platform sandbox error.", flush=True)
                    app = launch_desktop(binary, fallback, root, env, electron_output, isolated_fallback=True)
                    browser = open_renderer(playwright, fallback, app)
                page, origin = backend_page(browser, app)
                verify_reveal(page, origin, root / "home/Documents", bus_log)
                if appimage:
                    print("simpleoffice_linux_appimage_import_reveal=pass", flush=True)
                if ocr:
                    verify_local_ocr(page, origin, root, root / "home/Documents")
                if piper:
                    piper_wrapper = verify_piper_first_start(page, origin, root / "home/Documents")
        except Exception:
            print("packaged_electron_failure_kind=" + startup_failure_kind(root / "electron.log"), flush=True)
            print("FileManager1 calls recorded:", bus_log.read_text(errors="replace").count("member=ShowItems"),
                  flush=True)
            raise
        finally:
            for process in (app, monitor, manager):
                if process is not None:
                    stop_process(process)
    if piper_wrapper is not None:
        subprocess.run([str(piper_wrapper), "--help"], env=env, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=True, timeout=30)
        print("simpleoffice_linux_appimage_piper_after_exit=pass", flush=True)
        if collision_marker.exists():
            raise RuntimeError("Unrelated host Piper executable was invoked")
        print("simpleoffice_linux_appimage_piper_name_collision=pass", flush=True)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--appimage", action="store_true")
    parser.add_argument("--ocr", action="store_true")
    parser.add_argument("--piper", action="store_true")
    parser.add_argument("--session-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("binary", type=Path)
    arguments = parser.parse_args()
    if sys.platform != "linux" or os.getenv("GITHUB_ACTIONS") != "true" or not os.getenv("DISPLAY"):
        raise RuntimeError("Only for an isolated Linux GitHub Actions display")
    binary = arguments.binary.resolve(strict=True)
    if arguments.session_root is None:
        run_isolated_session(binary, appimage=arguments.appimage, ocr=arguments.ocr, piper=arguments.piper)
    else:
        root = arguments.session_root.resolve(strict=True)
        if not os.getenv("DBUS_SESSION_BUS_ADDRESS") or not root.is_dir() or any(root.iterdir()):
            raise RuntimeError("Expected an empty private workspace in the private bus session")
        main(binary, root, appimage=arguments.appimage, ocr=arguments.ocr, piper=arguments.piper)
