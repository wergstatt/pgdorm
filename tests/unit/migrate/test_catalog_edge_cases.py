"""Unit tests for catalog canonicalization, introspection, normalization, and snapshots."""

import importlib
from dataclasses import dataclass
from types import TracebackType
from typing import Any, ClassVar, Self, cast

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.migrate.enums import (
    GrantTargetKind,
    IndexOrder,
    PartitionStrategy,
    PolicyCmd,
    Privilege,
)
from tests.test_support.dorm import Region

pytestmark = pytest.mark.unit


class _DummySavepoint:
    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None


class _StubPipeHandle:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[object, ...]]:
        return self._rows


class _StubCanonPipeline:
    def __init__(self, *, fail_on_enqueue: bool = False) -> None:
        self._fail_on_enqueue = fail_on_enqueue

    def _enqueue(self, _stmt: object, _compiled: object, *, with_handle: bool = True) -> None:
        _ = with_handle
        if self._fail_on_enqueue:
            raise RuntimeError("fast path unavailable")

    def add(self, _stmt: object) -> _StubPipeHandle:
        return _StubPipeHandle([])

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None


class _StubCanonTx:
    def __init__(self, *, fail_substrs: tuple[str, ...]) -> None:
        self._fail_substrs = fail_substrs

    def savepoint(self) -> _DummySavepoint:
        return _DummySavepoint()

    async def _execute_ddl(self, ddl: object) -> None:
        sql = str(getattr(ddl, "sql", ""))
        if any(tok in sql for tok in self._fail_substrs):
            raise RuntimeError(f"rejected ddl: {sql}")

    def pipeline(self, *, commit: bool = False) -> _StubCanonPipeline:
        return _StubCanonPipeline(fail_on_enqueue=commit)


class _StubCanonTxCtx:
    def __init__(self, tx: _StubCanonTx) -> None:
        self._tx = tx

    async def __aenter__(self) -> _StubCanonTx:
        return self._tx

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None


class _StubCanonPool:
    def __init__(self, *, fail_substrs: tuple[str, ...]) -> None:
        self._fail_substrs = fail_substrs

    def transaction(self, *, options: pgd.TxOptions | None = None) -> _StubCanonTxCtx:
        _ = options
        return _StubCanonTxCtx(_StubCanonTx(fail_substrs=self._fail_substrs))


class _StubRbacPipeline:
    def __init__(self, responses: list[list[tuple[object, ...]]]) -> None:
        self._responses = list(responses)

    def add(self, _stmt: object) -> _StubPipeHandle:
        rows = self._responses.pop(0) if self._responses else []
        return _StubPipeHandle(rows)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None


class _StubPipelineOnlyTx:
    def __init__(self, responses: list[list[tuple[object, ...]]]) -> None:
        self._responses = responses

    def pipeline(self) -> _StubRbacPipeline:
        return _StubRbacPipeline(self._responses)


@dataclass(frozen=True)
class _StubGrant:
    kind: str
    schema_name: str = "core"
    privileges: tuple[Privilege, ...] = (Privilege.SELECT,)


@dataclass(frozen=True)
class _StubPoolSearchPath:
    search_path: object = None


