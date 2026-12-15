"""Compute one signed Android version sequence for stable and preview builds."""
from datetime import datetime, timezone

EPOCH = datetime(2020, 1, 1, tzinfo=timezone.utc)
PUBLIC_FLOOR = 100_000_000
ANDROID_MAX = 2_100_000_000


def signing_version_fields(instant: datetime) -> tuple[str, int, int]:
    if instant.utcoffset() is None:
        raise ValueError("Build time must have an explicit timezone")
    instant = instant.astimezone(timezone.utc).replace(microsecond=0)
    elapsed = (instant - EPOCH).days * 86400 + (instant - EPOCH).seconds
    code = PUBLIC_FLOOR + elapsed
    if elapsed < 0 or code > ANDROID_MAX:
        raise ValueError("Signed APK versionCode is outside the supported range")
    seconds_today = instant.hour * 3600 + instant.minute * 60 + instant.second
    return instant.strftime("%Y%m%d"), seconds_today // 10 + 1, code


if __name__ == "__main__":
    day, sequence, code = signing_version_fields(datetime.now(timezone.utc))
    print(f"SIMPLEOFFICE_BUILD_DATE={day}")
    print(f"SIMPLEOFFICE_BUILD_SEQUENCE={sequence}")
    print(f"SIMPLEOFFICE_ANDROID_SIGNED_VERSION_CODE={code}")
