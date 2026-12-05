"""Unit tests for strict `pg.enums.*` StrEnum static & runtime enforcement."""

from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.query import compile_copy_from, compile_stage_batch


class EnumParent(pg.Table, schema="public"):
    enum_parent_id: pg.Col[int] = pg.pk(default=pg.identity())
    code: pg.Col[str]


class EnumStage(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    code: pg.Col[str]


@pytest.mark.unit
def test_runtime_rejects_bare_strings_for_orm_enums() -> None:
    bad: Any = "cascade"
    with pytest.raises(TypeError, match="OnDelete"):
        pg.fk(EnumParent, on_delete=bad)
    with pytest.raises(TypeError, match="OnDelete"):
        pg.self_fk(on_delete=bad)
    with pytest.raises(TypeError, match="OnDelete"):
        pg.ForeignKey((EnumParent.code,), (EnumParent.enum_parent_id,), on_delete=bad)

    bad_commit: Any = "drop"
    with pytest.raises(TypeError, match="OnCommit"):

        class BadTemp(pg.Table, temp=True, on_commit=bad_commit):
            code: pg.Col[str]

    bad_gen: Any = "stored"
    with pytest.raises(TypeError, match="GeneratedMode"):
        pg.generated(mode=bad_gen)

    bad_part: Any = "range"
    with pytest.raises(TypeError, match="PartitionStrategy"):
        pg.PartitionBy(strategy=bad_part, columns=("code",))

    bad_join: Any = "left"
    with pytest.raises(TypeError, match="JoinKind"):
        pg.select(EnumParent).join(EnumParent, kind=bad_join)
    with pytest.raises(TypeError, match="LateralJoinKind"):
        pg.select(EnumParent).join_lateral(
            pg.lateral(pg.select(EnumParent), alias="lat"), kind=bad_join
        )

    bad_copy: Any = "ignore"
    with pytest.raises(TypeError, match="CopyOnError"):
        compile_copy_from(EnumParent, on_error=bad_copy)

    bad_pool: Any = "direct"
    with pytest.raises(TypeError, match="PoolMode"):
        compile_stage_batch(EnumStage, [], pool_mode=bad_pool)

    bad_lock: Any = "update"
    with pytest.raises(TypeError, match="RowLockMode"):
        pg.insert(EnumParent).values(EnumParent(code="a")).on_conflict_do_select(
            EnumParent.code, for_lock=bad_lock
        )

    bad_search: Any = "depth"
    with pytest.raises(TypeError, match="SearchOrder"):
        pg.recursive_cte(
            "r",
            pg.select(EnumParent),
            lambda ref: pg.select(EnumParent),
            search=(bad_search, ["code"], "ord"),
        )

    valid_cte = pg.recursive_cte(
        "r",
        pg.select(EnumParent),
        lambda ref: pg.select(EnumParent),
        search=(pg.enums.SearchOrder.DEPTH, ["code"], "ord"),
    )
    assert valid_cte.search == (pg.enums.SearchOrder.DEPTH, ("code",), "ord")

    bad_units: Any = "rows"
    with pytest.raises(TypeError, match="FrameUnits"):
        pg.WindowFrame(units=bad_units)


@pytest.mark.unit
def test_runtime_rejects_bare_strings_for_migrate_enums() -> None:
    bad_scope: Any = "all_tables"
    with pytest.raises(TypeError, match="GrantScope"):
        pgm.grant_schema("public", role="app", scope=bad_scope)

    bad_ck: Any = "fk"
    with pytest.raises(TypeError, match="ConstraintKind"):
        pgm.DropConstraint(table="t", name="c", constraint_kind=bad_ck)

    bad_pk: Any = "rename"
    with pytest.raises(TypeError, match="PkStrategy"):
        pgm.TableMapping(target="t", pk_strategy=bad_pk)

    bad_surr: Any = "uuidv7"
    with pytest.raises(TypeError, match="SurrogatePkType"):
        pgm.TableMapping(target="t", surrogate_pk=bad_surr)

    snap = pgm.snapshot_from_tables(EnumParent, schema="public")
    assert isinstance(snap.tables["enum_parent"].column_map(), frozendict)

    bad_mode: Any = "bind"
    with pytest.raises(TypeError, match="ScaffoldMode"):
        pgm.suggest_adoption_map(snap, mode=bad_mode)
    with pytest.raises(TypeError, match="ScaffoldMode"):
        pgm.scaffold_models(snap, mode=bad_mode)