async def test_canon_fallback_handles_temp_table_and_policy_retry_failures() -> None:
    canon_mod: Any = importlib.import_module("pgdorm.migrate._catalog._canon")
    canon_mod.clear_canon_cache()

    tbl_no_pol = pgdm.TableSnapshot(
        name="custom_item",
        schema="core",
        columns=(pgdm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),),
        primary_key_columns=("id",),
    )
    snap_table_fail = pgdm.SchemaSnapshot(schema="core", tables={"custom_item": tbl_no_pol})
    pool_table_fail = _StubCanonPool(fail_substrs=("CREATE TEMPORARY TABLE", "CREATE TEMP TABLE"))
    res_table_fail = await canon_mod.canonicalize_snapshot_with_pg(pool_table_fail, snap_table_fail)
    assert res_table_fail.tables["custom_item"] == tbl_no_pol

    tbl_with_pol = pgdm.TableSnapshot(
        name="secure_item",
        schema="core",
        columns=(pgdm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),),
        primary_key_columns=("id",),
        indexes=(pgdm.IndexSnapshot(name="ix_secure_item_id", columns=("id",)),),
        rls_enabled=True,
        policies=(
            pgdm.PolicySnapshot(
                name="pol_deny",
                cmd=PolicyCmd.SELECT,
                using_sql="id > 0",
            ),
        ),
    )
    snap_pol_fail = pgdm.SchemaSnapshot(schema="core", tables={"secure_item": tbl_with_pol})
    pool_pol_fail = _StubCanonPool(fail_substrs=("CREATE INDEX", "CREATE POLICY"))
    res_pol_fail = await canon_mod.canonicalize_snapshot_with_pg(pool_pol_fail, snap_pol_fail)
    assert res_pol_fail.tables["secure_item"].policies[0].using_sql == "id > 0"
    canon_mod.clear_canon_cache()


async def test_canon_rows_opclasses_packing_and_fallback_appliers() -> None:
    canon_rows: Any = importlib.import_module("pgdorm.migrate._catalog._canon")

    assert canon_rows.can_canon_index_opclasses((), has_pg_trgm=True, using="hnsw") is False
    assert (
        canon_rows.can_canon_index_opclasses((None, "gin_trgm_ops"), has_pg_trgm=True, using="gin")
        is True
    )
    assert (
        canon_rows.can_canon_index_opclasses(
            ("vector_cosine_ops",), has_pg_trgm=True, using="btree"
        )
        is False
    )

    packed = canon_rows.pack_canon_rows(
        attr_rows=[("t1", 1, "col_a", "")],
        ad_rows=[("t1", 1, None)],
        con_rows=[("t1", "ck_a", None)],
        idx_rows=[
            (
                "t1",
                "ix_a",
                False,
                False,
                ["fillfactor=80"],
                "CREATE INDEX ix_a ON pg_temp.t1 USING btree (col_a)",
            )
        ],
        pol_rows=[],
    )
    assert packed.attrdefs == {}
    assert packed.checks == {}
    assert packed.indexes["t1"]["ix_a"].storage_params == (("fillfactor", "80"),)

    tbl = pgdm.TableSnapshot(
        name="t1",
        schema="core",
        columns=(pgdm.ColumnSnapshot(name="col_a", pg_type="text"),),
        checks=(
            pgdm.CheckSnapshot(name="ck_missing", expr_sql="col_a <> ''"),
            pgdm.CheckSnapshot(name="ck_non_check", expr_sql="length(col_a) > 0"),
            pgdm.CheckSnapshot(
                name="ck_unenforced",
                expr_sql="(col_a <> '') AND (length(col_a) > 1)",
                enforced=False,
                validated=False,
            ),
        ),
        excludes=(
            pgdm.ExcludeSnapshot(name="ex_no_where", using="gist", elements=(("col_a", "="),)),
            pgdm.ExcludeSnapshot(
                name="ex_with_where",
                using="gist",
                elements=(("col_a", "="),),
                where_sql="(col_a <> '')",
            ),
        ),
        policies=(pgdm.PolicySnapshot(name="pol_missing", using_sql="true"),),
    )
    assert canon_rows.apply_canon_to_table(tbl, None, packed, {}) == tbl
    assert canon_rows._table_needs_canon(
        pgdm.TableSnapshot(
            name="t_ex",
            columns=(pgdm.ColumnSnapshot(name="a", pg_type="text"),),
            excludes=(
                pgdm.ExcludeSnapshot(
                    name="ex_w", using="gist", elements=(("a", "="),), where_sql="a <> ''"
                ),
            ),
        )
    )
    temp_ddl = canon_rows.build_temp_table_ddl("t1", tbl)
    assert "_pgd_exw_1" in temp_ddl.sql

    non_check_rows = canon_rows.CanonRows(
        attrs={},
        attrdefs={},
        checks={
            "t1": {
                "ck_non_check": "NOT A CHECK DEF",
                "ck_unenforced": "CHECK ((col_a <> ''::text) AND (length(col_a) > 1)) NOT ENFORCED",
                "_pgd_exw_1": "CHECK ((col_a <> ''::text))",
            }
        },
        indexes={},
        policies={},
    )
    applied = canon_rows.apply_canon_to_table(tbl, "t1", non_check_rows, {})
    assert applied.checks[0] == tbl.checks[0]
    assert applied.checks[1] == tbl.checks[1]
    assert applied.checks[2].expr_sql == "(col_a <> ''::text) AND (length(col_a) > 1)"
    assert applied.excludes[0].where_sql is None
    assert applied.excludes[1].where_sql == "col_a <> ''"
    assert applied.policies == tbl.policies

    # Canon cache evicts cleanly when exceeding 256 entries.
    canon_rows.clear_canon_cache()
    for i in range(260):
        canon_rows._TABLE_CANON_CACHE[f"k_{i}"] = tbl
    assert len(canon_rows._TABLE_CANON_CACHE) == 260
    pool_ok = _StubCanonPool(fail_substrs=())
    await canon_rows.canonicalize_snapshot_with_pg(
        pool_ok, pgdm.SchemaSnapshot(schema="core", tables={"t1": tbl})
    )
    assert len(canon_rows._TABLE_CANON_CACHE) == 1
    canon_rows.clear_canon_cache()


