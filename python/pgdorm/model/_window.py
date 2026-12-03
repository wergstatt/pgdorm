from dataclasses import dataclass

from pgdorm.enums import FrameBoundKind, FrameOffsetDir, FrameUnits, _require_enum
from pgdorm.model._types import is_plain_int

type FrameBound = FrameBoundKind | tuple[int, FrameOffsetDir]


def _encode_frame_bound(bound: FrameBound) -> tuple[str, int | None]:
    if isinstance(bound, tuple):
        offset, direction = bound
        if not is_plain_int(offset) or offset < 0:
            raise ValueError(f"Window frame offset must be a non-negative integer, got {offset!r}")
        _require_enum(direction, FrameOffsetDir, param="direction")
        return (direction, offset)
    _require_enum(bound, FrameBoundKind, param="bound")
    return (bound, None)


@dataclass(frozen=True, kw_only=True, slots=True)
class WindowFrame:
    """Typed PostgreSQL window frame specification (forbids raw SQL frame strings)."""

    units: FrameUnits = FrameUnits.ROWS
    start: FrameBound = FrameBoundKind.UNBOUNDED_PRECEDING
    end: FrameBound | None = FrameBoundKind.CURRENT_ROW

    def __post_init__(self) -> None:
        _require_enum(self.units, FrameUnits, param="units")
        _encode_frame_bound(self.start)
        if self.end is not None:
            _encode_frame_bound(self.end)

    def _to_rust_spec(
        self,
    ) -> tuple[str, tuple[str, int | None], tuple[str, int | None] | None]:
        return (
            self.units,
            _encode_frame_bound(self.start),
            _encode_frame_bound(self.end) if self.end is not None else None,
        )


def rows_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame:
    return WindowFrame(units=FrameUnits.ROWS, start=start, end=end)


def range_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame:
    return WindowFrame(units=FrameUnits.RANGE, start=start, end=end)


def groups_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame:
    return WindowFrame(units=FrameUnits.GROUPS, start=start, end=end)
