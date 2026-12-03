"""Standalone receiver slice. No office application or camera is required."""
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from threading import Lock


@dataclass(frozen=True)
class ChimeResult:
    receipt: object
    tone_job: Future | None = None
    tone_without_job: str = "unavailable"

    @property
    def tone(self):
        if self.tone_job is None:
            return self.tone_without_job
        if not self.tone_job.done():
            return "pending"
        if self.tone_job.cancelled():
            return "unavailable"
        return self.tone_job.result()


class StandaloneChime:
    def __init__(self, ledger, play_tone, request_picture=None):
        self._ledger = ledger
        self._play_tone = play_tone
        self._request_picture = request_picture
        self._audio_worker = ThreadPoolExecutor(max_workers=1)
        self._camera_worker = ThreadPoolExecutor(max_workers=1) if request_picture else None
        self._lock = Lock()
        self._audio = self._picture = None
        self._closed = False

    def _tone_result(self):
        try:
            self._play_tone()
        except (OSError, ValueError):
            return "unavailable"
        return "played-by-adapter"

    def receive(self, binding, authenticated_peer, counter, now):
        """Return the durable receipt without waiting for sound or camera."""
        receipt = self._ledger.accept(binding, authenticated_peer, counter, now)
        if receipt is None:
            return None
        if not receipt.created:
            return ChimeResult(receipt, tone_without_job="already-accepted")
        with self._lock:
            if self._closed:
                return ChimeResult(receipt)
            if self._camera_worker is not None and (self._picture is None or self._picture.done()):
                self._picture = self._camera_worker.submit(self._request_picture, receipt.event)
            if self._play_tone is None:
                return ChimeResult(receipt)
            if self._audio is not None and not self._audio.done():
                # Do not accumulate stale audible rings behind a stuck adapter.
                return ChimeResult(receipt, tone_without_job="busy")
            self._audio = self._audio_worker.submit(self._tone_result)
            return ChimeResult(receipt, tone_job=self._audio)

    def reconcile(self, binding, authenticated_peer, counter):
        """Settle a previous counter without scheduling audio or media."""
        return self._ledger.reconcile_after_disconnect(binding, authenticated_peer, counter)

    def close(self):
        with self._lock:
            self._closed = True
            self._audio_worker.shutdown(wait=False, cancel_futures=True)
            if self._camera_worker is not None:
                self._camera_worker.shutdown(wait=False, cancel_futures=True)
