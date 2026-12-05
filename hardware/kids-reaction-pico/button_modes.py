"""Pure input state machine for 2–7 independently wired Pico buttons.

All input values are active-high logical pressed flags after GPIO inversion.
Hardware/transport adapters are responsible for authorization and routing; no
network operations, credentials, or board-specific GPIO access live here.
"""


class ButtonModes:
    LOCKED = "locked"
    SHORTCUT = "shortcut"
    GAME = "game"

    def __init__(self, count, ticks_diff, *, debounce_ms=25, hold_ms=2000, display_key=None, game_allowed=True):
        if type(count) is not int or not 2 <= count <= 7:
            raise ValueError("array requires two to seven buttons")
        if not 1 <= debounce_ms <= 100 or not 1000 <= hold_ms <= 5000:
            raise ValueError("invalid debounce or hold duration")
        if display_key is not None and (type(display_key) is not int or not 2 <= display_key <= count):
            raise ValueError("display key must be a separate input")
        self.display_key = display_key
        self.game_allowed = bool(game_allowed)
        self.count = count
        self._diff = ticks_diff
        self.debounce_ms = debounce_ms
        self.hold_ms = hold_ms
        self._raw = [None] * count
        self._stable = [None] * count
        self._changed_at = [0] * count
        self._released = [False] * count
        self._first_at = None
        self._first_long = False
        self.mode = self.LOCKED
        self.round_active = False
        self._deferred = False

    def _switch(self, mode):
        self.mode = mode
        self._released = [flag is False and raw is False for flag, raw in zip(self._stable, self._raw)]
        self._first_at = None
        self._first_long = False

    def lock(self):
        """Boot/detach/watchdog use this state; no previous shortcut is restored."""
        self.round_active = False
        self._deferred = False
        self._switch(self.LOCKED)

    def set_game_permission(self, allowed):
        """A hardware deny is immediate; the adapter stops any cue on abort."""
        self.game_allowed = bool(allowed)
        if self.game_allowed or self.mode != self.GAME:
            return None
        if self.round_active:
            self.lock()
            return ("round_aborted", "game_disabled")
        self._switch(self.SHORTCUT)
        return ("mode", self.SHORTCUT)

    def select_mode(self, mode):
        if mode not in (self.GAME, self.SHORTCUT) or self.round_active or (mode == self.GAME and not self.game_allowed):
            return False
        if self.mode != mode:
            self._switch(mode)
        return True

    def begin_round(self):
        if self.mode != self.GAME or self.round_active or not self.game_allowed:
            return False
        self._switch(self.GAME)
        self.round_active = True
        return True

    def finish_round(self):
        if not self.round_active:
            return None
        self.round_active = False
        if self._deferred:
            self._deferred = False
            self._switch(self.SHORTCUT)
            return ("mode", self.SHORTCUT)
        return None

    def sample(self, pressed, now):
        """Return typed press/mode events; mode change never emits a shortcut."""
        if len(pressed) != self.count:
            raise ValueError("incorrect button sample width")
        out = []
        mode_change = None
        for index, flag in enumerate(pressed):
            if flag != self._raw[index]:
                self._raw[index] = flag
                self._changed_at[index] = now
            if self._stable[index] != flag and self._diff(now, self._changed_at[index]) >= self.debounce_ms:
                self._stable[index] = flag
                if flag:
                    if self._released[index]:
                        self._released[index] = False
                        if index == 0:
                            self._first_at = self._changed_at[index]
                            self._first_long = False
                        if index + 1 == self.display_key:
                            if not self.round_active:
                                out.append(("display_next",))
                        elif self.round_active:
                            out.append(("game_press", index + 1, self._changed_at[index]))
                        elif index and self.mode == self.SHORTCUT:
                            out.append(("shortcut_press", index + 1))
                else:
                    self._released[index] = True
                    if index == 0 and self._first_at is not None:
                        if not self._first_long and self.mode == self.SHORTCUT:
                            out.append(("shortcut_press", 1))
                        self._first_at = None
                        self._first_long = False
            if index == 0 and self._first_at is not None and not self._first_long:
                # A physical release before the threshold must remain a short
                # press even while its debounce interval is still running.
                held_until = now if flag else self._changed_at[index]
                if self._diff(held_until, self._first_at) >= self.hold_ms:
                    self._first_long = True
                    if self.round_active:
                        self._deferred = True
                        out.append(("mode_deferred", self.SHORTCUT))
                    else:
                        mode_change = self.GAME if self.game_allowed and self.mode != self.GAME else self.SHORTCUT
        if mode_change is not None:
            self._switch(mode_change)
            return [("mode", mode_change)]
        return out