async def test_from_pg_empty_schemas_and_seed_target_filtering() -> None:
    from_pg: Any = importlib.import_module("pgdorm.migrate._catalog._from_pg")

    empty = await from_pg.introspect_schemas(_StubPipelineOnlyTx([]), ())
    assert empty == pgdm.SchemaSnapshot(schema="public", schemas=(), tables={})

    targets = from_pg._collect_seed_targets([int, str], {"region"}, prim="core", multi=False)
    assert targets == []

    seed_handles = from_pg._enqueue_seed_queries(_StubRbacPipeline([]), [("region", Region)])
    assert seed_handles == []


async def test_from_pg_objects_acl_parsing_and_runner_dispatch() -> None:
    from_pg_objects = importlib.import_module("pgdorm.migrate._catalog._from_pg_objects")

    assert from_pg_objects.parse_acl_item("no_equals_sign") == ("PUBLIC", ())

    default_grants = from_pg_objects._parse_default_acl_grants(
        [
            ("core", "f", ["app_reader=X/owner"]),
            ("core", "r", ["other_role=r/owner", "app_reader=/owner"]),
        ],
        {"app_reader"},
    )
    assert default_grants == []

    roles, grants = from_pg_objects._parse_roles_and_grants_rows(
        [
            [("app_reader",), ("app_team",)],
            [("app_team", "app_reader"), ("app_team", "untracked_role")],
            [("core", ["app_reader=U/owner"])],
            [],
            [],
        ],
        target_rels=(),
        tracked_roles=frozenset({"app_reader", "app_team"}),
    )
    assert [(r.name, r.members) for r in roles] == [
        ("app_reader", ()),
        ("app_team", ("app_reader",)),
    ]
    assert len(grants) == 1
    assert grants[0].target_kind is GrantTargetKind.SCHEMA

    # Also cover include_default_acl=False branch.
    assert (
        len(
            from_pg_objects._build_role_and_grant_selects(
                ("core",), frozenset({"app_reader"}), include_default_acl=False
            )
        )
        == 4
    )

    # str extensions and str roles work in snapshot_from_tables and MigrationApp.plan_offline.
    str_snap = pgdm.snapshot_from_tables(
        Region, schema="core", extensions=("pg_trgm",), roles=("app_reader",)
    )
    assert "pg_trgm" in str_snap.extensions
    assert [r.name for r in str_snap.roles] == ["app_reader"]
    app_with_ext = pgdm.MigrationApp(pgd.Registry(Region), extensions=("pg_trgm",))
    ext_plan = app_with_ext.plan_offline(from_empty=True)
    assert any(isinstance(op, pgdm.CreateExtension) and op.name == "pg_trgm" for op in ext_plan.ops)


