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


class StationDisplay:
    """Optional snapshot source for a cooperative, locally supplied renderer."""

    def __init__(self, backend, ticks_diff, *, name="", wait_ms=5000):
        from display_refresh import RefreshGate

        self.backend = backend
        self.columns, self.rows = backend.columns, backend.rows
        if not (8 <= self.columns <= 80 and 2 <= self.rows <= 20):
            raise ValueError("unsupported snapshot layout")
        self.name = name
        self.refresh = RefreshGate(ticks_diff, wait_ms)
        self.page = 0
        self.status = None
        self.pages = ()

    def next_page(self):
        if self.pages:
            self.page = (self.page + 1) % len(self.pages)

    def update(self, now, station_id, mode, connected, *, round_active=False):
        if round_active or self.refresh.fault:
            return
        status = (station_id, mode, connected)
        if status != self.status:
            lines = tuple(line for page in status_pages(
                self.columns, self.rows, station_id=station_id, name=self.name, mode=mode, connected=connected
            ) for line in page)
            body = self.rows - 1
            self.pages = tuple(("Snapshot",) + lines[i:i + body] for i in range(0, len(lines), body))
            self.page = min(self.page, len(self.pages) - 1)
            self.status = status
        frame = self.pages[self.page]
        self.refresh.request(frame)
        if self.refresh.started is None and self.refresh.confirmed == frame:
            return
        try:
            action = self.refresh.step(now, busy=self.backend.busy())
            if action and action[0] == "start":
                self.backend.start(action[1])
                self.refresh.transfer_started(now, action[1])
        except OSError:
            # An optional broken display never disables physical controls.
            self.refresh.fault = "display_io"
