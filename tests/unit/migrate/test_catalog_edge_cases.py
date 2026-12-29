"""Unit tests for catalog canonicalization, introspection, normalization, and snapshots."""

import importlib
from collections.abc import Callable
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


class _AsyncCtx:
    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, _t: type[BaseException] | None, _e: BaseException | None, _tb: TracebackType | None
    ) -> None:
        return None


class _StubHandle:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[object, ...]]:
        return self._rows


class _StubPipeline(_AsyncCtx):
    def __init__(
        self, *, fail_enqueue: bool = False, responses: list[list[tuple[object, ...]]] | None = None
    ) -> None:
        self._fail, self._responses = fail_enqueue, list(responses or ())

    def _enqueue(self, _s: object, _c: object, *, with_handle: bool = True) -> None:
        if self._fail:
            raise RuntimeError("fast path unavailable")

    def add(self, _s: object) -> _StubHandle:
        return _StubHandle(self._responses.pop(0) if self._responses else [])


class _StubTx(_AsyncCtx):
    def __init__(
        self,
        *,
        fail_substrs: tuple[str, ...] = (),
        responses: list[list[tuple[object, ...]]] | None = None,
    ) -> None:
        self._fail, self._responses = fail_substrs, responses

    def savepoint(self) -> _AsyncCtx:
        return _AsyncCtx()

    async def _execute_ddl(self, ddl: object) -> None:
        sql = str(getattr(ddl, "sql", ""))
        if any(tok in sql for tok in self._fail):
            raise RuntimeError(f"rejected ddl: {sql}")

    def pipeline(self, *, commit: bool = False) -> _StubPipeline:
        return _StubPipeline(fail_enqueue=commit, responses=self._responses)


class _StubCanonPool:
    def __init__(self, *, fail_substrs: tuple[str, ...]) -> None:
        self._fail = fail_substrs

    def transaction(self, *, options: pgd.TxOptions | None = None) -> Any:
        tx = _StubTx(fail_substrs=self._fail)

        class _Ctx:
            async def __aenter__(self) -> _StubTx:
                return tx

            async def __aexit__(self, *_a: object) -> None:
                return None

        return _Ctx()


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
    canon_mod._TABLE_CANON_CACHE.clear()
    tbl_no_pol = pgdm.TableSnapshot(
        name="custom_item",
        schema="core",
        columns=(pgdm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),),
        primary_key_columns=("id",),
    )
    snap_fail = pgdm.SchemaSnapshot(schema="core", tables={"custom_item": tbl_no_pol})
    res_fail = await canon_mod.canonicalize_snapshot_with_pg(
        _StubCanonPool(fail_substrs=("CREATE TEMPORARY TABLE", "CREATE TEMP TABLE")), snap_fail
    )
    assert res_fail.tables["custom_item"] == tbl_no_pol

    tbl_pol = pgdm.TableSnapshot(
        name="secure_item",
        schema="core",
        columns=(pgdm.ColumnSnapshot(name="id", pg_type="integer", primary_key=True),),
        primary_key_columns=("id",),
        indexes=(pgdm.IndexSnapshot(name="ix_secure_item_id", columns=("id",)),),
        rls_enabled=True,
        policies=(pgdm.PolicySnapshot(name="pol_deny", cmd=PolicyCmd.SELECT, using_sql="id > 0"),),
    )
    res_pol = await canon_mod.canonicalize_snapshot_with_pg(
        _StubCanonPool(fail_substrs=("CREATE INDEX", "CREATE POLICY")),
        pgdm.SchemaSnapshot(schema="core", tables={"secure_item": tbl_pol}),
    )
    assert res_pol.tables["secure_item"].policies[0].using_sql == "id > 0"
    canon_mod._TABLE_CANON_CACHE.clear()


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
    assert "_pgd_exw_1" in canon_rows.build_temp_table_ddl("t1", tbl).sql

    applied = canon_rows.apply_canon_to_table(
        tbl,
        "t1",
        canon_rows.CanonRows(
            attrs={},
            attrdefs={},
            checks={
                "t1": {
                    "ck_non_check": "NOT A CHECK DEF",
                    "ck_unenforced": (
                        "CHECK ((col_a <> ''::text) AND (length(col_a) > 1)) NOT ENFORCED"
                    ),
                    "_pgd_exw_1": "CHECK ((col_a <> ''::text))",
                }
            },
            indexes={},
            policies={},
        ),
        {},
    )
    assert applied.checks[0] == tbl.checks[0]
    assert applied.checks[1] == tbl.checks[1]
    assert applied.checks[2].expr_sql == "(col_a <> ''::text) AND (length(col_a) > 1)"
    assert applied.excludes[0].where_sql is None
    assert applied.excludes[1].where_sql == "col_a <> ''"
    assert applied.policies == tbl.policies

    canon_rows._TABLE_CANON_CACHE.clear()
    max_sz = canon_rows._CANON_CACHE_MAX_SIZE
    for i in range(max_sz):
        canon_rows._TABLE_CANON_CACHE[f"k_{i}"] = tbl
    await canon_rows.canonicalize_snapshot_with_pg(
        _StubCanonPool(fail_substrs=()), pgdm.SchemaSnapshot(schema="core", tables={"t1": tbl})
    )
    assert len(canon_rows._TABLE_CANON_CACHE) == max_sz
    assert "k_0" not in canon_rows._TABLE_CANON_CACHE
    assert "k_1" in canon_rows._TABLE_CANON_CACHE
    canon_rows._TABLE_CANON_CACHE.clear()


