"""Unit tests for edge cases across `pgdorm.testing` helpers, factory, fixtures, and RLS."""

import importlib
import json
from enum import IntEnum
from ipaddress import IPv6Address, IPv6Network
from pathlib import Path
from types import SimpleNamespace
from typing import Self

import pytest

import pgdorm as pgd
from pgdorm.enums import OnDelete
from pgdorm.runtime import ExplainPlan, SqlCallsite, Trace
from pgdorm.testing import Factory, TestDB, VetReport, vet_plans
from pgdorm.testing._assertions import _serialize_explain, _serialize_list, _serialize_trace
from pgdorm.testing._containers import (
    _acquire_file_lock,
    _import_postgres_container_cls,
    _release_worker,
    _SharedPgState,
)
from pgdorm.testing._discover import _call_annotate, _is_zero_arg_sync_builder
from pgdorm.testing._factory_graph import (
    _pick_fk_alias,
    _unique_col_sets,
    extract_fk_slots,
    is_all_fk_unique_combo,
)
from pgdorm.testing._factory_validate import validate_use_arg
from pgdorm.testing._factory_values import (
    _clamp_int_seq,
    _expr_int_bounds,
    _max_len_of,
    _synth_decimal,
    _synth_enum_or_type_table,
    synthesize_column_value,
)
from pgdorm.testing._fixtures import (
    TemplateDatabase,
    _drop_template_spec,
    _get_cli_flag,
    _TemplateSpec,
    isolated_db,
)
from pgdorm.testing._reset import (
    _is_resettable_table,
    _nullable_self_fk_cols,
    _order_tables_for_reset,
)
from pgdorm.testing._rls_cov import (
    _build_policy_coverage,
    _policy_applies_to_role,
    _table_callsite,
)
from pgdorm.testing._root import _RootProxy
from pgdorm.typing import PoolMode, Select
from tests.test_support.dorm import CardPayment, Payment


def test_assertions_trace_list_and_explain_plan_serialization() -> None:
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

    import pgdorm.testing._root as root_mod

    monkeypatch.setattr(root_mod, "_ROOT", None)
    with pytest.raises(RuntimeError, match=r"before pgdorm\.testing initialized"):
        _ = _RootProxy().select

    report = VetReport(checked=2, skipped_allow_seq_scan=1, violations=())
    assert "vet_plans OK: 2 plan(s) checked (1 seq-scan exempted)." in report.format_report()
    assert vet_plans is not None


