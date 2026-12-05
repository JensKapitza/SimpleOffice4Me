"""Wait for a disposable smoke fixture's first eligible queue claim."""
from datetime import datetime, timezone
import time


def wait_for_initial_claim(row, *, clock=lambda: datetime.now(timezone.utc), sleep=time.sleep):
    """Honor the integer-second queue boundary without retrying a delivery."""
    scheduled = row.select_one("[data-next-attempt]")
    if scheduled is None:
        return
    ready = datetime.fromisoformat(scheduled["datetime"])
    deadline = datetime.fromisoformat(row.select_one("[data-window-deadline]")["datetime"])
    remaining = (ready - clock()).total_seconds()
    # This fixture has zero delay. Only the queue's rounding up to the next
    # integer second is expected; a later schedule is a regression, not a wait.
    assert ready < deadline and remaining <= 1, "Unexpected initial copy queue schedule"
    if remaining > 0:
        sleep(remaining)
