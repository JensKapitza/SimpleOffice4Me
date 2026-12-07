"""Single Pico reaction station. GPIO and monotonic clock are supplied by the caller.

This module does not open a network socket, authenticate room commands, or
store results. An authorized adapter owns the live round and result transport.
"""

_DEBOUNCE_MS = 25
_MAX_WINDOW_MS = 120_000


class ReactionStation:
    def __init__(self, station_id, lamp, ticks_ms, ticks_diff):
        if type(station_id) is not int or not 1 <= station_id <= 3:
            raise ValueError("invalid station")
        self.station_id = station_id
        self._lamp = lamp
        self._ticks_ms = ticks_ms
        self._ticks_diff = ticks_diff
        self._cue = None
        self._last_ticket = 0
        self._lamp(False)

    def arm(self, ticket, window_ms, button_down):
        """Accept only a fresh ticket and timestamp after successful lamp activation."""
        if (self._cue is not None or type(ticket) is not int or not self._last_ticket < ticket <= 0xFFFFFFFF
                or type(window_ms) is not int or not 100 <= window_ms <= _MAX_WINDOW_MS
                or type(button_down) is not bool):
            return False
        # Consume even a failed activation: a transport retry must never repeat a cue.
        self._last_ticket = ticket
        try:
            self._lamp(True)
            now = self._ticks_ms()
        except Exception:
            self._lamp(False)
            raise
        self._cue = (ticket, now, window_ms)
        self._raw = button_down
        self._raw_since = now
        self._needs_release = button_down
        return True

    def cancel(self):
        """Discard the active cue and switch off before accepting another one."""
        self._cue = None
        self._lamp(False)

    def reset_session(self):
        """Begin a new transport epoch only after forcing the lamp dark."""
        self.cancel()
        self._last_ticket = 0

    def sample(self, button_down):
        """Return exactly one bounded hit/miss result; never use arrival time."""
        if self._cue is None:
            return None
        ticket, started, window_ms = self._cue
        now = self._ticks_ms()
        elapsed = self._ticks_diff(now, started)
        if elapsed < 0:
            self.cancel()
            return None
        if elapsed >= window_ms:
            self.cancel()
            return (self.station_id, ticket, "miss", window_ms)
        if button_down != self._raw:
            self._raw = button_down
            self._raw_since = now
        if self._ticks_diff(now, self._raw_since) < _DEBOUNCE_MS:
            return None
        if not self._raw:
            self._needs_release = False
            return None
        if self._needs_release:
            return None
        self.cancel()
        return (self.station_id, ticket, "hit", elapsed)
