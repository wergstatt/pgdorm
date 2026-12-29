"""Unit tests for edge cases across `pgdorm.testing` helpers, factory, fixtures, and RLS."""

import importlib
import json
from enum import IntEnum
from ipaddress import IPv6Address, IPv6Network
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self, cast

import pytest

import pgdorm as pgd
from pgdorm.model import TableInfo
from pgdorm.runtime import ExplainPlan, SqlCallsite, Trace
from pgdorm.testing import Factory, TestDB, VetReport, assert_sql_cov, vet_plans
from pgdorm.typing import PoolMode, Select, SqlCoverageReport, SqlQueryCoverage
from tests.test_support.dorm import (
    Booking,
    CardPayment,
    Dormitory,
    Payment,
    Room,
    RoomAssignment,
    Species,
)


def _mod(name: str) -> Any:
    return importlib.import_module(name)


_assert_mod = _mod("pgdorm.testing._assertions")
_ctr_mod = _mod("pgdorm.testing._containers")
_disc_mod = _mod("pgdorm.testing._discover")
_fg_mod = _mod("pgdorm.testing._factory_graph")
_fv_mod = _mod("pgdorm.testing._factory_values")
_fval_mod = _mod("pgdorm.testing._factory_values")
_fix_mod = _mod("pgdorm.testing._fixtures")
_mat_mod = _mod("pgdorm.testing._matchers")
_rst_mod = _mod("pgdorm.testing._fixtures")
_rls_mod = _mod("pgdorm.testing._rls_cov")
_root_mod = _mod("pgdorm.testing._root")
_tpl_mod = _mod("pgdorm.testing._template")

_serialize_explain = _assert_mod._serialize_explain
_serialize_list = _assert_mod._serialize_list
_serialize_trace = _assert_mod._serialize_trace
_acquire_file_lock = _ctr_mod._acquire_file_lock
_import_postgres_container_cls = _ctr_mod._import_postgres_container_cls
_release_worker = _ctr_mod._release_worker
_SharedPgState = _ctr_mod._SharedPgState
_call_annotate = _disc_mod._call_annotate
_is_zero_arg_sync_builder = _disc_mod._is_zero_arg_sync_builder
_pick_fk_alias = _fg_mod._pick_fk_alias
_unique_col_sets = _fg_mod._unique_col_sets
extract_fk_slots = _fg_mod.extract_fk_slots
is_all_fk_unique_combo = _fg_mod.is_all_fk_unique_combo
validate_use_arg = _fv_mod.validate_use_arg
_clamp_int_seq = _fval_mod._clamp_int_seq
_expr_int_bounds = _fval_mod._expr_int_bounds
_max_len_of = _fval_mod._max_len_of
_synth_decimal = _fval_mod._synth_decimal
_synth_enum_or_type_table = _fval_mod._synth_enum_or_type_table
synthesize_column_value = _fval_mod.synthesize_column_value
TemplateDatabase = _fix_mod.TemplateDatabase
_drop_template_spec = _tpl_mod._drop_template_spec
_get_cli_flag = _fix_mod._get_cli_flag
_TemplateSpec = _fix_mod._TemplateSpec
isolated_db = _fix_mod.isolated_db
_is_resettable_table = _rst_mod._is_resettable_table
_nullable_self_fk_cols = _rst_mod._nullable_self_fk_cols
_order_tables_for_reset = _rst_mod._order_tables_for_reset
_build_policy_coverage = _rls_mod._build_policy_coverage
_policy_applies_to_role = _rls_mod._policy_applies_to_role
_table_callsite = _rls_mod._table_callsite
_RootProxy = _root_mod._RootProxy


