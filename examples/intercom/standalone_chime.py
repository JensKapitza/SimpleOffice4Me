"""Standalone receiver slice. No office application or camera is required."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Lock


@dataclass(frozen=True)
class ChimeResult:
    receipt: object
    tone: str


class StandaloneChime:
    def __init__(self, ledger, play_tone, request_picture=None):
        self._ledger = ledger
        self._play_tone = play_tone
        self._request_picture = request_picture
        self._worker = ThreadPoolExecutor(max_workers=1) if request_picture else None
        self._lock = Lock()
        self._picture = None

    def receive(self, binding, authenticated_peer, counter, now):
        """One short local sound request per new accepted ring; no remote audio input."""
        receipt = self._ledger.accept(binding, authenticated_peer, counter, now)
        if receipt is None:
            return None
        if not receipt.created:
            return ChimeResult(receipt, "already-accepted")
        try:
            self._play_tone()
        except (OSError, ValueError):
            sound = "unavailable"
        else:
            sound = "played-by-adapter"
        if self._worker is not None:
            with self._lock:
                if self._picture is None or self._picture.done():
                    self._picture = self._worker.submit(self._request_picture, receipt.event)
        return ChimeResult(receipt, sound)

    def close(self):
        if self._worker is not None:
            self._worker.shutdown(wait=False, cancel_futures=True)