def test_from_pg_parse_index_fk_type_policy_and_partition_edge_cases() -> None:
    parse_mod = importlib.import_module("pgdorm.migrate._catalog._from_pg_parse")

    assert parse_mod.as_int("42") == 42

    ix_orders = parse_mod.parse_indexdef(
        "CREATE INDEX ix_ord ON core.t USING btree (a DESC NULLS LAST, b ASC NULLS FIRST, c DESC)",
        name="ix_ord",
        unique=False,
        valid=True,
        nulls_not_distinct=False,
        reloptions=None,
    )
    assert ix_orders.column_orders == (
        IndexOrder.DESC_NULLS_LAST,
        IndexOrder.ASC_NULLS_FIRST,
        IndexOrder.DESC,
    )

    ix_unparsed = parse_mod.parse_indexdef(
        "UNPARSEABLE DDL",
        name="ix_bad",
        unique=True,
        valid=False,
        nulls_not_distinct=False,
        reloptions=None,
    )
    assert ix_unparsed == pgdm.IndexSnapshot(name="ix_bad", columns=(), unique=True, valid=False)

    assert parse_mod._qualify_live_type("app.status_enum[]", "app") == "app.status_enum[]"

    pols = parse_mod._parse_policies(
        [("public", "t", "p_empty_roles", "PERMISSIVE", [], "ALL", None, None)]
    )
    assert pols[0].roles == ("PUBLIC",)

    att_map = {1: "tenant_id", 2: "created_at"}
    assert parse_mod._parse_partition((1, "r", [1, 2]), att_map) == pgdm.PartitionSnapshot(
        strategy=PartitionStrategy.RANGE, columns=("tenant_id", "created_at")
    )
    assert parse_mod._parse_partition((1, "l", "{1}", "LIST"), att_map) == pgdm.PartitionSnapshot(
        strategy=PartitionStrategy.LIST, columns=("tenant_id",)
    )
    assert parse_mod._parse_partition((1, "h", "2", "HASH ()"), att_map) == pgdm.PartitionSnapshot(
        strategy=PartitionStrategy.HASH, columns=("created_at",)
    )

    bad_fk_row = (1, "fk_broken", "f", [1], 2, [1], True, True, False, False, False, "NO REF")
    tbl = parse_mod.build_live_table(
        parse_mod.LiveTableInputs(
            rel=(1, "core", "events", "r", "p", False, False, False),
            rel_attrs=[(1, 1, "tenant_id", "integer", True, "", "", None, None, "pg_catalog")],
            rel_cons=[bad_fk_row],
            rel_idxs=[],
            part_row=None,
            ad_map={},
        )
    )
    assert tbl.primary_key_name is None
    assert tbl.foreign_keys == ()


