"""Cooperative display planning model. This module never performs bus I/O."""


class RefreshGate:
    def __init__(self, ticks_diff, wait_ms):
        if type(wait_ms) is not int or wait_ms <= 0:
            raise ValueError("invalid busy deadline")
        self.diff, self.wait_ms = ticks_diff, wait_ms
        self.desired = self.in_flight = self.confirmed = None
        self.started = self.blocked_since = None
        self.fault = None

    def request(self, frame):
        """One latest immutable frame; old intermediate states are not queued."""
        if frame is None:
            raise ValueError("missing frame")
        self.desired = frame

    def step(self, now, *, busy):
        """Return at most one action. No sleep/poll loop or driver invocation."""
        if self.fault:
            return None
        if self.started is not None:
            if busy:
                if self.diff(now, self.started) >= self.wait_ms:
                    self.in_flight = self.started = None
                    self.fault = "refresh_timeout"
                    return ("timeout",)
                return None
            # Sampling can be suspended during a game. A panel that's ready
            # when sampling resumes completed its transfer, not a BUSY timeout.
            self.confirmed = self.in_flight
            self.in_flight = self.started = None
            return ("confirmed", self.confirmed)
        if self.desired == self.confirmed:
            self.blocked_since = None
            return None
        if busy:
            if self.blocked_since is None:
                self.blocked_since = now
            elif self.diff(now, self.blocked_since) >= self.wait_ms:
                self.fault = "preflight_timeout"
                return ("timeout",)
            return None
        self.blocked_since = None
        return ("start", self.desired)

    def transfer_started(self, now, frame):
        """Call only after an adapter completed bounded writes and triggered refresh."""
        if self.fault or self.started is not None or frame is None or frame != self.desired:
            raise ValueError("unexpected refresh start")
        self.in_flight = frame
        self.started = now
