"""Bounded, dedicated v2 wire adapter for a Pico button array.

Only use on the already paired/selected local connection. A board ID identifies
hardware to the operator; it does not authenticate the remote party.
"""
from button_modes import ButtonModes

LEASE_MS = 2000
FIND_MS = 1200
PRACTICE_MS = 120_000
MAX_FRAME = 96


def _hex(value, length):
    return len(value) == length and all(c in "0123456789abcdef" for c in value)


def _number(value, maximum=0xFFFFFFFF):
    if not value or len(value) > 10 or (len(value) > 1 and value[0] == "0"):
        return None
    if any(c < "0" or c > "9" for c in value):
        return None
    num = int(value)
    return num if 0 < num <= maximum else None


class ArraySession:
    def __init__(self, identity, inputs, ticks_ms, ticks_diff, emit, cue, find_led=None, page=None):
        if not _hex(identity, 16):
            raise ValueError("invalid station identity")
        self.id, self.inputs = identity, inputs
        self.clock, self.diff = ticks_ms, ticks_diff
        self.emit, self.cue = emit, cue
        self.find_led, self.page = find_led, page
        self.epoch = None
        self.last_contact = 0
        self.controls = self.ticket = self.events = self.round_seq = 0
        self.active_cue = self.locating = None
        self.recent = []
        self._line = bytearray()
        self._drop = False
        self._cr = False
        self._dark()

    def _dark(self):
        self.cue(False)
        if self.find_led:
            self.find_led(False)

    def close(self):
        if self.epoch:
            self.recent = (self.recent + [self.epoch])[-8:]
        self.epoch = self.active_cue = self.locating = None
        self.inputs.lock()
        # Never assemble a command across a closed connection. Discard its
        # remaining bytes up to the next LF, even if they look like HELLO2.
        if self._line or self._cr:
            self._drop = True
        self._line = bytearray()
        self._cr = False
        self._dark()

    def _send(self, *fields):
        self.emit((" ".join(str(v) for v in fields) + "\n").encode("ascii"))

    def _clear_cue(self):
        self.active_cue = None
        self.cue(False)

    def _command(self, command, now):
        if len(command) < 2:
            return
        verb, epoch = command[:2]
        if not _hex(epoch, 16):
            return
        if verb == "HELLO2" and len(command) == 2:
            if epoch == self.epoch:
                return
            if epoch in self.recent:
                return
            self.close()
            self.epoch = epoch
            self.controls = self.ticket = self.events = self.round_seq = 0
            self.last_contact = now
            self._send("READY2", epoch, self.id, self.inputs.count, self.inputs.mode)
            return
        if epoch != self.epoch or len(command) < 3:
            return
        control = _number(command[2])
        if control is None or control <= self.controls:
            return
        args = command[3:]
        if verb == "KEEP2" and not args:
            self.last_contact = now
            self._send("PONG2", epoch, self.id, control, self.inputs.mode, int(self.inputs.game_allowed))
        elif verb == "MODE2" and len(args) == 1 and args[0] in ("game", "shortcut"):
            if self.inputs.select_mode(args[0]):
                self._send("MODE2", epoch, self.id, self.inputs.mode, control)
            else:
                self._send("DENIED2", epoch, self.id, control, "mode")
        elif verb == "ROUND2" and not args and self.inputs.begin_round():
            self.round_seq = control
            self.ticket = 0
            self.locating = None
            if self.find_led:
                self.find_led(False)
            self._send("ROUND2", epoch, self.id, control)
        elif verb == "END2" and not args and self.inputs.round_active:
            self._clear_cue()
            self.inputs.finish_round()
            self._send("ENDED2", epoch, self.id, self.inputs.mode, control)
        elif verb == "ROUND2" and not args:
            self._send("DENIED2", epoch, self.id, control, "round")
        elif verb == "CANCEL2" and len(args) == 1 and self.inputs.round_active:
            ticket = _number(args[0])
            if ticket is None:
                return
            if self.active_cue and self.active_cue[0] == ticket:
                self._clear_cue()
        elif verb == "LOCATE2" and args == [self.id]:
            if not self.inputs.round_active and self.find_led:
                self.locating = now
                self.find_led(True)
                self._send("LOCATE2", epoch, self.id, control)
            else:
                self._send("DENIED2", epoch, self.id, control, "locate")
        elif verb == "ARM2" and len(args) == 2 and self.inputs.round_active and self.active_cue is None:
            ticket = _number(args[0])
            duration = 0 if args[1] == "0" else _number(args[1], 8000)
            if ticket is None or ticket <= self.ticket or duration is None or (duration and duration < 4000):
                return
            self.ticket = ticket
            self.cue(True)
            self.active_cue = (ticket, self.clock(), duration or PRACTICE_MS)
            self._send("TARGET2", epoch, self.id, self.round_seq, ticket, duration)
        else:
            return
        self.controls = control

    def _frame(self, data):
        for byte in data:
            if byte == 10:
                if self._line and not self._drop:
                    self._command(self._line.decode("ascii").split(" "), self.clock())
                self._line = bytearray()
                self._drop = False
                self._cr = False
            elif not self._drop:
                if self._cr:
                    self._drop = True
                elif byte == 13:
                    self._cr = True
                elif byte < 32 or byte > 126 or len(self._line) >= MAX_FRAME:
                    self._drop = True
                else:
                    self._line.append(byte)

    def pump(self, pressed, data=b"", game_allowed=True):
        try:
            self._pump(pressed, data, game_allowed)
        except Exception:
            self.close()
            raise

    def _pump(self, pressed, data, game_allowed):
        now = self.clock()
        if self.epoch and self.diff(now, self.last_contact) >= LEASE_MS:
            self.close()
        change = self.inputs.set_game_permission(game_allowed)
        if change and change[0] == "round_aborted":
            self._clear_cue()
            if self.epoch:
                self._send("ABORTED2", self.epoch, self.id, "game_disabled")
        elif change and self.epoch:
            self._send("MODE2", self.epoch, self.id, self.inputs.mode)
        if self.locating is not None:
            elapsed = self.diff(now, self.locating)
            if elapsed >= FIND_MS:
                self.locating = None
                self.find_led(False)
            else:
                self.find_led(elapsed % 300 < 150)
        if self.active_cue is not None:
            ticket, started, duration = self.active_cue
            if self.diff(now, started) >= duration:
                self._clear_cue()
                self._send("MISS2", self.epoch, self.id, self.round_seq, ticket)
        for event in self.inputs.sample(pressed, now):
            if event[0] == "display_next":
                if self.page:
                    self.page()
                continue
            if not self.epoch:
                continue
            if event[0] == "game_press" and self.active_cue:
                ticket, started, duration = self.active_cue
                elapsed = self.diff(event[2], started)
                if 0 <= elapsed < duration:
                    self._clear_cue()
                    self._send("HIT2", self.epoch, self.id, self.round_seq, ticket, event[1], elapsed)
            elif event[0] == "shortcut_press" and self.inputs.mode == ButtonModes.SHORTCUT:
                if self.events >= 0xFFFFFFFF:
                    self.close()
                    break
                self.events += 1
                self._send("BUTTON2", self.epoch, self.id, self.events, event[1])
            elif event[0] in ("mode", "mode_deferred"):
                self._send("MODE2" if event[0] == "mode" else "PENDING2", self.epoch, self.id, event[1])
        self._frame(data)