def test_from_tables_and_rbac_edge_cases() -> None:
    from_tables = importlib.import_module("pgdorm.migrate._catalog._from_tables")
    rbac_mod = importlib.import_module("pgdorm.migrate._catalog._from_tables")

    from pgdorm.model import TableInfo

    class _EmptyTypeTableStub:
        __pg_meta__: ClassVar[TableInfo] = TableInfo(is_type_table=True, codes={})

    assert from_tables._extract_type_seeds(_EmptyTypeTableStub) == ()

    with pytest.raises(TypeError, match="Expected a Table class"):
        pgdm.snapshot_from_tables(cast(Any, int), schema="core")

    reg = pgd.Registry(Region)
    with pytest.raises(TypeError, match="not mixed arguments"):
        pgdm.snapshot_from_tables(Region, reg, schema="core")

    ignored_snap = pgdm.snapshot_from_tables(cast(Any, object()), schema="core")
    assert ignored_snap.tables == {}

    role_all_schema = pgd.Role(
        "schema_admin",
        grants=(
            pgd.Grant.schema("core", privileges=(Privilege.ALL,), include_sequences=False),
            pgd.Grant(
                kind="table",
                schema_name="core",
                table_name="region",
                privileges=(Privilege.SELECT,),
                include_schema=False,
            ),
        ),
    )
    snap = pgdm.snapshot_from_tables(
        Region,
        schema="core",
        roles=(role_all_schema, pgdm.RoleSnapshot(name="team_group", members=("schema_admin",))),
        grants=cast(
            Any,
            (
                pgdm.GrantSnapshot(
                    role="PUBLIC",
                    target_kind=GrantTargetKind.SCHEMA,
                    schema="core",
                    privileges=(Privilege.USAGE,),
                ),
                pgdm.GrantSnapshot(
                    role="auditor",
                    target_kind=GrantTargetKind.TABLE,
                    schema="core",
                    table="region",
                    privileges=(Privilege.SELECT,),
                ),
                object(),
            ),
        ),
    )
    role_map = {r.name: r.members for r in snap.roles}
    assert role_map["team_group"] == ("schema_admin",)
    assert "auditor" in role_map
    assert "PUBLIC" not in role_map

    schema_admin_grants = [
        g
        for g in snap.grants
        if g.role == "schema_admin" and g.target_kind is GrantTargetKind.SCHEMA
    ]
    assert schema_admin_grants[0].privileges == (Privilege.CREATE, Privilege.USAGE)

    assert rbac_mod._expand_role_grant("r", _StubGrant(kind="unknown"), (), "core") == []


def test_norm_sql_and_norm_types_edge_cases() -> None:
    norm_sql = importlib.import_module("pgdorm.migrate._catalog._norm_types")
    norm_types = importlib.import_module("pgdorm.migrate._catalog._norm_types")

    assert norm_sql.consume_quoted("'unterminated", 0, "'", escape_backslash=False) == 13
    assert norm_sql.split_top_level_commas("") == []
    assert norm_sql.split_top_level_commas("a, ") == ["a"]

    with pytest.raises(ValueError, match="Unable to parse EXCLUDE"):
        norm_sql.parse_exclude_condef("CHECK (x > 0)")
    with pytest.raises(ValueError, match="Unable to parse EXCLUDE"):
        norm_sql.parse_exclude_condef("EXCLUDE USING gist (room_id WITH =")
    with pytest.raises(ValueError, match="Invalid EXCLUDE element"):
        norm_sql.parse_exclude_condef("EXCLUDE USING gist (room_id)")

    assert norm_types.normalize_pg_type("timetz(3)") == "time(3) with time zone"
    assert norm_types.can_canon_index_opclasses((), has_pg_trgm=True, using="hnsw") is False
    assert norm_types.normalize_collation("pg_catalog.default") is None
    assert norm_types.normalize_on_delete("set default (col_a)") == "SET DEFAULT (col_a)"
    assert norm_types.normalize_on_delete("custom action") == "CUSTOM ACTION"


def test_pooler_search_path_string_tuple_and_blank_inputs() -> None:
    pooler_mod = importlib.import_module("pgdorm.migrate._catalog._pooler")

    assert pooler_mod.pooler_search_path("core", extra_schemas=("ops",)) == "core, ops, public"
    assert pooler_mod.pooler_search_path(_StubPoolSearchPath(("core", "ops"))) == {
        "search_path": "core,ops,public"
    }
    assert pooler_mod.pooler_search_path(_StubPoolSearchPath(None)) == {}


