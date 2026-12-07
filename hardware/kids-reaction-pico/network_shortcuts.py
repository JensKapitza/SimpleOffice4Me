"""One-shot standalone Pico Wi-Fi mode, separate from reaction-time firmware."""

from button_modes import ButtonModes
from pico_fixed_https import Target

ARM_MS = 30_000


class NetworkShortcuts:
    def __init__(self, count, bindings, ticks_diff, available, perform, *, hold_ms=2000):
        if (not isinstance(bindings, dict) or not 1 <= len(bindings) <= count
                or any(type(key) is not int or not 1 <= key <= count or not isinstance(target, Target)
                       for key, target in bindings.items())):
            raise ValueError("invalid local network shortcut bindings")
        self._targets = dict(bindings)
        self._modes = ButtonModes(count, ticks_diff, hold_ms=hold_ms, game_allowed=False)
        self._diff = ticks_diff
        self._available = available
        self._perform = perform
        self._armed_at = None

    def lock(self):
        self._armed_at = None
        self._modes.lock()

    def sample(self, pressed, now):
        if self._armed_at is not None:
            if not self._available():
                self.lock()
                return "not_ready"
            if self._diff(now, self._armed_at) >= ARM_MS:
                self.lock()
                return "expired"
        events = self._modes.sample(pressed, now)
        if any(event[0] == "mode" for event in events):
            if self._armed_at is not None:
                self.lock()
                return "locked"
            if not self._available():
                self.lock()
                return "not_ready"
            self._armed_at = now
            return "armed"
        if self._armed_at is None:
            return None
        selected = [self._targets[event[1]] for event in events
                    if event[0] == "shortcut_press" and event[1] in self._targets]
        if not selected:
            return None
        # Consume before transport. Simultaneous assigned events never choose a winner.
        self.lock()
        return self._perform(selected[0]) if len(selected) == 1 and self._available() else "not_sent"


class StatusBlink:
    def __init__(self, write, ticks_diff):
        self._write, self._diff = write, ticks_diff
        self._start = self._pulses = 0

    def signal(self, status, now):
        self._start = now
        self._pulses = 2 if status == "accepted" else 1 if status in ("armed", "locked") else 3

    def pump(self, now):
        elapsed = self._diff(now, self._start)
        if elapsed < 0 or elapsed >= self._pulses * 300:
            self._pulses = 0
        self._write(int(bool(self._pulses) and elapsed % 300 < 100))
