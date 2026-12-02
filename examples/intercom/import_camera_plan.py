"""Local operator tool. No Office server, network or camera access."""
from argparse import ArgumentParser
import os
import sqlite3
import stat
import sys

from camera_config_store import CameraConfigStore
from camera_plan import read_plan


def read_local_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as source:
        metadata = os.fstat(source.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 4096:
            raise ValueError("invalid camera-plan file")
        data = source.read(4097)
    if not 1 <= len(data) <= 4096:
        raise ValueError("invalid camera-plan size")
    return data


def describe(camera):
    if camera is None:
        return "keine Kamera"
    return f"{camera.name} ({camera.address}, HTTPS-Port {camera.port})"


def main(argv=None):
    parser = ArgumentParser(description="ONVIF-Kameraplan lokal prüfen und übernehmen")
    parser.add_argument("station", help="Stationskennung")
    parser.add_argument("verzeichnis", help="Privates Stationsverzeichnis")
    parser.add_argument("plan", help="Lokale JSON-Datei aus SimpleOffice4Me")
    parser.add_argument("--uebernehmen", action="store_true", help="Vorschau zeigen und interaktiv bestätigen")
    args = parser.parse_args(argv)
    if args.uebernehmen and not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("Übernahme nur an einem interaktiven Terminal möglich.", file=sys.stderr)
        return 2
    try:
        contents = read_local_file(args.plan)
        read_plan(contents, args.station)
        store = CameraConfigStore(args.verzeichnis, args.station)
        review = store.preview(contents)
        print(f"Station: {args.station}")
        print(f"Bisher: {describe(review.camera.current)}")
        print(f"Vorschlag: {describe(review.camera.proposed)}")
        if not args.uebernehmen:
            print("Nur Vorschau. Die Kameraeinstellung bleibt unverändert.")
            return 0
        if input("Zum Übernehmen die Stationskennung eingeben: ") != args.station:
            print("Abgebrochen. Die Kameraeinstellung bleibt unverändert.")
            return 2
        store.confirm(contents, review)
    except (OSError, sqlite3.Error, ValueError, EOFError, KeyboardInterrupt):
        print("Nicht übernommen. Plan, Stationskennung und Stationsverzeichnis prüfen und Vorschau neu starten.",
              file=sys.stderr)
        return 1
    print("Kameraplan übernommen. Es wurde keine Kamera kontaktiert.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