def test_snapshot_validation_serialization_and_schema_all_grant_hash() -> None:
    snap_parts = importlib.import_module("pgdorm.migrate._catalog._snap_parts")

    with pytest.raises(ValueError, match="Invalid IndexOrder value"):
        pgdm.IndexSnapshot.from_dict(
            {"name": "ix_a", "columns": ["a"], "column_orders": ["SIDEWAYS"]}
        )
    with pytest.raises(TypeError, match="Expected sequence for 'opclasses'"):
        pgdm.IndexSnapshot.from_dict({"name": "ix_a", "columns": ["a"], "opclasses": "gin_ops"})

    with pytest.raises(KeyError, match="name"):
        pgdm.ColumnSnapshot.from_dict({"pg_type": "text"})
    with pytest.raises(TypeError, match="Expected sequence of strings"):
        pgdm.UniqueSnapshot.from_dict({"name": "uq_a", "columns": [123]})
    with pytest.raises(TypeError, match="using must be an IndexMethod"):
        pgdm.IndexSnapshot(name="ix_a", columns=("a",), using="   ")

    col = pgdm.ColumnSnapshot(name="id", pg_type="int4")
    assert snap_parts.to_json_value({"col": col}) == {"col": col.to_dict()}

    with pytest.raises(TypeError, match="Expected sequence for 'policies'"):
        pgdm.TableSnapshot.from_dict({"name": "t", "policies": "not_a_seq"})
    with pytest.raises(TypeError, match="Expected mapping or string in 'policies'"):
        pgdm.TableSnapshot.from_dict({"name": "t", "policies": [123]})

    role_dict = pgdm.RoleSnapshot(name="grp", members=("alice",)).to_dict()
    assert role_dict == {"name": "grp", "members": ["alice"]}

    with pytest.raises(TypeError, match="Expected sequence for 'privileges'"):
        pgdm.GrantSnapshot.from_dict(
            {
                "role": "app",
                "target_kind": "schema",
                "schema": "public",
                "privileges": "USAGE",
            }
        )

    snap_all = pgdm.SchemaSnapshot(
        schema="public",
        grants=(
            pgdm.GrantSnapshot(
                role="app",
                target_kind=GrantTargetKind.SCHEMA,
                schema="public",
                privileges=(Privilege.ALL,),
            ),
        ),
    )
    snap_explicit = pgdm.SchemaSnapshot(
        schema="public",
        grants=(
            pgdm.GrantSnapshot(
                role="app",
                target_kind=GrantTargetKind.SCHEMA,
                schema="public",
                privileges=(Privilege.CREATE, Privilege.USAGE),
            ),
        ),
    )
    assert snap_all.canonical_hash() == snap_explicit.canonical_hash()

    period_fk = pgdm.FkSnapshot(
        name="fk_slot_period",
        columns=("room_id", "during"),
        ref_table="room_slot",
        ref_columns=("room_id", "during"),
        enforced=False,
        period=True,
    )
    non_period_fk = pgdm.FkSnapshot(
        name="fk_slot_period",
        columns=("room_id", "during"),
        ref_table="room_slot",
        ref_columns=("room_id", "during"),
        period=False,
    )
    tbl_period = pgdm.TableSnapshot(name="booking", foreign_keys=(period_fk,))
    tbl_plain = pgdm.TableSnapshot(name="booking", foreign_keys=(non_period_fk,))
    assert (
        pgdm.SchemaSnapshot(schema="public", tables={"booking": tbl_period}).canonical_hash()
        != pgdm.SchemaSnapshot(schema="public", tables={"booking": tbl_plain}).canonical_hash()
    )