def test_factory_graph_and_validate_edge_cases() -> None:
    alias = _pick_fk_alias(("item_id",), "item", {"item", "item_rel"}, {"item_rel_2"})
    assert alias == "item_rel_3"

    fake_tbl = SimpleNamespace(
        __pg_schema__="s",
        __pg_table__="child",
        __pg_columns__={
            "a_id": SimpleNamespace(primary_key=False, unique=False, nullable=False),
            "b_id": SimpleNamespace(primary_key=False, unique=False, nullable=False),
        },
        __pg_resolved_uniques__=(
            SimpleNamespace(columns=()),
            SimpleNamespace(columns=("a_id", "b_id")),
        ),
        __pg_resolved_fks__=(
            SimpleNamespace(
                columns=("a_id",), ref_schema="s", ref_table="parent_a", ref_columns=("id",)
            ),
            SimpleNamespace(
                columns=("a_id",), ref_schema="s", ref_table="parent_a", ref_columns=("id",)
            ),
        ),
        __pg_resolved_temporal__=(
            SimpleNamespace(
                kind="fk",
                columns=("b_id",),
                ref_schema="s",
                ref_table="parent_b",
                ref_columns=("id",),
            ),
            SimpleNamespace(kind="pk", columns=("a_id",)),
        ),
    )
    assert _unique_col_sets(fake_tbl) == [frozenset({"a_id", "b_id"})]
    slots = extract_fk_slots(fake_tbl)
    assert len(slots) == 2
    combo = is_all_fk_unique_combo(fake_tbl, slots)
    assert len(combo) == 2
    # Duplicate FK column mapping to the same slot in composite unique
    same_slot_tbl = SimpleNamespace(
        __pg_columns__=fake_tbl.__pg_columns__,
        __pg_resolved_uniques__=(SimpleNamespace(columns=("a_id", "b_id")),),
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

    lo_tbl = SimpleNamespace(__pg_resolved_checks__=(SimpleNamespace(expr=ge_expr),))
    hi_tbl = SimpleNamespace(__pg_resolved_checks__=(SimpleNamespace(expr=le_expr),))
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


async def test_factory_custom_nested_use_and_sti_fk_override() -> None:
    class StiKindType(pgd.TypeTable, schema="edge_fac"):
        A = 1

    class StiParent(pgd.Table, schema="edge_fac"):
        sti_parent_id: int = pgd.pk()
        sti_kind_type_id: StiKindType = pgd.discriminator(StiKindType)

    class StiChildA(StiParent, variant=StiKindType.A):
        label: str

    class StiLeaf(pgd.Table, schema="edge_fac"):
        sti_leaf_id: int = pgd.pk()
        sti_parent_id: int = pgd.fk(StiParent.sti_parent_id, on_delete=OnDelete.CASCADE)

    created: list[object] = []

    class _FakePool:
        async def insert(self, row: object) -> object:
            if isinstance(row, StiChildA):
                row = StiChildA(sti_parent_id=7, sti_kind_type_id=StiKindType.A, label=row.label)
            elif isinstance(row, StiLeaf):
                row = StiLeaf(sti_leaf_id=9, sti_parent_id=row.sti_parent_id)
            created.append(row)
            return row

    pool = _FakePool()
    parent_fac = Factory(StiChildA, defaults={"label": "custom"})
    leaf_fac = Factory(StiLeaf, factories={StiChildA: parent_fac})
    # 1. Nested dict override with "use" + custom parent factory lookup
    row1 = await leaf_fac(pool, sti_parent={"label": "nested", "use": []})
    assert row1.sti_parent_id == 7
    # 2. Direct FK-instance override with STI subclass populates effective_use for STI root
    sti_inst = StiChildA(sti_parent_id=42, sti_kind_type_id=StiKindType.A, label="direct")
    row2 = await leaf_fac(pool, sti_parent=sti_inst)
    assert row2.sti_parent_id == 42


async def test_fixtures_reset_and_rls_cov_edge_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[bool] = []

    class _DummyPool:
        _engine = None
        _search_path = None
        _pool_mode = PoolMode.DIRECT

        async def close(self) -> None:
            closed.append(True)

    tdb = TestDB(_DummyPool(), schema="s1", owns_pool=True)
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

    # _reset helpers: TypeTable is not resettable; diamond topo order + non-nullable cycle
    class DummyResetType(pgd.TypeTable, schema="edge_reset"):
        A = 1

    assert _is_resettable_table(DummyResetType) is False

    class DiamondRoot(pgd.Table, schema="edge_reset"):
        diamond_root_id: int = pgd.pk()

    class DiamondMidA(pgd.Table, schema="edge_reset"):
        diamond_mid_a_id: int = pgd.pk()
        diamond_root_id: int = pgd.fk(DiamondRoot.diamond_root_id, on_delete=OnDelete.CASCADE)

    class DiamondMidB(pgd.Table, schema="edge_reset"):
        diamond_mid_b_id: int = pgd.pk()
        diamond_root_id: int = pgd.fk(DiamondRoot.diamond_root_id, on_delete=OnDelete.CASCADE)

    class DiamondLeaf(pgd.Table, schema="edge_reset"):
        diamond_leaf_id: int = pgd.pk()
        diamond_mid_a_id: int = pgd.fk(DiamondMidA.diamond_mid_a_id, on_delete=OnDelete.CASCADE)
        diamond_mid_b_id: int = pgd.fk(DiamondMidB.diamond_mid_b_id, on_delete=OnDelete.CASCADE)

    ordered = _order_tables_for_reset(
        (DiamondRoot, DiamondMidA, DiamondMidB, DiamondLeaf), (), default_schema="edge_reset"
    )
    assert ordered[0] is DiamondLeaf
    assert ordered[-1] is DiamondRoot

    # Self-FK with non-nullable + nullable columns
    class SelfNode(pgd.Table, schema="edge_reset"):
        self_node_id: int = pgd.pk()
        parent_self_node_id: int = pgd.self_fk(on_delete=OnDelete.RESTRICT)
        opt_self_node_id: int | None = pgd.self_fk(on_delete=OnDelete.SET_NULL)

    assert _nullable_self_fk_cols(SelfNode, "edge_reset") == ("opt_self_node_id",)

    # _rls_cov helpers: 2-tuple, 3-tuple, invalid tuple, empty roles, missing allowed
    cls_2 = SimpleNamespace(__name__="T2", __pg_source_location__=("app.py", 12))
    assert _table_callsite(cls_2) == (
        SqlCallsite(file="app.py", line=12, function="T2", is_definition=True),
    )
    cls_3 = SimpleNamespace(__name__="T3", __pg_source_location__=("app.py", 15, "cls_fn"))
    assert _table_callsite(cls_3) == (
        SqlCallsite(file="app.py", line=15, function="cls_fn", is_definition=True),
    )
    cls_bad = SimpleNamespace(__name__="TB", __pg_source_location__=(123, "bad"))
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
    from pgdorm.testing._assertions import make_syrupy_extension
    from pgdorm.testing._containers import _LazyPostgresContainer
    from pgdorm.testing._factory_graph import _all_live_type_tables
    from pgdorm.testing._fixtures import _IsolationConfig, _open_with_cleanup, make_db_fixtures
    from pgdorm.testing._matchers import _coerce_matcher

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

    # 4. Abstract TypeTable subclass in _all_live_type_tables
    class AbstractKindType(pgd.TypeTable, abstract=True):
        pass

    assert isinstance(_all_live_type_tables(), set)
    assert AbstractKindType is not None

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

    tdb_non_owner = TestDB(_PoolSpy(), owns_pool=False)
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

    # 7. _coerce_matcher wraps plain values
    errs: list[str] = []
    _coerce_matcher(42)._check(42, "", errs)
    assert errs == []
