"""Size-aware station status layout; no I/O and no display driver dependency."""

_MODE = {"locked": "Gesperrt", "shortcut": "Shortcuts", "game": "Spiel"}


def _text(value, fallback):
    return " ".join(str(value or fallback).split())[:96]


def status_pages(columns, rows, *, station_id, name="", mode="locked", connected=False, master=""):
    if not 8 <= columns <= 80 or not 2 <= rows <= 20:
        raise ValueError("unsupported text layout dimensions")
    identity = _text(station_id, "?")
    fields = [("ID", identity), ("Name", _text(name, "Unbenannt")),
              ("Modus", _MODE.get(mode, "Gesperrt")),
              ("Link", "Verbunden" if connected else "Getrennt"),
              ("Master", _text(master, "Unbekannt") if connected else "-")]
    lines = []
    for label, value in fields:
        words = label + ": " + value
        lines.extend(words[start:start + columns] for start in range(0, len(words), columns))
    if len(lines) <= rows:
        return (tuple(lines),)
    return tuple(tuple(lines[start:start + rows]) for start in range(0, len(lines), rows))
