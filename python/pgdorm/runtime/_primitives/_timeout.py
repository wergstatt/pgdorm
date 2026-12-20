"""Unified timeout normalization (`float` seconds | `datetime.timedelta`) for `runtime/`."""

import math
from datetime import timedelta


def normalize_timeout_seconds(
    value: float | timedelta | None,
    name: str,
    *,
    allow_zero: bool = False,
) -> float | None:
    """Validate and convert a `float` seconds or `timedelta` duration into `float` seconds."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise TypeError(f"{name} must be float seconds or timedelta, got {value!r}")
    if isinstance(value, timedelta):
        secs = value.total_seconds()
    elif isinstance(value, (int, float)):
        secs = float(value)
    else:
        raise TypeError(
            f"{name} must be float seconds or timedelta, got {type(value).__name__} ({value!r})"
        )
    if not math.isfinite(secs) or (secs < 0 if allow_zero else secs <= 0):
        cmp = ">= 0" if allow_zero else "> 0"
        raise ValueError(f"{name} must be a finite duration {cmp}, got {value!r}")
    return secs
