"""Convert an administrator-provided smartctl JSON snapshot into safe metrics."""

import argparse
import json
import sys

MAX_BYTES = 256 * 1024


def _path(value, *keys):
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def normalize(payload):
    """Return only numeric metrics; never include identifiers or tool output."""
    status = _path(payload, "smartctl", "exit_status")
    # Bits 0–2 describe invocation/access/read problems. Bit 3 means the
    # device itself reports failure, which is an important measurement.
    if type(status) is not int or not 0 <= status <= 255 or status & 7:
        raise ValueError("SMART snapshot unavailable")
    result = {}
    healthy = _path(payload, "smart_status", "passed")
    if status & 8:
        result["healthy"] = 0
    elif isinstance(healthy, bool):
        result["healthy"] = int(healthy)
    temperature = _path(payload, "temperature", "current")
    if type(temperature) is int and -50 <= temperature <= 150:
        result["temperature_c"] = temperature
    hours = _path(payload, "power_on_time", "hours")
    if type(hours) is int and 0 <= hours < 2**53:
        result["power_on_hours"] = hours
    if not result:
        raise ValueError("SMART snapshot has no supported metrics")
    return result


def health_report(payload):
    """Use the original measurement time, not the time of copying a snapshot."""
    metrics = normalize(payload)
    checked_at = _path(payload, "local_time", "time_t")
    if "healthy" not in metrics or type(checked_at) is not int or checked_at < 1:
        raise ValueError("SMART health or measurement time unavailable")
    return {"schema": 1, "checked_at": checked_at, "healthy": metrics["healthy"]}


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate SMART snapshot field")
    return fields


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--health-report", action="store_true", help="Output dated health-only report")
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("SMART snapshot too large")
        payload = json.loads(raw, object_pairs_hook=_unique_fields)
        result = health_report(payload) if args.health_report else normalize(payload)
    except (ValueError, RecursionError):
        print("Keine verwertbaren SMART-Messwerte.", file=sys.stderr)
        return 1
    print(json.dumps(result, allow_nan=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