async def test_canon_fallback_index_and_empty_temp_branches() -> None:
    canon_mod = importlib.import_module("pgdorm.migrate._catalog._canon")
    idx_plain = pgdm.IndexSnapshot(name="ix_plain", columns=("id",))
    idx_trgm = pgdm.IndexSnapshot(
        name="ix_trgm", columns=("bio",), using="gin", opclasses=("gin_trgm_ops",)
    )
    idx_expr = pgdm.IndexSnapshot(name="ix_expr", columns=(), exprs=("lower(bio)",))
    tbl = pgdm.TableSnapshot(
        name="t_fb",
        columns=(
            pgdm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="bio", pg_type="text", default_sql="''"),
        ),
        primary_key_columns=("id",),
        indexes=(idx_plain, idx_trgm, idx_expr),
    )
    snap = pgdm.SchemaSnapshot(schema="public", tables={"t_fb": tbl})

    _, _, _, ok_idx = await canon_mod._run_fallback_canon(
        cast(Any, _StubCanonPool(fail_substrs=("INDEX",))), snap, has_trgm=False
    )
    assert ok_idx is False

    tnames, _, _, ok_all = await canon_mod._run_fallback_canon(
        cast(Any, _StubCanonPool(fail_substrs=("CREATE",))), snap, has_trgm=False
    )
    assert tnames == {}
    assert ok_all is False

    # pack_canon_rows policy USING vs None handling + _table_needs_canon check/policy gate
    packed = canon_mod.pack_canon_rows(
        [],
        [],
        [],
        [],
        [("t1", "p_using", "a > 0", None), ("t1", "p_check", None, "b > 0")],
    )
    assert packed.policies["t1"]["p_using"] == ("a > 0", None)
    assert packed.policies["t1"]["p_check"] == (None, "b > 0")

    plain_tbl = pgdm.TableSnapshot(
        name="t_plain",
        columns=(pgdm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),),
        primary_key_columns=("id",),
    )
    chk_tbl = pgdm.TableSnapshot(
        name="t_chk",
        columns=(pgdm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),),
        primary_key_columns=("id",),
        checks=(pgdm.CheckSnapshot(name="ck_id", expr_sql="id > 0"),),
    )
    assert canon_mod._table_needs_canon(plain_tbl) is False
    assert canon_mod._table_needs_canon(chk_tbl) is True

    # _record_single_constraint parses ctype=='f' as FK and ignores unknown constraint types
    parse_mod = importlib.import_module("pgdorm.migrate._catalog._from_pg_parse")
    acc = parse_mod._ConstraintAccum()
    fk_row = (
        0,
        "fk_parent",
        "f",
        [1],
        None,
        None,
        True,
        True,
        False,
        False,
        False,
        "FOREIGN KEY (parent_id) REFERENCES core.parent(id)",
    )
    parse_mod._record_single_constraint(acc, fk_row, {1: "parent_id"})
    parse_mod._record_single_constraint(
        acc,
        (0, "trig_c", "t", [1], None, None, True, True, False, False, False, "TRIGGER"),
        {1: "parent_id"},
    )
    assert len(acc.fks) == 1
    assert acc.fks[0].name == "fk_parent"

    # IndexSnapshot canonical hash omits all-None opclasses but includes real opclasses
    ix_none_opc = pgdm.IndexSnapshot(name="ix_o", columns=("bio",), opclasses=(None,))
    ix_empty_opc = pgdm.IndexSnapshot(name="ix_o", columns=("bio",), opclasses=())
    ix_real_opc = pgdm.IndexSnapshot(name="ix_o", columns=("bio",), opclasses=("gin_trgm_ops",))
    h_none = pgdm.SchemaSnapshot(
        schema="public", tables={"t": pgdm.TableSnapshot(name="t", indexes=(ix_none_opc,))}
    ).canonical_hash()
    h_empty = pgdm.SchemaSnapshot(
        schema="public", tables={"t": pgdm.TableSnapshot(name="t", indexes=(ix_empty_opc,))}
    ).canonical_hash()
    h_real = pgdm.SchemaSnapshot(
        schema="public", tables={"t": pgdm.TableSnapshot(name="t", indexes=(ix_real_opc,))}
    ).canonical_hash()
    assert h_none == h_empty
    assert h_real != h_empty

    # build_temp_table_ddl emits enforced CHECK constraints for exclude where_sql predicates
    ex_tbl = pgdm.TableSnapshot(
        name="t_ex",
        columns=(
            pgdm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),
            pgdm.ColumnSnapshot(name="active", pg_type="boolean", nullable=False),
        ),
        primary_key_columns=("id",),
        excludes=(
            pgdm.ExcludeSnapshot(
                name="ex_active",
                using="gist",
                elements=(("id", "="),),
                where_sql="active IS TRUE",
            ),
        ),
    )
    ex_ddl = canon_mod.build_temp_table_ddl("_tmp_ex", ex_tbl)
    assert "CONSTRAINT _pgd_exw_0 CHECK (active IS TRUE)" in ex_ddl.sql
    assert "NOT ENFORCED" not in ex_ddl.sql