def test_assertions_trace_list_and_explain_plan_serialization() -> None:
    fmt_diff = _assert_mod._format_sql_mismatch("SELECT 1", "SELECT 2\nFROM t")
    assert "-SELECT 1\n+SELECT 2\n" in fmt_diff
    fmt_ws = _assert_mod._format_sql_mismatch("SELECT\n  1\n", "SELECT\n  1")
    assert "(differs only in line endings or trailing newline)" in fmt_ws

    err_q = SqlQueryCoverage(
        shape_hash="deadbeef00000001",
        sql="SELECT 1",
        executions=1,
        probe_errors=("syntax error in probe",),
    )
    err_report = SqlCoverageReport(queries=(err_q,))
    with pytest.raises(AssertionError, match="SQL coverage probe errors"):
        assert_sql_cov(err_report, fail_under=0.0)

    # Cross-module duplicate table fallback in resolve_parent_table (when same_mod is empty)
    orig_all = _fg_mod._all_live_tables
    _fg_mod._all_live_tables = lambda: [Dormitory, Dormitory]
    try:
        other_child = type("_CrossModChild", (), {"__pg_meta__": Dormitory.__pg_meta__})
        other_child.__module__ = "other_synthetic_module"
        assert (
            _fg_mod.resolve_parent_table(
                cast(Any, other_child), Dormitory.__pg_meta__.schema, Dormitory.__pg_meta__.table
            )
            is Dormitory
        )
    finally:
        _fg_mod._all_live_tables = orig_all

    empty_trace = Trace()
    assert _serialize_trace(empty_trace) == "Trace(rtts=0, statements=0, flushes=[])"
    assert _serialize_list([], "") == "[]"

    raw_json = json.dumps(
        [
            {
                "Plan": {
                    "Node Type": "ModifyTable",
                    "Operation": "Merge",
                    "Relation Name": "guest",
                    "Plans": [
                        {
                            "Node Type": "Nested Loop",
                            "Join Type": "Left",
                            "Parent Relationship": "Outer",
                            "Plans": [
                                {
                                    "Node Type": "Index Scan",
                                    "Scan Direction": "Backward",
                                    "Index Name": "ix_guest_email",
                                    "Relation Name": "guest",
                                    "Parent Relationship": "Inner",
                                    "Sort Key": ["last_name DESC", "guest_id"],
                                    "Index Cond": "(email = $1)",
                                    "Filter": "(active IS TRUE)",
                                },
                                {
                                    "Node Type": "Seq Scan",
                                    "Relation Name": "stage_feed",
                                },
                            ],
                        }
                    ],
                }
            }
        ]
    )
    plan = ExplainPlan("MERGE INTO desk.guest USING stage_feed", raw_json)
    rendered = _serialize_explain(plan)
    assert "ModifyTable (Merge) on guest" in rendered
    assert "-> [Outer] Nested Loop (Left)" in rendered
    assert "Index Scan using ix_guest_email on guest [Backward]" in rendered
    assert "sort_key: [last_name DESC, guest_id]" in rendered
    assert "index_cond: (email = $1)" in rendered
    assert "filter: (active IS TRUE)" in rendered
    assert "-> Seq Scan on stage_feed" in rendered


