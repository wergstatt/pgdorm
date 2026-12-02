from dataclasses import dataclass
from typing import Literal

from pgdorm.model._types import is_plain_int

type FrameUnits = Literal["rows", "range", "groups"]
type FrameBoundKind = Literal["unbounded_preceding", "current_row", "unbounded_following"]
type FrameOffsetDir = Literal["preceding", "following"]
type FrameBound = FrameBoundKind | tuple[int, FrameOffsetDir]


def _encode_frame_bound(bound: FrameBound) -> tuple[str, int | None]:
    if isinstance(bound, tuple):
        offset, direction = bound
        if not is_plain_int(offset) or offset < 0:
            raise ValueError(f"Window frame offset must be a non-negative integer, got {offset!r}")
        if direction not in ("preceding", "following"):
            raise ValueError(
                f"Window frame offset direction must be 'preceding' or 'following', "
                f"got {direction!r}"
            )
        return (direction, offset)
    if bound not in ("unbounded_preceding", "current_row", "unbounded_following"):
        raise ValueError(f"Unknown window frame bound: {bound!r}")
    return (bound, None)


@dataclass(frozen=True, kw_only=True, slots=True)
class WindowFrame:
    """Typed PostgreSQL window frame specification (forbids raw SQL frame strings)."""

    units: FrameUnits = "rows"
    start: FrameBound = "unbounded_preceding"
    end: FrameBound | None = "current_row"

    def _to_rust_spec(
        self,
    ) -> tuple[str, tuple[str, int | None], tuple[str, int | None] | None]:
        return (
            self.units,
            _encode_frame_bound(self.start),
            _encode_frame_bound(self.end) if self.end is not None else None,
        )


def rows_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame:
    return WindowFrame(units="rows", start=start, end=end)


def range_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame:
    return WindowFrame(units="range", start=start, end=end)


def groups_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame:
    return WindowFrame(units="groups", start=start, end=end)
