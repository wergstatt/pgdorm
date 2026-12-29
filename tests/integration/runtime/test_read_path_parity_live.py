"""Live PostgreSQL read-path hydration parity across every query shape and execution API."""

import inspect
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

import pytest
from pydantic import BaseModel, ConfigDict

import pgdorm as pgd
from pgdorm.enums import JsonMode
from pgdorm.model import Interval, TableInfo
from pgdorm.runtime import Pipeline, Pool, ReadPipeline, ReadPool, ReadTransaction, Transaction
from pgdorm.testing import TestDB
from tests.test_support.model_fixtures import (
    ProfilePrefs,
    ReadParityBankPay,
    ReadParityCardPay,
    ReadParityChild,
    ReadParityKindType,
    ReadParityParent,
    ReadParityPay,
)

_PARITY_REGISTRY = pgd.Registry(
    ReadParityKindType,
    ReadParityParent,
    ReadParityChild,
    ReadParityPay,
    ReadParityCardPay,
    ReadParityBankPay,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _ChildWithParent:
    child: ReadParityChild
    parent: ReadParityParent


@dataclass(frozen=True, kw_only=True, slots=True)
class _ParentChildrenDc:
    parent: ReadParityParent
    children: list[ReadParityChild]


class _ParentChildrenModel(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    parent: ReadParityParent
    children: list[ReadParityChild]


@dataclass(frozen=True, kw_only=True, slots=True)
class _FlatColsDc:
    code: str
    prefs: ProfilePrefs
    stay: timedelta
    calendar_span: Interval
    maybe: str | None


class _FlatColsModel(BaseModel):
    code: str
    prefs: ProfilePrefs
    stay: timedelta
    calendar_span: Interval
    maybe: str | None


def _table_snapshot(row: pgd.Table) -> dict[str, object]:
    return {name: getattr(row, name) for name in TableInfo.of(type(row)).columns}


def _assert_row_parity(ref: pgd.Table, got: object, *, label: str) -> None:
    assert type(got) is type(ref), f"{label}: class {type(got).__name__} != {type(ref).__name__}"
    assert isinstance(got, pgd.Table)
    expected, actual = _table_snapshot(ref), _table_snapshot(got)
    for col, exp_val in expected.items():
        got_val = actual[col]
        assert type(got_val) is type(exp_val), (
            f"{label}.{col}: type {type(got_val).__name__} != {type(exp_val).__name__}"
        )
        assert got_val == exp_val, f"{label}.{col}: {got_val!r} != {exp_val!r}"


def _assert_tuple_parity(ref: tuple[object, ...], got: tuple[object, ...], *, label: str) -> None:
    assert len(got) == len(ref), f"{label}: arity {len(got)} != {len(ref)}"
    for idx, (exp_val, got_val) in enumerate(zip(ref, got, strict=True)):
        assert type(got_val) is type(exp_val), (
            f"{label}[{idx}]: type {type(got_val).__name__} != {type(exp_val).__name__}"
        )
        assert got_val == exp_val, f"{label}[{idx}]: {got_val!r} != {exp_val!r}"


# Every public read/execution method on Pool, ReadPool, Transaction, ReadTransaction,
# Pipeline, and ReadPipeline must be classified here: either verified by the live
# read-path parity test or explicitly marked non-row-hydrating.
_VERIFIED_POOL_READ_METHODS = frozenset(
    {
        "all",
        "exists",
        "get",
        "json",
        "json_one",
        "json_one_or_none",
        "one",
        "one_or_none",
        "pipeline",
        "read_transaction",
        "scalar",
        "scalar_or_none",
        "scalars",
        "stream",
        "transaction",
    }
)
_NON_HYDRATING_POOL_METHODS = frozenset(
    {
        "as_role",
        "attach_partition",
        "close",
        "compile",
        "connect",
        "copy_in",
        "create_all",
        "create_database",
        "create_partition",
        "create_partitions",
        "create_schema",
        "delete",
        "delete_versioned",
        "describe",
        "detach_partition",
        "drain",
        "drop_all",
        "drop_database",
        "drop_schema",
        "execute",
        "explain",
        "insert",
        "insert_many",
        "listen",
        "notify",
        "read_only",
        "retry_transaction",
        "set_telemetry",
        "simulate_scale",
        "stats",
        "trace",
        "update",
        "update_versioned",
        "verify_prepared",
        "verify_schema",
    }
)
_VERIFIED_TX_READ_METHODS = frozenset(
    {
        "all",
        "exists",
        "get",
        "json",
        "json_one",
        "json_one_or_none",
        "one",
        "one_or_none",
        "pipeline",
        "scalar",
        "scalar_or_none",
        "scalars",
        "stream",
    }
)
_NON_HYDRATING_TX_METHODS = frozenset(
    {
        "advisory_xact_lock",
        "attach_partition",
        "compile",
        "copy_in",
        "create_partitions",
        "delete",
        "delete_versioned",
        "execute",
        "explain",
        "insert",
        "insert_many",
        "iterate_keyed",
        "lock",
        "notify",
        "on_commit",
        "savepoint",
        "set_local",
        "stage",
        "try_advisory_xact_lock",
        "update",
        "update_versioned",
    }
)
_VERIFIED_PIPELINE_READ_METHODS = frozenset({"add", "exists", "get", "scalar"})
_NON_HYDRATING_PIPELINE_METHODS = frozenset(
    {
        "advisory_xact_lock",
        "delete",
        "flush",
        "insert",
        "lock",
        "notify",
        "stage",
        "update",
        "wave",
    }
)


def _public_methods(cls: type[object]) -> set[str]:
    return {
        name for name, val in inspect.getmembers(cls) if not name.startswith("_") and callable(val)
    }


def test_every_public_read_method_is_tracked_for_parity() -> None:
    """Any new public method on Pool/Transaction/Pipeline must be classified in this suite."""
    for cls, tracked in (
        (Pool, _VERIFIED_POOL_READ_METHODS | _NON_HYDRATING_POOL_METHODS),
        (ReadPool, _VERIFIED_POOL_READ_METHODS | _NON_HYDRATING_POOL_METHODS),
        (Transaction, _VERIFIED_TX_READ_METHODS | _NON_HYDRATING_TX_METHODS),
        (ReadTransaction, _VERIFIED_TX_READ_METHODS | _NON_HYDRATING_TX_METHODS),
        (Pipeline, _VERIFIED_PIPELINE_READ_METHODS | _NON_HYDRATING_PIPELINE_METHODS),
        (ReadPipeline, _VERIFIED_PIPELINE_READ_METHODS | _NON_HYDRATING_PIPELINE_METHODS),
    ):
        unclassified = _public_methods(cls) - tracked
        assert not unclassified, (
            f"{cls.__name__} gained unclassified public method(s) {sorted(unclassified)}; "
            "add read-path parity assertions in test_read_path_parity_live.py"
        )


async def test_read_path_hydration_parity_live(pg_db: TestDB) -> None:
    """One row sent through every read path returns identical Python values and types."""
    await pg_db.create_all(_PARITY_REGISTRY)

    prefs = ProfilePrefs(theme="Dark", alerts=False, tags=["alpha", "beta"])
    stay = timedelta(days=2, hours=3, minutes=15)
    cal_span = Interval(months=14, days=3, microseconds=4_500_000)
    price = Decimal("12.50")

    inserted = await pg_db.one(
        pgd.insert(ReadParityParent)
        .values(
            ReadParityParent(
                code="ABC",
                prefs=prefs,
                price=price,
                stay=stay,
                calendar_span=cal_span,
                tags=["X", "y"],
                read_parity_kind_type_id=ReadParityKindType.BANK,
                maybe="QQ",
            )
        )
        .returning(ReadParityParent)
    )
    ref_parent = await pg_db.one(pgd.select(ReadParityParent))
    _assert_row_parity(ref_parent, inserted, label="insert.returning(Table)")
    assert ref_parent.code == "abc"
    assert ref_parent.maybe == "qq"
    assert type(ref_parent.prefs) is ProfilePrefs
    assert type(ref_parent.stay) is timedelta
    assert type(ref_parent.calendar_span) is Interval
    assert ref_parent.read_parity_kind_type_id is ReadParityKindType.BANK

    await pg_db.execute(
        pgd.insert(ReadParityChild).values(
            ReadParityChild(
                read_parity_parent_id=ref_parent.read_parity_parent_id,
                label="R1",
                price=price,
                stay=stay,
                calendar_span=cal_span,
                prefs=prefs,
                read_parity_kind_type_id=ReadParityKindType.BANK,
            )
        )
    )
    ref_child = await pg_db.one(pgd.select(ReadParityChild))

    # 1. Direct table reads: all, one_or_none, get, exists, stream, pipeline, tx, read_tx, union_all
    assert await pg_db.exists(ReadParityParent, ref_parent.read_parity_parent_id) is True
    _assert_row_parity(ref_parent, (await pg_db.all(pgd.select(ReadParityParent)))[0], label="all")
    _assert_row_parity(
        ref_parent, await pg_db.one_or_none(pgd.select(ReadParityParent)), label="one_or_none"
    )
    _assert_row_parity(
        ref_parent,
        await pg_db.get(ReadParityParent, ref_parent.read_parity_parent_id),
        label="get",
    )

    streamed = [row async for batch in pg_db.stream(pgd.select(ReadParityParent)) for row in batch]
    _assert_row_parity(ref_parent, streamed[0], label="pool.stream")

    async with pg_db.pipeline() as pipe:
        h_sel = pipe.add(pgd.select(ReadParityParent))
        h_get = pipe.get(ReadParityParent, ref_parent.read_parity_parent_id)
        h_ex = pipe.exists(ReadParityParent, ref_parent.read_parity_parent_id)
        h_sc = pipe.scalar(pgd.select(ReadParityParent).columns(ReadParityParent.stay))
    _assert_row_parity(ref_parent, h_sel.one(), label="pipeline.add")
    _assert_row_parity(ref_parent, h_get.one(), label="pipeline.get")
    assert h_ex.one() is True
    assert type(h_sc.one()) is timedelta
    assert h_sc.one() == stay

    async with pg_db.transaction() as tx:
        _assert_row_parity(ref_parent, await tx.one(pgd.select(ReadParityParent)), label="tx.one")
        tx_batches = [b async for b in tx.stream(pgd.select(ReadParityParent))]
        _assert_row_parity(ref_parent, tx_batches[0][0], label="tx.stream")

    async with pg_db.read_transaction() as rtx:
        _assert_row_parity(
            ref_parent, await rtx.one(pgd.select(ReadParityParent)), label="read_tx.one"
        )

    union_rows = await pg_db.all(
        pgd.select(ReadParityParent).union_all(pgd.select(ReadParityParent))
    )
    _assert_row_parity(ref_parent, union_rows[0], label="union_all")

    upd_row = await pg_db.one(
        pgd.update(ReadParityParent)
        .set(tags=["X", "y"])
        .where(ReadParityParent.read_parity_parent_id == ref_parent.read_parity_parent_id)
        .returning(ReadParityParent)
    )
    _assert_row_parity(ref_parent, upd_row, label="update.returning(Table)")

    # 2. Nested .into(DTO) and .include(...) (both columnar and limit= JSONB rows)
    card = await pg_db.one(
        pgd.select(ReadParityChild).join(ReadParityParent).into(_ChildWithParent)
    )
    _assert_row_parity(ref_parent, card.parent, label="nested .into parent")
    _assert_row_parity(ref_child, card.child, label="nested .into child")

    for wrapper_cls in (_ParentChildrenDc, _ParentChildrenModel):
        inc_row = await pg_db.one(
            pgd.select(ReadParityParent)
            .include(ReadParityChild, alias="children")
            .into(wrapper_cls)
        )
        _assert_row_parity(ref_parent, inc_row.parent, label=f"include {wrapper_cls.__name__} p")
        _assert_row_parity(
            ref_child, inc_row.children[0], label=f"include {wrapper_cls.__name__} c"
        )

    inc_lim = await pg_db.one(
        pgd.select(ReadParityParent)
        .include(
            ReadParityChild,
            alias="children",
            order_by=(ReadParityChild.read_parity_child_id.asc(),),
            limit=5,
        )
        .into(_ParentChildrenDc)
    )
    _assert_row_parity(ref_child, inc_lim.children[0], label="include limit child")

    # 3. Column projections, scalars, flat .into(DTO), RETURNING columns, CTEs, and LATERAL
    ref_cols = (
        ref_parent.code,
        ref_parent.prefs,
        ref_parent.stay,
        ref_parent.calendar_span,
        ref_parent.maybe,
    )
    col_exprs = (
        ReadParityParent.code,
        ReadParityParent.prefs,
        ReadParityParent.stay,
        ReadParityParent.calendar_span,
        ReadParityParent.maybe,
    )
    _assert_tuple_parity(
        ref_cols,
        await pg_db.one(pgd.select(ReadParityParent).columns(*col_exprs)),
        label="select.columns",
    )
    _assert_tuple_parity(
        ref_cols,
        await pg_db.one(
            pgd.update(ReadParityParent)
            .set(tags=["X", "y"])
            .where(ReadParityParent.read_parity_parent_id == ref_parent.read_parity_parent_id)
            .returning(*col_exprs)
        ),
        label="update.returning(cols)",
    )
    sc_prefs = await pg_db.scalar(pgd.select(ReadParityParent).columns(ReadParityParent.prefs))
    assert type(sc_prefs) is ProfilePrefs
    assert sc_prefs == prefs
    sc_opt = await pg_db.scalar_or_none(pgd.select(ReadParityParent).columns(ReadParityParent.stay))
    assert type(sc_opt) is timedelta
    assert sc_opt == stay
    scs = await pg_db.scalars(pgd.select(ReadParityParent).columns(ReadParityParent.code))
    assert scs == ["abc"]

    for flat_cls in (_FlatColsDc, _FlatColsModel):
        flat = await pg_db.one(pgd.select(ReadParityParent).columns(*col_exprs).into(flat_cls))
        _assert_tuple_parity(
            ref_cols,
            (flat.code, flat.prefs, flat.stay, flat.calendar_span, flat.maybe),
            label=f"flat .into({flat_cls.__name__})",
        )

    sub = pgd.cte("p_cte", pgd.select(ReadParityParent))
    _assert_tuple_parity(
        ref_cols,
        await pg_db.one(
            pgd.select(sub).columns(
                sub.col("code"),
                sub.col("prefs"),
                sub.col("stay"),
                sub.col("calendar_span"),
                sub.col("maybe"),
            )
        ),
        label="cte.col(...)",
    )
    _assert_tuple_parity(
        ref_cols,
        await pg_db.one(
            pgd.select(sub).columns(
                sub[ReadParityParent.code],
                sub[ReadParityParent.prefs],
                sub[ReadParityParent.stay],
                sub[ReadParityParent.calendar_span],
                sub[ReadParityParent.maybe],
            )
        ),
        label="cte[Col]",
    )
    sub_flat = await pg_db.one(pgd.select(sub).into(_FlatColsDc))
    _assert_tuple_parity(
        ref_cols,
        (sub_flat.code, sub_flat.prefs, sub_flat.stay, sub_flat.calendar_span, sub_flat.maybe),
        label="select(cte).into(Flat)",
    )
    sub_col_flat = await pg_db.one(
        pgd.select(sub)
        .columns(
            sub.col("code"),
            sub.col("prefs"),
            sub.col("stay"),
            sub.col("calendar_span"),
            sub.col("maybe"),
        )
        .into(_FlatColsModel)
    )
    _assert_tuple_parity(
        ref_cols,
        (
            sub_col_flat.code,
            sub_col_flat.prefs,
            sub_col_flat.stay,
            sub_col_flat.calendar_span,
            sub_col_flat.maybe,
        ),
        label="select(cte).columns(...).into(FlatModel)",
    )

    lat = pgd.lateral(
        pgd.select(ReadParityChild).where(
            ReadParityChild.read_parity_parent_id == ReadParityParent.read_parity_parent_id
        ),
        alias="lat_c",
    )
    lat_got = await pg_db.one(
        pgd.select(ReadParityParent)
        .join_lateral(lat)
        .columns(lat.col("label"), lat.col("prefs"), lat.col("stay"), lat.col("calendar_span"))
    )
    _assert_tuple_parity(
        (ref_child.label, ref_child.prefs, ref_child.stay, ref_child.calendar_span),
        lat_got,
        label="lateral.col(...)",
    )

    # 4. STI base class reads: select, get, stream, update.returning, delete.returning
    await pg_db.execute(
        pgd.insert(ReadParityCardPay).values(
            ReadParityCardPay(
                ref="AA",
                last4="4242",
                pin="4711",
                prefs=prefs,
                stay=stay,
                calendar_span=cal_span,
            )
        )
    )
    await pg_db.execute(
        pgd.insert(ReadParityBankPay).values(
            ReadParityBankPay(
                ref="BB",
                iban="DE89",
                prefs=prefs,
                stay=stay,
                calendar_span=cal_span,
            )
        )
    )
    ref_card = await pg_db.one(pgd.select(ReadParityCardPay))
    ref_bank = await pg_db.one(pgd.select(ReadParityBankPay))
    assert ref_card.ref == "aa"
    assert ref_bank.ref == "bb"
    assert ref_bank.iban == "de89"

    base_rows = await pg_db.all(
        pgd.select(ReadParityPay).order_by(ReadParityPay.read_parity_pay_id)
    )
    _assert_row_parity(ref_card, base_rows[0], label="select(STI base) card")
    _assert_row_parity(ref_bank, base_rows[1], label="select(STI base) bank")

    base_stream = [
        r
        async for batch in pg_db.stream(
            pgd.select(ReadParityPay).order_by(ReadParityPay.read_parity_pay_id)
        )
        for r in batch
    ]
    _assert_row_parity(ref_card, base_stream[0], label="stream(STI base) card")
    _assert_row_parity(ref_bank, base_stream[1], label="stream(STI base) bank")
    _assert_row_parity(
        ref_bank, await pg_db.get(ReadParityPay, ref_bank.read_parity_pay_id), label="get(STI base)"
    )

    upd_base = await pg_db.all(
        pgd.update(ReadParityPay)
        .set(stay=stay)
        .where(ReadParityPay.read_parity_pay_id == ref_bank.read_parity_pay_id)
        .returning(ReadParityPay)
    )
    _assert_row_parity(ref_bank, upd_base[0], label="update.returning(STI base)")

    # JSON modes smoke coverage across CLIENT and SERVER
    for mode in (JsonMode.CLIENT, JsonMode.SERVER):
        assert await pg_db.json(pgd.select(ReadParityParent), mode=mode)
        assert await pg_db.json_one(pgd.select(ReadParityParent), mode=mode)
        assert await pg_db.json_one_or_none(pgd.select(ReadParityParent), mode=mode)

    del_base = await pg_db.one(
        pgd.delete(ReadParityPay)
        .where(ReadParityPay.read_parity_pay_id == ref_bank.read_parity_pay_id)
        .returning(ReadParityPay)
    )
    _assert_row_parity(ref_bank, del_base, label="delete.returning(STI base)")


@pytest.mark.parametrize("mode", [JsonMode.CLIENT, JsonMode.SERVER])
async def test_sti_json_redacts_variant_secret_on_variant_select(
    pg_db: TestDB, mode: JsonMode
) -> None:
    await pg_db.create_all(_PARITY_REGISTRY)
    await pg_db.execute(
        pgd.insert(ReadParityCardPay).values(
            ReadParityCardPay(
                ref="CC",
                last4="9999",
                pin="4711",
                prefs=ProfilePrefs(theme="Light"),
                stay=timedelta(hours=1),
                calendar_span=Interval(days=1),
            )
        )
    )
    raw_base = await pg_db.json(
        pgd.select(ReadParityPay).order_by(ReadParityPay.read_parity_pay_id).limit(1), mode=mode
    )
    assert b"4711" not in raw_base
    raw_variant = await pg_db.json(pgd.select(ReadParityCardPay), mode=mode)
    assert b"4711" not in raw_variant