def test_containers_import_state_and_release_edge_cases(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with monkeypatch.context() as mp:
        mp.setattr(importlib, "import_module", lambda _name: SimpleNamespace())
        with pytest.raises(ImportError, match="testcontainers"):
            _import_postgres_container_cls()

    with pytest.raises(TypeError, match="Malformed shared PostgreSQL state JSON"):
        _SharedPgState.from_json(json.dumps({"dsn": 123, "owner": "master", "workers": []}))

    lock = _acquire_file_lock(tmp_path / "pg.lock")
    missing_state = tmp_path / "missing_state.json"
    # Non-owner release when state file is absent
    _release_worker(missing_state, lock, worker_id="gw1", stop_fn=None)
    # Owner release when state file is absent
    stopped: list[bool] = []
    _release_worker(missing_state, lock, worker_id="master", stop_fn=lambda: stopped.append(True))
    assert stopped == [True]


def test_discover_root_and_vet_report_edge_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _call_annotate(None, 1) is None

    def variadic(*args: object, **kwargs: object) -> Select[Payment]:
        del args, kwargs
        return pgd.select(Payment)

    assert _is_zero_arg_sync_builder(variadic) is True

    monkeypatch.setattr(_root_mod, "_ROOT", None)
    with pytest.raises(RuntimeError, match=r"before pgdorm\.testing initialized"):
        _ = _RootProxy().select

    report = VetReport(checked=2, skipped_allow_seq_scan=1, violations=())
    assert "vet_plans OK: 2 plan(s) checked (1 seq-scan exempted)." in report.format_report()
    assert vet_plans is not None


def test_factory_graph_and_validate_edge_cases() -> None:
    alias = _pick_fk_alias(("item_id",), "item", {"item", "item_rel"}, {"item_rel_2"})
    assert alias == "item_rel_3"

    fake_cols = {
        "a_id": SimpleNamespace(primary_key=False, unique=False, nullable=False),
        "b_id": SimpleNamespace(primary_key=False, unique=False, nullable=False),
    }
    fake_tbl = SimpleNamespace(
        __pg_meta__=TableInfo(
            schema="s",
            table="child",
            columns=fake_cols,  # ty: ignore[invalid-argument-type]
            resolved_uniques=(  # ty: ignore[invalid-argument-type]
                SimpleNamespace(columns=()),
                SimpleNamespace(columns=("a_id", "b_id")),
            ),
            resolved_fks=(  # ty: ignore[invalid-argument-type]
                SimpleNamespace(
                    columns=("a_id",), ref_schema="s", ref_table="parent_a", ref_columns=("id",)
                ),
                SimpleNamespace(
                    columns=("a_id",), ref_schema="s", ref_table="parent_a", ref_columns=("id",)
                ),
            ),
            resolved_temporal=(  # ty: ignore[invalid-argument-type]
                SimpleNamespace(
                    kind="fk",
                    columns=("b_id",),
                    ref_schema="s",
                    ref_table="parent_b",
                    ref_columns=("id",),
                ),
                SimpleNamespace(kind="pk", columns=("a_id",), ref_table=None),
            ),
        ),
    )
    assert _unique_col_sets(fake_tbl) == [frozenset({"a_id", "b_id"})]
    slots = extract_fk_slots(fake_tbl)
    assert len(slots) == 2
    combo = is_all_fk_unique_combo(fake_tbl, slots)
    assert len(combo) == 2
    # Duplicate FK column mapping to the same slot in composite unique
    same_slot_tbl = SimpleNamespace(
        __pg_meta__=TableInfo(
            columns=fake_cols,  # ty: ignore[invalid-argument-type]
            resolved_uniques=(SimpleNamespace(columns=("a_id", "b_id")),),  # ty: ignore[invalid-argument-type]
        ),
    )
    multi_col_slot = SimpleNamespace(columns=("a_id", "b_id"))
    assert len(is_all_fk_unique_combo(same_slot_tbl, (multi_col_slot,))) == 1

    # STI subclass instance registers both concrete subtype and STI root in validate_use_arg
    cp = CardPayment(booking_id=1, amount=10, card_last4="4242")
    validated = validate_use_arg([cp])
    assert CardPayment in validated
    assert Payment in validated


def test_factory_values_edge_cases() -> None:
    class _EmptyEnum(IntEnum):
        pass

    assert _max_len_of(SimpleNamespace(max_length=12, pg_type="text")) == 12
    assert _max_len_of(SimpleNamespace(max_length=None, pg_type="varchar(bad)")) is None
    assert _synth_decimal("numeric(10)", 3) == _synth_decimal("numeric", 3)
    assert _synth_enum_or_type_table(SimpleNamespace(py_type=_EmptyEnum)) is None

    ge_expr = SimpleNamespace(
        negated=None, left=SimpleNamespace(name="score"), right=SimpleNamespace(value=10), op=">="
    )
    gt_expr = SimpleNamespace(
        negated=None, left=SimpleNamespace(name="score"), right=SimpleNamespace(value=10), op=">"
    )
    le_expr = SimpleNamespace(
        negated=None, left=SimpleNamespace(name="score"), right=SimpleNamespace(value=5), op="<="
    )
    lt_expr = SimpleNamespace(
        negated=None, left=SimpleNamespace(name="score"), right=SimpleNamespace(value=5), op="<"
    )
    assert _expr_int_bounds(ge_expr, "score") == (10, None)
    assert _expr_int_bounds(gt_expr, "score") == (11, None)
    assert _expr_int_bounds(le_expr, "score") == (None, 5)
    assert _expr_int_bounds(lt_expr, "score") == (None, 4)

    lo_tbl = SimpleNamespace(
        __pg_meta__=TableInfo(resolved_checks=(SimpleNamespace(expr=ge_expr),))  # ty: ignore[invalid-argument-type]
    )
    hi_tbl = SimpleNamespace(
        __pg_meta__=TableInfo(resolved_checks=(SimpleNamespace(expr=le_expr),))  # ty: ignore[invalid-argument-type]
    )
    assert _clamp_int_seq(lo_tbl, "score", 1) == 10
    assert _clamp_int_seq(hi_tbl, "score", 9) == -3

    v6_addr = synthesize_column_value(
        lo_tbl,
        SimpleNamespace(name="ip", py_type=IPv6Address, pg_type="inet"),
        2,
    )
    v6_net = synthesize_column_value(
        lo_tbl,
        SimpleNamespace(name="net", py_type=IPv6Network, pg_type="cidr"),
        2,
    )
    assert v6_addr == IPv6Address("2001:db8::2")
    assert v6_net == IPv6Network("2001:db8:2::/48")


async def test_factory_custom_nested_use_and_sti_fk_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[object] = []

    class _FakePool:
        async def insert(self, row: object) -> object:
            if isinstance(row, CardPayment):
                row = CardPayment(
                    payment_id=7,
                    booking_id=row.booking_id,
                    amount=row.amount,
                    card_last4=row.card_last4,
                )
            elif isinstance(row, Dormitory):
                object.__setattr__(row, "dormitory_id", 9)
            created.append(row)
            return row

    pool = _FakePool()
    parent_fac = Factory(
        CardPayment, defaults={"booking_id": 1, "amount": 50, "card_last4": "4242"}
    )
    # Exercise custom parent factory lookup, nested dict "use", and STI FK-instance override
    # using Dormitory's real Payment/CardPayment STI hierarchy (0 local tables!).
    fak_slot = _fg_mod.FkSlot(
        alias="pay",
        columns=("region_id",),
        ref_schema=Payment.__pg_schema__,
        ref_table=Payment.__pg_table__,
        ref_columns=("payment_id",),
        required=True,
        is_self=False,
        is_unique_fk=False,
    )
    dorm_fac = Factory(Dormitory, factories={CardPayment: parent_fac})
    monkeypatch.setattr(dorm_fac, "_slots", (fak_slot,))
    monkeypatch.setattr(dorm_fac, "_slot_by_alias", {"pay": fak_slot})
    row1 = await dorm_fac(cast(Any, pool), pay={"card_last4": "9999", "use": []})
    assert row1.region_id == 7
    sti_inst = CardPayment(payment_id=42, booking_id=1, amount=10, card_last4="1234")
    row2 = await dorm_fac(cast(Any, pool), pay=sti_inst)
    assert row2.region_id == 42


async def test_fixtures_reset_and_rls_cov_edge_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[bool] = []

    class _DummyPool:
        _engine = None
        _search_path = None
        _pool_mode = PoolMode.DIRECT

        async def close(self) -> None:
            closed.append(True)

    tdb = TestDB(cast(Any, _DummyPool()), schema="s1", owns_pool=True)
    await tdb.close()
    assert closed == [True]

    # _get_cli_flag: non-callable, raising, returning None
    assert _get_cli_flag(object(), "--x", "fallback") == "fallback"
    bad_cfg = SimpleNamespace(getoption=lambda _f: (_ for _ in ()).throw(ValueError("bad")))
    assert _get_cli_flag(bad_cfg, "--x", "fallback") == "fallback"
    none_cfg = SimpleNamespace(getoption=lambda _f: None)
    assert _get_cli_flag(none_cfg, "--x", "fallback") == "fallback"

    # _drop_template_spec no-op when can_create_db is False
    spec_noop = _TemplateSpec(
        dsn="postgresql://u:p@h/db",
        tables=(),
        setup=None,
        pool_mode=PoolMode.DIRECT,
        template_name=None,
        can_create_db=False,
    )
    await _drop_template_spec(spec_noop)

    # isolated_db & TemplateDatabase under PoolMode.TRANSACTION (skips DIRECT create_database)
    class _FakeAdminPool:
        _engine = None
        _search_path = None
        _pool_mode = PoolMode.TRANSACTION

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def close(self) -> None:
            return None

        async def create_schema(self, _name: str) -> None:
            return None

        async def drop_schema(self, _name: str, **_kw: object) -> None:
            return None

        def stats(self) -> object:
            return SimpleNamespace(connections_in_use=0)

    async def _fake_connect(*_a: object, **_kw: object) -> _FakeAdminPool:
        return _FakeAdminPool()

    monkeypatch.setattr(pgd.Pool, "connect", staticmethod(_fake_connect))
    async with isolated_db("postgresql://u:p@h/db", pool_mode=PoolMode.TRANSACTION) as iso:
        assert iso.schema is not None
    async with TemplateDatabase("postgresql://u:p@h/db", pool_mode=PoolMode.TRANSACTION) as tpl:
        assert tpl.name is None

    # _reset helpers: TypeTable is not resettable; Dormitory diamond topo order + self-FK columns
    assert _is_resettable_table(Species) is False

    ordered = _order_tables_for_reset(
        (Dormitory, Room, Booking, RoomAssignment), (), default_schema="desk"
    )
    assert ordered[0] is RoomAssignment
    assert ordered[-1] is Dormitory

    # Self-FK with non-nullable + nullable columns (using synthetic metadata, 0 local tables)
    fake_self = SimpleNamespace(
        __pg_meta__=TableInfo(
            schema="edge_reset",
            table="self_node",
            resolved_fks=(  # ty: ignore[invalid-argument-type]
                SimpleNamespace(
                    columns=("parent_self_node_id", "opt_self_node_id"),
                    ref_schema="edge_reset",
                    ref_table="self_node",
                ),
            ),
            columns={
                "parent_self_node_id": SimpleNamespace(nullable=False),
                "opt_self_node_id": SimpleNamespace(nullable=True),
            },  # ty: ignore[invalid-argument-type]
        ),
    )
    assert _nullable_self_fk_cols(fake_self, "edge_reset") == ("opt_self_node_id",)

    # _rls_cov helpers: 2-tuple, 3-tuple, invalid tuple, empty roles, missing allowed
    cls_2 = SimpleNamespace(__name__="T2", __pg_meta__=TableInfo(source_location=("app.py", 12)))
    assert _table_callsite(cls_2) == (
        SqlCallsite(file=Path("app.py"), line=12, function="T2", is_definition=True),
    )
    cls_3 = SimpleNamespace(
        __name__="T3",
        __pg_meta__=TableInfo(source_location=("app.py", 15, "cls_fn")),  # ty: ignore[invalid-argument-type]
    )
    assert _table_callsite(cls_3) == (
        SqlCallsite(file=Path("app.py"), line=15, function="cls_fn", is_definition=True),
    )
    cls_bad = SimpleNamespace(
        __name__="TB",
        __pg_meta__=TableInfo(source_location=(123, "bad")),  # ty: ignore[invalid-argument-type]
    )
    assert _table_callsite(cls_bad) == ()
    assert _policy_applies_to_role(SimpleNamespace(roles=()), "any_role") is True
    _, missing = _build_policy_coverage(
        SimpleNamespace(name="p1", using_sql="true"),
        "s.t",
        (),
        allowed_cnt=0,
        filtered_cnt=1,
    )
    assert any("missing `allowed` row" in m for m in missing)


async def test_additional_testing_helper_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    make_syrupy_extension = _assert_mod.make_syrupy_extension
    _LazyPostgresContainer = _ctr_mod._LazyPostgresContainer
    _all_live_type_tables = _fg_mod._all_live_type_tables
    _IsolationConfig = _fix_mod._IsolationConfig
    _open_with_cleanup = _tpl_mod._open_with_cleanup
    make_db_fixtures = _fix_mod.make_db_fixtures
    _coerce_matcher = _mat_mod._coerce_matcher

    # 1. Syrupy missing AmberSnapshotExtension -> ImportError
    with monkeypatch.context() as mp:
        mp.setattr(importlib, "import_module", lambda _name: SimpleNamespace())
        with pytest.raises(ImportError, match="syrupy"):
            make_syrupy_extension()

    # 2. _LazyPostgresContainer queued call, attribute proxy, and __exit__
    events: list[str] = []

    class _FakeContainer:
        custom_attr = "ok"

        def __init__(self, image: str, **_kw: object) -> None:
            events.append(f"init:{image}")

        def with_env(self, k: str, v: str) -> _FakeContainer:
            events.append(f"env:{k}={v}")
            return self

        def get_connection_url(self) -> str:
            return "postgresql://u:p@localhost/db"

        def __exit__(self, *args: object) -> None:
            events.append("exit")

    lazy = _LazyPostgresContainer(
        cls=_FakeContainer,
        image="postgres:19",
        username="u",
        password="p",
        dbname="db",
        command=None,
    )
    lazy.with_env("TZ", "UTC")
    assert lazy.custom_attr == "ok"
    assert lazy.get_connection_url() == "postgresql://u:p@localhost/db"
    assert lazy.custom_attr == "ok"
    lazy.__exit__(None, None, None)
    assert events == ["init:postgres:19", "env:TZ=UTC", "exit"]

    # 3. _is_zero_arg_sync_builder rejects async function
    async def _async_builder() -> Select[Payment]:
        return pgd.select(Payment)

    assert _is_zero_arg_sync_builder(_async_builder) is False

    # 4. Abstract TypeTable (empty __pg_table__) skipped in _all_live_type_tables
    abs_tt = type("AbsTypeTable", (), {"__pg_meta__": TableInfo(table="")})
    with monkeypatch.context() as mp:
        mp.setattr(_fg_mod, "_walk_subclasses", lambda _root: [Species, abs_tt])
        assert (Species.__pg_schema__, Species.__pg_table__) in _all_live_type_tables()

    # 5. _max_len_of varchar(N) fallback and _synth_decimal non-digit scale
    assert _max_len_of(SimpleNamespace(max_length=None, pg_type="varchar(12)")) == 12
    assert _synth_decimal("numeric(10,bad)", 3) == _synth_decimal("numeric", 3)

    # 6. TestDB(owns_pool=False).close(), _open_with_cleanup keep_on_failure, _drop_template_spec,
    # and make_db_fixtures non-callable getbasetemp
    dropped: list[str] = []

    class _PoolSpy:
        _engine = None
        _search_path = None
        _pool_mode = PoolMode.DIRECT

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def close(self) -> None:
            return None

        async def drop_database(self, name: str, **_kw: object) -> None:
            dropped.append(name)

        def stats(self) -> object:
            return SimpleNamespace(connections_in_use=0)

    tdb_non_owner = TestDB(cast(Any, _PoolSpy()), owns_pool=False)
    await tdb_non_owner.close()

    cleaned: list[bool] = []

    async def _get_pool() -> _PoolSpy:
        return _PoolSpy()

    async def _cleanup() -> None:
        cleaned.append(True)

    cfg = _IsolationConfig(keep_on_failure=True, check_leaks=False, is_failed=lambda: True)
    async with _open_with_cleanup(
        _get_pool(),
        cfg,
        dsn="postgresql://u:p@h/db",
        schema=None,
        label="lbl",
        run_setup=False,
        cleanup=_cleanup,
    ):
        pass
    assert cleaned == []
    with pytest.raises(RuntimeError, match="boom"):
        async with _open_with_cleanup(
            _get_pool(),
            cfg,
            dsn="postgresql://u:p@h/db",
            schema=None,
            label="lbl",
            run_setup=False,
            cleanup=_cleanup,
        ):
            raise RuntimeError("boom")
    assert cleaned == []

    async def _connect_spy(*_a: object, **_kw: object) -> _PoolSpy:
        return _PoolSpy()

    monkeypatch.setattr(pgd.Pool, "connect", staticmethod(_connect_spy))
    await _drop_template_spec(
        _TemplateSpec(
            dsn="postgresql://u:p@h/db",
            tables=(),
            setup=None,
            pool_mode=PoolMode.DIRECT,
            template_name="tpl_drop_me",
            can_create_db=True,
        )
    )
    assert dropped == ["tpl_drop_me"]

    fixtures = make_db_fixtures()
    pg_dsn_fn = getattr(fixtures["pg_dsn"], "__wrapped__", None) or getattr(
        fixtures["pg_dsn"], "_fixture_function", None
    )
    if callable(pg_dsn_fn):
        gen = pg_dsn_fn(SimpleNamespace(getbasetemp="nope"), SimpleNamespace(config=None))
        with pytest.raises(TypeError, match="getbasetemp is not callable"):
            next(gen)

    # 7. _coerce_matcher wraps plain values & contains() handles unhashable keys safely
    errs: list[str] = []
    _coerce_matcher(42)._check(42, "", errs)
    assert errs == []
    matchers_m = _mod("pgdorm.testing._matchers")
    assert matchers_m._contains_matches({"a": 1}, [1]) is False
    assert errs == []