async def test_from_pg_empty_schemas_and_objects_acl_parsing() -> None:
    from_pg: Any = importlib.import_module("pgdorm.migrate._catalog._from_pg")
    from_pg_objects = importlib.import_module("pgdorm.migrate._catalog._from_pg_objects")

    assert await from_pg.introspect_schemas(_StubTx(responses=[]), ()) == pgdm.SchemaSnapshot(
        schema="public", schemas=(), tables={}
    )
    assert from_pg._collect_seed_targets([int, str], {"region"}, prim="core", multi=False) == []
    assert from_pg._enqueue_seed_queries(_StubPipeline(responses=[]), [("region", Region)]) == []

    assert from_pg_objects.parse_acl_item("no_equals_sign") == ("PUBLIC", ())
    assert (
        from_pg_objects._parse_default_acl_grants(
            [
                ("core", "f", ["app_reader=X/owner"]),
                ("core", "r", ["other_role=r/owner", "app_reader=/owner"]),
            ],
            {"app_reader"},
        )
        == []
    )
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
    assert (
        len(
            from_pg_objects._build_role_and_grant_selects(
                ("core",), frozenset({"app_reader"}), include_default_acl=False
            )
        )
        == 5
    )

    str_snap = pgdm.snapshot_from_tables(
        Region, schema="core", extensions=("pg_trgm",), roles=("app_reader",)
    )
    assert "pg_trgm" in str_snap.extensions
    assert [r.name for r in str_snap.roles] == ["app_reader"]
    ext_plan = pgdm.MigrationApp(pgd.Registry(Region), extensions=("pg_trgm",)).plan_offline(
        from_empty=True
    )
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
    # Column names containing/matching sort keywords never trigger false DESC/NULLS FIRST parsing
    ix_kw_asc = parse_mod.parse_indexdef(
        'CREATE INDEX ix_kw ON core.t USING btree (description, "desc", "nulls first", '
        "lower(description), lower(\"desc\") ASC, (description || ' desc') ASC NULLS LAST)",
        name="ix_kw",
        unique=False,
        valid=True,
        nulls_not_distinct=False,
        reloptions=None,
    )
    assert ix_kw_asc.columns == (
        "description",
        "desc",
        "nulls first",
        "expr_3",
        "expr_4",
        "expr_5",
    )
    assert ix_kw_asc.column_orders == ()
    ix_kw_ord = parse_mod.parse_indexdef(
        'CREATE INDEX ix_kw2 ON core.t USING btree (description DESC, "desc" DESC NULLS LAST, '
        '"nulls first" NULLS FIRST, lower("nulls first") DESC NULLS FIRST)',
        name="ix_kw2",
        unique=False,
        valid=True,
        nulls_not_distinct=False,
        reloptions=None,
    )
    assert ix_kw_ord.columns == ("description", "desc", "nulls first", "expr_3")
    assert ix_kw_ord.column_orders == (
        IndexOrder.DESC,
        IndexOrder.DESC_NULLS_LAST,
        IndexOrder.ASC_NULLS_FIRST,
        IndexOrder.DESC,
    )
    # Plain boolean WHERE without parens, NOT flag, expressions with commas/quotes, INCLUDE,
    # NULLS NOT DISTINCT, WITH, TABLESPACE, opclass, and sort orders all parse accurately.
    ix_plain_bool = parse_mod.parse_indexdef(
        "CREATE UNIQUE INDEX ix_tpl ON public.label USING btree (title) WHERE template",
        name="ix_tpl",
        unique=True,
        valid=True,
        nulls_not_distinct=False,
        reloptions=None,
    )
    assert ix_plain_bool.columns == ("title",)
    assert ix_plain_bool.where_sql == "template"

    ix_full = parse_mod.parse_indexdef(
        "CREATE UNIQUE INDEX ix_full ON public.label USING btree "
        "(lower(coalesce(title, 'a, b) WHERE c')) text_pattern_ops DESC NULLS LAST, "
        '"my col" ASC NULLS FIRST) '
        "INCLUDE (extra, \"x,y\") NULLS NOT DISTINCT WITH (fillfactor='70') "
        "TABLESPACE pg_default WHERE (NOT flag)",
        name="ix_full",
        unique=True,
        valid=True,
        nulls_not_distinct=True,
        reloptions=["fillfactor=70"],
    )
    assert ix_full.columns == ("expr_0", "my col")
    assert ix_full.opclasses == ("text_pattern_ops", None)
    assert ix_full.column_orders == (IndexOrder.DESC_NULLS_LAST, IndexOrder.ASC_NULLS_FIRST)
    assert ix_full.include == ("extra", "x,y")
    assert ix_full.where_sql == "NOT flag"
    assert ix_full.storage_params == (("fillfactor", "70"),)

    for bad_ddl in (
        "UNPARSEABLE DDL",
        "CREATE INDEX ix_bad ON public.t USING btree (a",
        "CREATE INDEX ix_bad ON public.t USING btree ()",
        "CREATE INDEX ix_bad ON public.t USING btree (a) UNKNOWN_TAIL",
    ):
        with pytest.raises(pgdm.MigrationError, match="Unable to parse index definition"):
            parse_mod.parse_indexdef(
                bad_ddl,
                name="ix_bad",
                unique=True,
                valid=False,
                nulls_not_distinct=False,
                reloptions=None,
            )
    assert parse_mod._qualify_live_type("app.status_enum[]", "app") == "app.status_enum[]"
    assert parse_mod._parse_policies(
        [("public", "t", "p_empty_roles", "PERMISSIVE", [], "ALL", None, None)]
    )[0].roles == ("PUBLIC",)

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
    with pytest.raises(pgdm.MigrationError, match="Unable to parse foreign key definition"):
        parse_mod.build_live_table(
            parse_mod.LiveTableInputs(
                rel=(1, "core", "events", "r", "p", False, False, False),
                rel_attrs=[(1, 1, "tenant_id", "integer", True, "", "", None, None, "pg_catalog")],
                rel_cons=[bad_fk_row],
                rel_idxs=[],
                part_row=None,
                ad_map={},
            )
        )
    tbl = parse_mod.build_live_table(
        parse_mod.LiveTableInputs(
            rel=(1, "core", "events", "r", "p", False, False, False),
            rel_attrs=[(1, 1, "tenant_id", "integer", True, "", "", None, None, "pg_catalog")],
            rel_cons=[],
            rel_idxs=[],
            part_row=None,
            ad_map={},
        )
    )
    assert tbl.primary_key_name is None
    assert tbl.foreign_keys == ()

    acc = parse_mod._ConstraintAccum()
    parse_mod._record_single_constraint(
        acc,
        (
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
        ),
        {1: "parent_id"},
    )
    parse_mod._record_single_constraint(
        acc,
        (0, "trig_c", "t", [1], None, None, True, True, False, False, False, "TRIGGER"),
        {1: "parent_id"},
    )
    assert len(acc.fks) == 1
    assert acc.fks[0].name == "fk_parent"


