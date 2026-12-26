"""Read-only document prerequisites and an explicit, bounded Linux CLI check.

Neither discovery nor the CLI check imports or recognizes a user's document.
Only the application's existing import/OCR workflows can prove those functions.
"""
from __future__ import annotations

import os
import shutil
from threading import BoundedSemaphore


_CHECK_SLOT = BoundedSemaphore(1)
_BAD = {"missing", "failed", "timeout"}


def supported(inventory: dict) -> bool:
    # Desktop/server Linux use the same host OCR commands. An APK uses its
    # native bridges and the existing Android OCR component card instead.
    return inventory.get("runtime") in {"linux", "docker"}


def _probe(executable: str, argument: str) -> tuple[str, bytes]:
    from .private_read_aloud import ReadAloudError
    from .reader_speech_text import bounded_tool_output

    env = {key: os.environ[key] for key in ("PATH", "TESSDATA_PREFIX") if key in os.environ}
    env.update(LANG="C.UTF-8", LC_ALL="C.UTF-8", OMP_THREAD_LIMIT="1")
    try:
        output = bounded_tool_output(
            [executable, argument], max_output=16_384, timeout=4,
            unavailable_code="failed", failure_code="failed", timeout_code="timeout",
            overflow_code="failed", env=env,
        )
        return "checked", output
    except ReadAloudError as exc:
        # Never publish raw diagnostics: they may contain host paths. A
        # nonzero exit is failed even when the tool prints a version/banner.
        return ("timeout" if exc.code == "timeout" else "failed"), b""


def _check_languages(executable: str) -> tuple[str, dict[str, str]]:
    unknown = {"deu": "unknown", "eng": "unknown"}
    status, output = _probe(executable, "--list-langs")
    if status != "checked":
        return status, unknown
    lines = output.decode("utf-8", errors="replace").splitlines()
    if not lines or not lines[0].startswith("List of available languages"):
        return "failed", unknown
    languages = {line.strip() for line in lines[1:]}
    return status, {language: "present" if language in languages else "missing" for language in unknown}


def document_runtime_status(inventory: dict, *, check: bool = False) -> dict | None:
    if not supported(inventory):
        return None
    rapid = next((item.get("status") for item in inventory.get("components", ())
                  if item.get("id") == "rapidocr-onnx"), None)
    rapid_detected = rapid == "installed"
    paths = {tool: shutil.which(tool) for tool in ("tesseract", "pdftoppm")}
    tools = {tool: "detected" if path else "missing" for tool, path in paths.items()}
    languages = {"deu": "unknown", "eng": "unknown"}
    busy = False
    if check:
        if not _CHECK_SLOT.acquire(blocking=False):
            busy = True
        else:
            try:
                if paths["tesseract"]:
                    tools["tesseract"], languages = _check_languages(paths["tesseract"])
                if paths["pdftoppm"]:
                    # Poppler often reports its version on stderr; successful
                    # exit, not the banner, is the evidence. No PDF is opened.
                    tools["pdftoppm"], _ = _probe(paths["pdftoppm"], "-v")
            finally:
                _CHECK_SLOT.release()
    photo = ("unavailable" if tools["tesseract"] in _BAD else
             "partial" if "missing" in languages.values() else "not_tested")
    tesseract_possible = tools["tesseract"] not in _BAD
    pdf = ("unavailable" if tools["pdftoppm"] in _BAD or
           not (rapid_detected or tesseract_possible) else
           "partial" if not rapid_detected and photo == "partial" else "not_tested")
    return {
        "tools": tools, "languages": languages, "rapidocr": "detected" if rapid_detected else "partial_component" if rapid == "partial" else "missing",
        "photo": photo, "scan_pdf": pdf, "import": "not_tested", "busy": busy,
    }
