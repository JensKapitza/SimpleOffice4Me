"""Save a confirmed private finance scan profile."""
from __future__ import annotations

from pathlib import Path

from flask import abort, flash, g, make_response, redirect, request, url_for


def save_scan_profile(owner: str, root: Path, private_response):
    from .finance_scan_profiles import (
        FolderScanGeometryRequired, FolderScanProfileConflict, FolderScanProfiles, parse_scan_profile_json,
    )

    profiles = FolderScanProfiles(root)
    new_label = request.form.get("new_folder", "").strip()
    folder_id = request.form.get("folder_id", "").strip()
    expected = request.form.get("expected_version", "0").strip()
    raw = request.form.get("layout", "")
    if (bool(new_label) == bool(folder_id) or not raw or len(raw.encode("utf-8")) > 64 * 1024
            or not expected.isascii() or not expected.isdecimal() or len(expected) > 2
            or (new_label and expected != "0")):
        abort(400)
    try:
        if folder_id and folder_id not in {item.folder_id for item in profiles.targets(owner)}:
            abort(404)
        # Validate layout before creating a destination.
        layout = parse_scan_profile_json(raw)
        if new_label:
            folder_id = profiles.create_target(owner, new_label).folder_id
        revision = profiles.save(owner, folder_id, folder_id, layout, expected_version=int(expected))
    except FolderScanGeometryRequired:
        message = ("This folder uses statement columns. Provide the column geometry or choose another folder."
                   if g.language == "en" else
                   "Dieser Ordner nutzt Buchungsspalten. Gib die Spaltenbereiche an oder wähle einen anderen Ordner.")
        return private_response(make_response(message, 409))
    except FolderScanProfileConflict:
        message = ("The folder template changed. Reopen the sample before saving again." if g.language == "en"
                   else "Die Ordnervorlage wurde geändert. Öffne das Muster erneut, bevor du speicherst.")
        return private_response(make_response(message, 409))
    except (ValueError, RecursionError):
        abort(400)
    except OSError:
        abort(503)
    flash(f"Template revision {revision.version} saved." if g.language == "en"
          else f"Ordnervorlage Version {revision.version} gespeichert.")
    return redirect(url_for(".statement_scan_sample"), code=303)
