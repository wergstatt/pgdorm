import re
import threading
import time
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

from pgdorm.migrate._catalog import HistoryDivergenceError

__all__ = [
    "format_migration_slug",
    "format_migration_version",
    "new_migration_version",
    "next_migration_version_after",
    "parse_migration_version",
    "slugify_title",
    "validate_migration_title",
    "validate_migration_versions",
]

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)

_BASE = 26
_WIDTH = 6
_MS_PER_DAY = 86_400_000
_MAX_SLUG_LEN = 40
_ORD_A = ord("a")
_VERSION_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})_([a-z]{6})$")
_NON_ALNUM_RE = re.compile(r"[^0-9A-Za-z]+")

_CLOCK_LOCK = threading.Lock()
_LAST_EPOCH_MS: list[int] = [0]


def _encode_ms_of_day(ms: int) -> str:
    chars = ["a"] * _WIDTH
    rem_val = ms
    for idx in range(_WIDTH - 1, -1, -1):
        rem_val, digit = divmod(rem_val, _BASE)
        chars[idx] = chr(_ORD_A + digit)
    return "".join(chars)


def _decode_ms_of_day(token: str) -> int:
    val = 0
    for ch in token:
        val = val * _BASE + (ord(ch) - _ORD_A)
    return val


def format_migration_version(dt: datetime) -> str:
    """Encode a timezone-aware `datetime` as UTC `YYYYMMDD_<6-char base-26 ms-of-day>`."""
    if dt.tzinfo is None:
        raise ValueError("Migration timestamp must be timezone-aware (UTC)")
    utc = dt.astimezone(UTC)
    ms_of_day = ((utc.hour * 3600 + utc.minute * 60 + utc.second) * 1000) + (
        utc.microsecond // 1000
    )
    return f"{utc:%Y%m%d}_{_encode_ms_of_day(ms_of_day)}"


def new_migration_version(*, now: datetime | None = None) -> str:
    """Return a strictly monotonic UTC migration version (`YYYYMMDD_<6-char a-z>`)."""
    if now is not None:
        return format_migration_version(now)
    with _CLOCK_LOCK:
        now_ms = time.time_ns() // 1_000_000
        epoch_ms = max(now_ms, _LAST_EPOCH_MS[0] + 1)
        _LAST_EPOCH_MS[0] = epoch_ms
    return format_migration_version(_EPOCH_UTC + timedelta(milliseconds=epoch_ms))


def next_migration_version_after(after_ver: str, *, now: datetime | None = None) -> str:
    """Mint a version strictly past `max(now_utc, parse_migration_version(after_ver) + 1ms)`."""
    after_dt = parse_migration_version(after_ver)
    floor_dt = after_dt + timedelta(milliseconds=1)
    if now is not None:
        if now.tzinfo is None:
            raise ValueError("Migration timestamp must be timezone-aware (UTC)")
        return format_migration_version(max(now.astimezone(UTC), floor_dt))
    floor_ms = (floor_dt - _EPOCH_UTC) // timedelta(milliseconds=1)
    with _CLOCK_LOCK:
        now_ms = time.time_ns() // 1_000_000
        if floor_ms <= now_ms:
            epoch_ms = max(now_ms, _LAST_EPOCH_MS[0] + 1)
            _LAST_EPOCH_MS[0] = epoch_ms
            return format_migration_version(_EPOCH_UTC + timedelta(milliseconds=epoch_ms))
    return format_migration_version(floor_dt)


def parse_migration_version(version: str) -> datetime:
    """Decode a canonical `YYYYMMDD_<6-char a-z>` migration version back to a UTC `datetime`."""
    match = _VERSION_RE.match(version)
    if match is None:
        raise ValueError(
            f"Invalid UTC migration version {version!r}: expected 'YYYYMMDD_<6 lowercase a-z>'"
        )
    day = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    ms_of_day = _decode_ms_of_day(match.group(4))
    if ms_of_day >= _MS_PER_DAY:
        raise ValueError(
            f"Invalid UTC migration version {version!r}: ms-of-day {ms_of_day} out of range"
        )
    total_sec, rem_ms = divmod(ms_of_day, 1000)
    total_min, sec = divmod(total_sec, 60)
    hour, minute = divmod(total_min, 60)
    return datetime(day.year, day.month, day.day, hour, minute, sec, rem_ms * 1000, tzinfo=UTC)


def slugify_title(title: str) -> str:
    """Normalize a human migration title to a bounded lowercase ASCII slug (`<= 40` chars)."""
    raw = _NON_ALNUM_RE.sub("_", title).strip("_").lower()
    if not raw:
        raise ValueError(f"Migration title {title!r} must contain at least one letter or digit")
    if len(raw) <= _MAX_SLUG_LEN:
        return raw
    cut = raw[:_MAX_SLUG_LEN]
    if raw[_MAX_SLUG_LEN] != "_" and "_" in cut:
        cut = cut.rsplit("_", 1)[0]
    return cut.rstrip("_")


def validate_migration_title(title: str) -> str:
    """Validate and trim a human migration title."""
    cleaned = title.strip()
    slugify_title(cleaned)
    return cleaned


def format_migration_slug(version: str, title: str) -> str:
    """Combine a migration version and normalized title slug (`<version>_<slug>`)."""
    return f"{version}_{slugify_title(title)}"


def validate_migration_versions(versions: Sequence[str]) -> None:
    """Enforce strictly increasing migration versions (no duplicates or inversions)."""
    prev: str | None = None
    for ver in versions:
        if prev is not None:
            if ver == prev:
                raise HistoryDivergenceError(
                    f"Duplicate migration version {ver!r} in migrations list."
                )
            if ver < prev:
                raise HistoryDivergenceError(
                    f"Migration version {ver!r} is out of order after {prev!r}; "
                    "migrations must be ordered by strictly increasing version."
                )
        prev = ver
