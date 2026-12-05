"""Bounded wired protocol for a dedicated single-station Pico.

This speaks the existing SimpleOffice wire frames. It is not a REPL and does
not join a room itself. A connected, authorized host forwards room events.
"""
WATCHDOG_MS = 2000
LINE_MAX = 96
U32_MAX = 0xFFFFFFFF
PRACTICE_MS = 120_000


def _uint(text, low, high=U32_MAX):
    if not text or len(text) > 10 or (len(text) > 1 and text[0] == "0"):
        return None
    if any(c < "0" or c > "9" for c in text):
        return None
    n = int(text)
    return n if low <= n <= high else None


class ReactionSerial:
    def __init__(self, station, ticks_ms, ticks_diff, emit):
        self.station = station
        self.clock = ticks_ms
        self.diff = ticks_diff
        self.emit = emit
        self.epoch = ""
        self.retired = []
        self.linked = False
        self.last_contact = 0
        self.last_ticket = self.ping = self.press = 0
        self.window = None
        self.line = bytearray()
        self.drop = False

    def stop(self):
        self.window = None
        self.station.cancel()

    def _send(self, *parts):
        try:
            self.emit((" ".join(str(part) for part in parts) + "\n").encode("ascii"))
        except Exception:
            self.linked = False
            self.stop()
            raise

    def pump(self, button_down, data=b""):
        """Check safety deadlines even when no input or a fragmented frame arrives."""
        if self.linked and self.diff(self.clock(), self.last_contact) >= WATCHDOG_MS:
            self.linked = False
            self.stop()
        result = self.station.sample(button_down)
        if result is not None and self.linked:
            station, ticket, state, elapsed = result
            window = self.window
            self.window = None
            if state == "hit":
                self.press += 1
                self._send("HIT", self.epoch, ticket, station, elapsed, self.press)
            elif window:
                self._send("MISS", self.epoch, ticket, station)
        for byte in data:
            if byte == 10:
                if self.line and not self.drop:
                    self._receive(self.line.decode("ascii"), button_down)
                self.drop = False
                self.line = bytearray()
            elif byte != 13 and not self.drop:
                if byte < 32 or byte > 126 or len(self.line) >= LINE_MAX:
                    self.drop = True
                else:
                    self.line.append(byte)

    def _receive(self, line, button_down):
        fields = line.split(" ")
        if len(fields) < 2:
            return
        command, epoch = fields[:2]
        if len(epoch) != 16 or any(c not in "0123456789abcdef" for c in epoch):
            return
        if command == "HELLO" and len(fields) == 2:
            if epoch == self.epoch:
                if self.linked and self.last_ticket == 0:
                    self._send("READY", epoch, 1)
                return
            if epoch in self.retired:
                return
            self.station.reset_session()
            self.window = None
            if self.epoch:
                self.retired = (self.retired + [self.epoch])[-4:]
            self.epoch = epoch
            self.last_ticket = self.ping = self.press = 0
            self.last_contact = self.clock()
            self.linked = True
            self._send("READY", epoch, 1)
        elif self.linked and epoch == self.epoch:
            if command == "STOP" and len(fields) == 2:
                self.stop()
            if command == "KEEP" and len(fields) == 3:
                seq = _uint(fields[2], 1)
                if seq is not None and seq > self.ping:
                    self.ping = seq
                    self.last_contact = self.clock()
                    self._send("PONG", epoch, seq)
            if command == "ARM" and len(fields) == 5 and self.window is None:
                ticket = _uint(fields[2], 1)
                station = _uint(fields[3], 1, 3)
                duration = _uint(fields[4], 0, 8000)
                if (ticket is None or ticket <= self.last_ticket or station != self.station.station_id
                        or duration is None or (duration and duration < 4000)):
                    return
                if self.station.arm(ticket, duration or PRACTICE_MS, button_down):
                    self.last_ticket = ticket
                    self.window = duration
                    self._send("TARGET", epoch, ticket, station, duration)