def test_from_tables_rbac_norm_pooler_and_canon_fallback_branches() -> None:
    from_tables = importlib.import_module("pgdorm.migrate._catalog._from_tables")
    norm_types = importlib.import_module("pgdorm.migrate._catalog._norm_types")
    pooler_mod = importlib.import_module("pgdorm.migrate._catalog._pooler")
    from pgdorm.model import TableInfo

    class _EmptyTypeTableStub:
        __pg_meta__: ClassVar[TableInfo] = TableInfo(is_type_table=True, codes={})

    assert from_tables._extract_type_seeds(_EmptyTypeTableStub) == ()
    with pytest.raises(TypeError, match="Expected a Table class"):
        pgdm.snapshot_from_tables(cast(Any, int), schema="core")
    with pytest.raises(TypeError, match="not mixed arguments"):
        pgdm.snapshot_from_tables(Region, pgd.Registry(Region), schema="core")
    assert pgdm.snapshot_from_tables(cast(Any, object()), schema="core").tables == {}

    role_all = pgd.Role(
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
        roles=(role_all, pgdm.RoleSnapshot(name="team_group", members=("schema_admin",))),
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
    assert next(
        g
        for g in snap.grants
        if g.role == "schema_admin" and g.target_kind is GrantTargetKind.SCHEMA
    ).privileges == (Privilege.CREATE, Privilege.USAGE)

    assert norm_types.consume_quoted("'unterminated", 0, "'", escape_backslash=False) == 13
    assert norm_types.split_top_level_commas("") == []
    assert norm_types.split_top_level_commas("a, ") == ["a"]
    for bad, match in [
        ("CHECK (x > 0)", "Unable to parse EXCLUDE"),
        ("EXCLUDE USING gist (room_id WITH =", "Unable to parse EXCLUDE"),
        ("EXCLUDE USING gist (room_id)", "Invalid EXCLUDE element"),
    ]:
        with pytest.raises(ValueError, match=match):
            norm_types.parse_exclude_condef(bad)
    assert norm_types.normalize_pg_type("timetz(3)") == "time(3) with time zone"
    assert norm_types.can_canon_index_opclasses((), has_pg_trgm=True, using="hnsw") is False
    assert norm_types.normalize_collation("pg_catalog.default") is None
    assert norm_types.normalize_on_delete("set default (col_a)") == "SET DEFAULT (col_a)"
    assert norm_types.normalize_on_delete("custom action") == "CUSTOM ACTION"
    assert pooler_mod.pooler_search_path("core", extra_schemas=("ops",)) == "core, ops, public"
    assert pooler_mod.pooler_search_path(_StubPoolSearchPath(("core", "ops"))) == {
        "search_path": "core,ops,public"
    }
    assert pooler_mod.pooler_search_path(_StubPoolSearchPath(None)) == {}


@pytest.mark.parametrize(
    ("fn", "exc", "match"),
    [
        (
            lambda: pgdm.IndexSnapshot.from_dict(
                {"name": "ix_a", "columns": ["a"], "column_orders": ["SIDEWAYS"]}
            ),
            pgdm.MigrationError,
            r"IndexSnapshot\.column_orders\.0.*Invalid IndexOrder value",
        ),
        (
            lambda: pgdm.IndexSnapshot.from_dict(
                {"name": "ix_a", "columns": ["a"], "opclasses": "gin_ops"}
            ),
            pgdm.MigrationError,
            r"IndexSnapshot\.opclasses",
        ),
        (
            lambda: pgdm.ColumnSnapshot.from_dict({"pg_type": "text"}),
            pgdm.MigrationError,
            r"ColumnSnapshot\.name",
        ),
        (
            lambda: pgdm.UniqueSnapshot.from_dict({"name": "uq_a", "columns": [123]}),
            pgdm.MigrationError,
            r"UniqueSnapshot\.columns\.0",
        ),
        (
            lambda: pgdm.IndexSnapshot(name="ix_a", columns=("a",), using="   "),
            TypeError,
            "using must be an IndexMethod",
        ),
        (
            lambda: pgdm.TableSnapshot.from_dict({"name": "t", "policies": "not_a_seq"}),
            pgdm.MigrationError,
            r"TableSnapshot\.policies",
        ),
        (
            lambda: pgdm.TableSnapshot.from_dict({"name": "t", "policies": [123]}),
            pgdm.MigrationError,
            r"TableSnapshot\.policies\.0.*Expected mapping or string",
        ),
        (
            lambda: pgdm.GrantSnapshot.from_dict(
                {"role": "app", "target_kind": "schema", "schema": "public", "privileges": "USAGE"}
            ),
            pgdm.MigrationError,
            r"GrantSnapshot\.privileges",
        ),
    ],
)
def test_snapshot_validation_errors(
    fn: Callable[[], object], exc: type[BaseException], match: str
) -> None:
    with pytest.raises(exc, match=match):
        fn()


async def test_snapshot_hashes_and_canon_fallback_index_branches() -> None:
    snap_serde = importlib.import_module("pgdorm.migrate._catalog._snap_serde")
    canon_mod = importlib.import_module("pgdorm.migrate._catalog._canon")
    col = pgdm.ColumnSnapshot(name="id", pg_type="int4")
    assert snap_serde.to_json_value({"col": col}) == {"col": col.to_dict()}
    assert pgdm.RoleSnapshot(name="grp", members=("alice",)).to_dict() == {
        "name": "grp",
        "members": ["alice"],
    }
    assert (
        pgdm.SchemaSnapshot(
            schema="public",
            grants=(
                pgdm.GrantSnapshot(
                    role="app",
                    target_kind=GrantTargetKind.SCHEMA,
                    schema="public",
                    privileges=(Privilege.ALL,),
                ),
            ),
        ).canonical_hash()
        == pgdm.SchemaSnapshot(
            schema="public",
            grants=(
                pgdm.GrantSnapshot(
                    role="app",
                    target_kind=GrantTargetKind.SCHEMA,
                    schema="public",
                    privileges=(Privilege.CREATE, Privilege.USAGE),
                ),
            ),
        ).canonical_hash()
    )

    p_fk = pgdm.FkSnapshot(
        name="fk_slot_period",
        columns=("room_id", "during"),
        ref_table="room_slot",
        ref_columns=("room_id", "during"),
        enforced=False,
        period=True,
    )
    n_fk = pgdm.FkSnapshot(
        name="fk_slot_period",
        columns=("room_id", "during"),
        ref_table="room_slot",
        ref_columns=("room_id", "during"),
        period=False,
    )
    assert (
        pgdm.SchemaSnapshot(
            schema="public",
            tables={"booking": pgdm.TableSnapshot(name="booking", foreign_keys=(p_fk,))},
        ).canonical_hash()
        != pgdm.SchemaSnapshot(
            schema="public",
            tables={"booking": pgdm.TableSnapshot(name="booking", foreign_keys=(n_fk,))},
        ).canonical_hash()
    )

    tbl = pgdm.TableSnapshot(
        name="t_fb",
        columns=(
            pgdm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="bio", pg_type="text", default_sql="''"),
        ),
        primary_key_columns=("id",),
        indexes=(
            pgdm.IndexSnapshot(name="ix_plain", columns=("id",)),
            pgdm.IndexSnapshot(
                name="ix_trgm", columns=("bio",), using="gin", opclasses=("gin_trgm_ops",)
            ),
            pgdm.IndexSnapshot(name="ix_expr", columns=(), exprs=("lower(bio)",)),
        ),
    )
    snap = pgdm.SchemaSnapshot(schema="public", tables={"t_fb": tbl})
    _, _, _, failed_tbls, uncacheable = await canon_mod._run_fallback_canon(
        cast(Any, _StubCanonPool(fail_substrs=("INDEX",))), snap, has_trgm=False
    )
    assert "t_fb" in failed_tbls
    assert "t_fb" in uncacheable
    tnames, _, _, failed_all, _ = await canon_mod._run_fallback_canon(
        cast(Any, _StubCanonPool(fail_substrs=("CREATE",))), snap, has_trgm=False
    )
    assert tnames == {}
    assert "t_fb" in failed_all

    packed = canon_mod.pack_canon_rows(
        [], [], [], [], [("t1", "p_using", "a > 0", None), ("t1", "p_check", None, "b > 0")]
    )
    assert packed.policies["t1"]["p_using"] == ("a > 0", None)
    assert packed.policies["t1"]["p_check"] == (None, "b > 0")
    assert (
        canon_mod._table_needs_canon(
            pgdm.TableSnapshot(
                name="t_plain",
                columns=(pgdm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),),
                primary_key_columns=("id",),
            )
        )
        is False
    )
    assert (
        canon_mod._table_needs_canon(
            pgdm.TableSnapshot(
                name="t_chk",
                columns=(pgdm.ColumnSnapshot(name="id", pg_type="bigint", primary_key=True),),
                primary_key_columns=("id",),
                checks=(pgdm.CheckSnapshot(name="ck_id", expr_sql="id > 0"),),
            )
        )
        is True
    )

    h_none = pgdm.SchemaSnapshot(
        schema="public",
        tables={
            "t": pgdm.TableSnapshot(
                name="t",
                indexes=(pgdm.IndexSnapshot(name="ix_o", columns=("bio",), opclasses=(None,)),),
            )
        },
    ).canonical_hash()
    h_empty = pgdm.SchemaSnapshot(
        schema="public",
        tables={
            "t": pgdm.TableSnapshot(
                name="t", indexes=(pgdm.IndexSnapshot(name="ix_o", columns=("bio",), opclasses=()),)
            )
        },
    ).canonical_hash()
    h_real = pgdm.SchemaSnapshot(
        schema="public",
        tables={
            "t": pgdm.TableSnapshot(
                name="t",
                indexes=(
                    pgdm.IndexSnapshot(name="ix_o", columns=("bio",), opclasses=("gin_trgm_ops",)),
                ),
            )
        },
    ).canonical_hash()
    assert h_none == h_empty
    assert h_real != h_empty

    ex_ddl = canon_mod.build_temp_table_ddl(
        "_tmp_ex",
        pgdm.TableSnapshot(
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
        ),
    )
    assert "CONSTRAINT _pgd_exw_0 CHECK (active IS TRUE)" in ex_ddl.sql
    assert "NOT ENFORCED" not in ex_ddl.sql
