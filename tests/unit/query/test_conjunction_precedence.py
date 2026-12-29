"""Unit and AST guardrail tests for conjunction (`AND`/`OR`) precedence in SQL compilation."""

import ast
from dataclasses import dataclass
from pathlib import Path

import pytest

import pgdorm as pgd
from tests.test_support.dorm import Dormitory, Room, RoomAvailability


@dataclass(frozen=True, slots=True)
class _DormRoomsRow:
    dormitory_id: int
    name: str
    rooms: list[Room]


_COMPILE_DIR = Path(__file__).resolve().parents[3] / "python" / "pgdorm" / "query" / "_compile"

# Pure non-predicate structural key-equality helpers (no user expressions or OR nodes possible).
_ALLOWED_AND_JOIN_FILES = frozenset(
    {
        "_writer.py",
        "_compile_includes.py",  # _through_join_cond key-equality list only
        "_compile_json_obj.py",  # IS NULL presence check list only
        "_coverage_dml.py",  # column key-equality & IS NOT NULL checks only
        "_coverage_merge.py",  # on_pairs column key-equality list only
    }
)


def _is_and_join_call(node: ast.Call) -> bool:
    if (
        isinstance(node.func, ast.Attribute)
        and node.func.attr == "join"
        and isinstance(node.func.value, ast.Constant)
        and node.func.value.value == " AND "
    ):
        return True
    return (
        isinstance(node.func, ast.Name)
        and node.func.id == "SqlJoin"
        and len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == " AND "
    )


def test_no_raw_and_join_outside_render_conjunction() -> None:
    """Forbid ad-hoc `' AND '.join(...)` / `SqlJoin(..., ' AND ')` in query/_compile."""
    violations: list[str] = []
    for path in sorted(_COMPILE_DIR.glob("*.py")):
        if path.name in _ALLOWED_AND_JOIN_FILES:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _is_and_join_call(node):
                violations.append(f"{path.name}:{node.lineno}")
    assert violations == [], (
        f"Use SqlWriter.render_conjunction(...) instead of raw AND-join: {violations}"
    )


def test_or_predicates_parenthesized_across_joins_includes_temporal_and_dml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    or_pred = (Room.floor == 1) | (Room.floor == 2)
    monkeypatch.setattr(
        Room, "__default_filter__", classmethod(lambda cls: (cls.floor == 1) | (cls.floor == 2))
    )

    # 1. FK JOIN and explicit ON= with OR __default_filter__
    q_fk = pgd.compile(pgd.select(Dormitory).join(Room).columns(Dormitory.name, Room.number))
    assert "AND (room.floor = $1 OR room.floor = $2)" in q_fk.sql

    q_on = pgd.compile(
        pgd.select(Dormitory)
        .left_join(Room, on=(Room.dormitory_id == Dormitory.dormitory_id) | (Room.max_guests == 8))
        .columns(Dormitory.name, Room.number)
    )
    assert "(room.dormitory_id = dormitory.dormitory_id OR room.max_guests = $1)" in q_on.sql
    assert "AND (room.floor = $2 OR room.floor = $3)" in q_on.sql

    # 2. semi_join, anti_join, every_join with OR where= and __default_filter__
    q_semi = pgd.compile(pgd.select(Dormitory).semi_join(Room, where=or_pred))
    assert (
        "(room.floor = $1 OR room.floor = $2) AND (room.floor = $3 OR room.floor = $4)"
        in q_semi.sql
    )

    q_anti = pgd.compile(pgd.select(Dormitory).anti_join(Room, where=or_pred))
    assert "AND (room.floor = $1 OR room.floor = $2)" in q_anti.sql

    q_every = pgd.compile(pgd.select(Dormitory).every_join(Room, where=Room.max_guests >= 2))
    assert "AND (room.floor = $1 OR room.floor = $2)" in q_every.sql

    # 3. include() with and without limit (objects + SERVER JSON)
    q_inc_lim = (
        pgd.select(Dormitory)
        .columns(Dormitory.dormitory_id, Dormitory.name)
        .include(
            pgd.include(Room, alias="rooms", where=or_pred, limit=2, order_by=Room.room_id.asc())
        )
        .into(_DormRoomsRow)
    )
    c_inc_lim = pgd.compile(q_inc_lim)
    assert (
        "AND (room.floor = $1 OR room.floor = $2) AND (room.floor = $3 OR room.floor = $4)"
        in c_inc_lim.sql
    )
    c_inc_json = c_inc_lim.wrap_server_json(False)
    assert (
        "AND (room.floor = $1 OR room.floor = $2) AND (room.floor = $3 OR room.floor = $4)"
        in c_inc_json.sql
    )

    # 4. asof_join & knn_join with OR where=
    ra_or = (RoomAvailability.is_available.is_true()) | (RoomAvailability.room_availability_id > 0)
    q_asof = pgd.compile(
        pgd.select(Room)
        .join(Dormitory)
        .asof_join(
            RoomAvailability,
            on_at=(Dormitory.opened_on, RoomAvailability.available_on),
            where=ra_or,
        )
        .allow_seq_scan(reason="unit compile check")
        .columns(Room.room_id)
    )
    expected_ra = (
        "AND (room_availability.is_available IS TRUE "
        "OR room_availability.room_availability_id > $1)"
    )
    assert expected_ra in q_asof.sql

    q_knn = pgd.compile(
        pgd.select(Room)
        .join(Dormitory)
        .knn_join(
            RoomAvailability,
            on_at=(Dormitory.opened_on, RoomAvailability.available_on),
            k=2,
            where=ra_or,
        )
        .allow_seq_scan(reason="unit compile check")
        .columns(Room.room_id)
    )
    assert (
        q_knn.sql.count(
            "(room_availability.is_available IS TRUE OR room_availability.room_availability_id >"
        )
        == 2
    )

    # 5. update_many and merge with OR __default_filter__
    q_um = pgd.compile(
        pgd.update_many(
            Room,
            key=Room.room_id,
            rows=[{"room_id": 1, "max_guests": 3}],
            fields=[Room.max_guests],
            by_name=True,
        )
    )
    assert "AND (room.floor = $3 OR room.floor = $4)" in q_um.sql

    q_mrg = pgd.compile(
        pgd.merge(Room).using(Room.alias("src")).on(Room.room_id).when_matched_do_nothing()
    )
    assert "AND (t.floor = $3 OR t.floor = $4)" in q_mrg.sql


def test_strict_sql_coverage_skips_scalar_cardinality_probe_for_tuple_in_any() -> None:
    """Strict SQL coverage must not emit cardinality() array probes for TupleNode InAnyNode."""
    from pgdorm.testing import inspect_coverage

    q = pgd.select(Dormitory).where(
        pgd.tuple_(Dormitory.code, Dormitory.city).in_any([("LIS", "Lisbon")])
    )
    report = inspect_coverage(q, strict=True)
    assert all(b.kind != pgd.enums.SqlBranchKind.ARRAY_PRED_OUTCOME for b in report.branches)
