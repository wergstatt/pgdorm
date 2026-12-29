"""Live PostgreSQL 19 `pg_catalog.pg_proc` parity tests for built-in function metadata."""

import re
from datetime import date
from decimal import Decimal
from uuid import UUID

import pytest

import pgdorm as pgd
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm import model as pgm
from pgdorm._compat import frozendict
from pgdorm.testing import TestDB

_PGDORM_EXT = pgm

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=19")]

_SQL_KEYWORD_SYNTAX: frozenset[str] = frozenset(
    {
        "coalesce",
        "current_catalog",
        "current_date",
        "current_role",
        "current_time",
        "current_timestamp",
        "greatest",
        "grouping",
        "least",
        "localtime",
        "localtimestamp",
        "merge_action",
        "nullif",
        "trim",
    }
)

_HYPOTHETICAL_SET_AGGS: frozenset[str] = frozenset(
    {"cume_dist", "dense_rank", "percent_rank", "rank"}
)

_KIND_TO_PG: frozendict[str, tuple[str, bool]] = frozendict(
    {
        "scalar": ("f", False),
        "aggregate": ("a", False),
        "window": ("w", False),
        "set_returning": ("f", True),
    }
)

_INTERNAL_PSEUDOTYPES: frozenset[str] = frozenset(
    {
        "internal",
        "cstring",
        "trigger",
        "event_trigger",
        "fdw_handler",
        "index_am_handler",
        "table_am_handler",
        "tsm_handler",
        "language_handler",
        "pg_ddl_command",
    }
)

_INTERNAL_ARG_RE = re.compile(r"\b(?:" + "|".join(sorted(_INTERNAL_PSEUDOTYPES)) + r")\b")
_JSON_ARG_RE = re.compile(r"\bjson(?:b|path)?\b")
_JSON_RET_TYPES: frozenset[str] = frozenset(
    {"json", "jsonb", "jsonpath", "_json", "_jsonb", "_jsonpath"}
)
_MULTI_TYPE_JSON_FUNCS: frozenset[str] = frozenset(
    {"bool", "float4", "float8", "int2", "int4", "int8", "numeric", "to_tsvector", "ts_headline"}
)

# Explicitly documented non-user-facing PG 19 pg_catalog exclusions (47 total).
_EXCLUDED_XML_DUMPERS: frozenset[str] = frozenset(
    {
        "cursor_to_xml",
        "cursor_to_xmlschema",
        "database_to_xml",
        "database_to_xml_and_xmlschema",
        "database_to_xmlschema",
        "query_to_xml",
        "query_to_xml_and_xmlschema",
        "query_to_xmlschema",
        "schema_to_xml",
        "schema_to_xml_and_xmlschema",
        "schema_to_xmlschema",
        "table_to_xml",
        "table_to_xml_and_xmlschema",
        "table_to_xmlschema",
    }
)

_EXCLUDED_EVENT_TRIGGERS: frozenset[str] = frozenset(
    {
        "pg_event_trigger_ddl_commands",
        "pg_event_trigger_dropped_objects",
        "pg_event_trigger_table_rewrite_oid",
        "pg_event_trigger_table_rewrite_reason",
    }
)

_EXCLUDED_VALIDATORS: frozenset[str] = frozenset(
    {
        "fmgr_c_validator",
        "fmgr_internal_validator",
        "fmgr_sql_validator",
        "postgresql_fdw_validator",
    }
)

_EXCLUDED_RANGE_SUPPORT: frozenset[str] = frozenset(
    {
        "daterange_canonical",
        "daterange_subdiff",
        "int4range_canonical",
        "int4range_subdiff",
        "int8range_canonical",
        "int8range_subdiff",
        "numrange_subdiff",
        "tsrange_subdiff",
        "tstzrange_subdiff",
    }
)

_EXCLUDED_LEGACY_INTERNAL: frozenset[str] = frozenset(
    {
        "acldefault",
        "dexp",
        "dlog1",
        "dlog10",
        "dround",
        "dtrunc",
        "enum_send",
        "int4inc",
        "int8_sum",
        "like",
        "makeaclitem",
        "nameconcatoid",
        "notlike",
        "numeric_div_trunc",
        "numeric_exp",
        "numeric_inc",
        "numeric_ln",
        "numeric_log",
        "numeric_sqrt",
        "oidvectortypes",
        "textlen",
    }
)


def _oid(col: pgd.Col[int]) -> pgd.Expr[int]:
    return pgd.cast(col, "oid", returns=int)


async def _fetch_pg_catalog_proc_snapshot(
    pool: TestDB,
) -> tuple[dict[str, list[tuple[int, str, str, bool, bool, int, str, str]]], set[int]]:
    from tests.test_support.pg_catalog import (
        PgAggregate,
        PgAmproc,
        PgCast,
        PgOperator,
        PgProc,
        PgType,
    )

    PgNamespace = pgm_catalog.PgNamespace

    async with pool.pipeline() as pipe:
        h_procs = pipe.add(
            pgd.select(PgProc)
            .join(PgNamespace, via=PgProc.pronamespace)
            .join(PgType, on=PgProc.prorettype == PgType.oid)
            .columns(
                PgProc.oid,
                PgProc.proname,
                PgProc.prokind,
                PgProc.provolatile,
                PgProc.proisstrict,
                PgProc.proretset,
                PgProc.pronargs,
                PgType.typname,
                pgd.func("pg_catalog.pg_get_function_identity_arguments", PgProc.oid),
            )
            .where(PgNamespace.nspname == "pg_catalog")
        )
        h_ops = pipe.add(pgd.select(PgOperator).columns(_oid(PgOperator.oprcode)))
        h_casts = pipe.add(pgd.select(PgCast).columns(PgCast.castfunc).where(PgCast.castfunc != 0))
        h_amprocs = pipe.add(pgd.select(PgAmproc).columns(_oid(PgAmproc.amproc)))
        h_types = pipe.add(
            pgd.select(PgType).columns(
                _oid(PgType.typinput),
                _oid(PgType.typoutput),
                _oid(PgType.typreceive),
                _oid(PgType.typsend),
                _oid(PgType.typmodin),
                _oid(PgType.typmodout),
                _oid(PgType.typanalyze),
                _oid(PgType.typsubscript),
            )
        )
        h_aggs = pipe.add(
            pgd.select(PgAggregate).columns(
                _oid(PgAggregate.aggtransfn),
                _oid(PgAggregate.aggfinalfn),
                _oid(PgAggregate.aggcombinefn),
                _oid(PgAggregate.aggserialfn),
                _oid(PgAggregate.aggdeserialfn),
                _oid(PgAggregate.aggmtransfn),
                _oid(PgAggregate.aggminvtransfn),
                _oid(PgAggregate.aggmfinalfn),
            )
        )

    plumbing_oids: set[int] = set()
    for rows in (h_ops.all(), h_casts.all(), h_amprocs.all(), h_types.all(), h_aggs.all()):
        for row in rows:
            for val in row:
                oid_val = int(val)
                if oid_val != 0:
                    plumbing_oids.add(oid_val)

    by_name: dict[str, list[tuple[int, str, str, bool, bool, int, str, str]]] = {}
    for row in h_procs.all():
        oid_val = int(row[0])
        proname = str(row[1])
        prokind = str(row[2])
        provolatile = str(row[3])
        proisstrict = bool(row[4])
        proretset = bool(row[5])
        pronargs = int(row[6])
        ret_typname = str(row[7])
        identity_args = str(row[8] or "")
        by_name.setdefault(proname, []).append(
            (
                oid_val,
                prokind,
                provolatile,
                proisstrict,
                proretset,
                pronargs,
                ret_typname,
                identity_args,
            )
        )
    return by_name, plumbing_oids


def _is_internal_overload(ret_typname: str, identity_args: str) -> bool:
    return ret_typname in _INTERNAL_PSEUDOTYPES or bool(_INTERNAL_ARG_RE.search(identity_args))


async def test_pg19_catalog_builtins_exhaustive_parity(dorm_db: TestDB) -> None:
    by_name, plumbing_oids = await _fetch_pg_catalog_proc_snapshot(dorm_db)

    builtins = _PGDORM_EXT.builtin_functions()
    assert builtins
    assert type(builtins[0]).__name__ == "BuiltinFunc"
    builtin_map = {fn.name: fn for fn in builtins}
    deceptive = set(_PGDORM_EXT.deceptive_stable_builtins())
    session_mut = set(_PGDORM_EXT.session_mutating_builtins())
    forbidden_json = set(_PGDORM_EXT.forbidden_json_builtins())

    # 1. Existence check: every Rust built-in exists in PG 19 pg_proc OR _SQL_KEYWORD_SYNTAX.
    for kw in _SQL_KEYWORD_SYNTAX:
        assert kw in builtin_map, f"Missing SQL keyword construct {kw!r} in BUILTIN_FUNC_TABLE"
        assert kw not in by_name, f"SQL keyword construct {kw!r} unexpectedly found in pg_proc"
    missing_from_pg = sorted(
        name for name in builtin_map if name not in by_name and name not in _SQL_KEYWORD_SYNTAX
    )
    assert not missing_from_pg, f"Rust built-ins missing from PG 19 pg_proc: {missing_from_pg}"

    # 2, 3, 4. Volatility, BuiltinKind, and NullabilityRule soundness on every pg_proc built-in.
    for fn in builtins:
        assert _PGDORM_EXT.lookup_builtin_func(fn.name) is not None
        assert not _PGDORM_EXT.is_session_mutating_builtin(fn.name)
        if fn.name in _SQL_KEYWORD_SYNTAX:
            continue
        overloads = [ov for ov in by_name[fn.name] if not _is_internal_overload(ov[6], ov[7])]
        assert overloads, f"Built-in {fn.name!r} has only internal overloads in pg_proc"

        vols = {ov[2] for ov in overloads}
        assert "v" not in vols, f"Built-in {fn.name!r} has VOLATILE overload in PG 19 pg_proc"
        expected_vol = (
            "immutable"
            if vols == {"i"}
            else "stable"
            if vols == {"s"}
            else "mixed_immutable_stable"
        )
        assert fn.volatility == expected_vol, (
            f"Volatility mismatch for {fn.name!r}: Rust={fn.volatility!r}, PG={vols!r}"
        )

        actual_kinds = {(ov[1], ov[4]) for ov in overloads}
        if fn.name in _HYPOTHETICAL_SET_AGGS:
            assert actual_kinds == {("a", False), ("w", False)}
            assert fn.kind == "window"
        else:
            assert actual_kinds == {_KIND_TO_PG[fn.kind]}, (
                f"Kind mismatch for {fn.name!r}: Rust={fn.kind!r}, PG={actual_kinds!r}"
            )

        if fn.kind == "aggregate":
            assert fn.nullability in ("never_null", "always_can_be_null")
        elif fn.kind == "set_returning":
            assert fn.nullability == "always_can_be_null"
        elif fn.nullability == "never_null":
            strict_with_args = [ov for ov in overloads if ov[3] and ov[5] > 0]
            assert not strict_with_args, (
                f"Unsound NeverNull on strict arg-taking built-in {fn.name!r}"
            )
        elif fn.nullability in ("all_args_nullable", "first_arg_nullable"):
            assert not any(ov[3] for ov in overloads), (
                f"Unsound {fn.nullability} on strict built-in {fn.name!r}"
            )

    # 5. Complete PG 19 catalog accounting: every non-internal, non-plumbing IMMUTABLE/STABLE
    #    pg_catalog function is accounted for.
    all_excluded = (
        _EXCLUDED_XML_DUMPERS
        | _EXCLUDED_EVENT_TRIGGERS
        | _EXCLUDED_VALIDATORS
        | _EXCLUDED_RANGE_SUPPORT
        | _EXCLUDED_LEGACY_INTERNAL
    )
    stale_exclusions = sorted(name for name in all_excluded if name not in by_name)
    assert not stale_exclusions, f"Stale PG 19 exclusions not in pg_proc: {stale_exclusions}"
    overlapping_exclusions = sorted(all_excluded & set(builtin_map))
    assert not overlapping_exclusions, (
        f"Exclusions overlapping BUILTIN_FUNC_TABLE: {overlapping_exclusions}"
    )

    unaccounted: list[str] = []
    for proname, raw_overloads in sorted(by_name.items()):
        callable_ovs = [
            ov
            for ov in raw_overloads
            if not _is_internal_overload(ov[6], ov[7]) and ov[0] not in plumbing_oids
        ]
        if not callable_ovs:
            continue
        vols = {ov[2] for ov in callable_ovs}
        if not (vols <= {"i", "s"}):
            continue
        if (
            proname in builtin_map
            or proname in deceptive
            or proname in forbidden_json
            or proname.startswith("pg_stat_get_")
            or proname in all_excluded
        ):
            continue
        unaccounted.append(proname)
    assert not unaccounted, (
        f"Unaccounted PG 19 IMMUTABLE/STABLE pg_catalog functions ({len(unaccounted)}): "
        f"{unaccounted}"
    )

    # 6. FORBIDDEN_JSON_BUILTINS live pg_proc parity: every pg_catalog JSON/JSONB/JSONPATH
    #    function (excluding the 9 multi-type casts/FTS functions) is rejected by pg.func().
    pg_json_funcs = {
        proname
        for proname, raw_overloads in by_name.items()
        if "json" in proname
        or any(ov[6] in _JSON_RET_TYPES or bool(_JSON_ARG_RE.search(ov[7])) for ov in raw_overloads)
    }
    expected_forbidden_json = pg_json_funcs - _MULTI_TYPE_JSON_FUNCS
    assert forbidden_json == expected_forbidden_json, (
        f"FORBIDDEN_JSON_BUILTINS drifted from live PG 19 pg_proc: "
        f"missing={sorted(expected_forbidden_json - forbidden_json)}, "
        f"extra={sorted(forbidden_json - expected_forbidden_json)}"
    )
    assert not (forbidden_json & set(builtin_map))

    # 7. DECEPTIVE_STABLE_BUILTINS & SESSION_MUTATING_BUILTINS live sanity.
    for name in sorted(deceptive):
        assert name in by_name, f"Deceptive stable {name!r} missing from PG 19 pg_proc"
        assert name not in builtin_map
        vols = {ov[2] for ov in by_name[name] if not _is_internal_overload(ov[6], ov[7])}
        if name == "ts_rewrite":
            assert vols == {"i", "v"}
        else:
            assert vols <= {"i", "s"}, f"Unexpected volatility for deceptive {name!r}: {vols}"

    for name in sorted(session_mut):
        assert name not in builtin_map
        assert _PGDORM_EXT.is_session_mutating_builtin(name)
        if name in by_name:
            vols = {ov[2] for ov in by_name[name] if not _is_internal_overload(ov[6], ov[7])}
            assert vols == {"v"}, f"Expected session mutator {name!r} to be VOLATILE, got {vols}"


async def test_pg19_null_returning_strict_builtins_soundness(dorm_db: TestDB) -> None:
    """Verify strict PG 19 functions that return NULL on non-null args are classified nullable."""
    builtin_map = {fn.name: fn for fn in _PGDORM_EXT.builtin_functions()}
    deceptive = set(_PGDORM_EXT.deceptive_stable_builtins())
    assert {"pg_current_xact_id_if_assigned", "txid_current_if_assigned"} <= deceptive

    # Live PG 19 expressions with all-non-null arguments that evaluate to SQL NULL.
    null_cases: tuple[tuple[str, pgd.Expr[bool]], ...] = (
        ("substring", pgd.func("substring", "abc", "xyz", returns=str).is_null()),
        (
            "uuid_extract_timestamp",
            pgd.func(
                "uuid_extract_timestamp",
                pgd.cast("00000000-0000-4000-8000-000000000000", UUID),
            ).is_null(),
        ),
        (
            "uuid_extract_version",
            pgd.func(
                "uuid_extract_version",
                pgd.cast("00000000-0000-0000-0000-000000000000", UUID),
            ).is_null(),
        ),
        ("scale", pgd.func("scale", pgd.cast("NaN", Decimal)).is_null()),
        ("min_scale", pgd.func("min_scale", pgd.cast("Infinity", Decimal)).is_null()),
        ("to_char", pgd.func("to_char", pgd.cast("infinity", date), "YYYY").is_null()),
        (
            "pg_encoding_max_length",
            pgd.func("pg_encoding_max_length", pgd.cast(9999, pgd.types.Int4)).is_null(),
        ),
        ("pg_input_error_info", pgd.func("pg_input_error_info", "123", "integer").is_null()),
        (
            "pg_table_is_visible",
            pgd.func("pg_table_is_visible", pgd.cast(9_999_999, "oid", returns=int)).is_null(),
        ),
        (
            "pg_relation_is_publishable",
            pgd.func(
                "pg_relation_is_publishable", pgd.cast(9_999_999, "oid", returns=int)
            ).is_null(),
        ),
        (
            "has_table_privilege",
            pgd.func(
                "has_table_privilege", pgd.cast(9_999_999, "oid", returns=int), "SELECT"
            ).is_null(),
        ),
        (
            "array_length",
            pgd.func(
                "array_length", pgd.cast("{}", list[pgd.types.Int4]), pgd.cast(1, pgd.types.Int4)
            ).is_null(),
        ),
        (
            "array_lower",
            pgd.func(
                "array_lower", pgd.cast("{}", list[pgd.types.Int4]), pgd.cast(1, pgd.types.Int4)
            ).is_null(),
        ),
        (
            "array_upper",
            pgd.func(
                "array_upper", pgd.cast("{}", list[pgd.types.Int4]), pgd.cast(1, pgd.types.Int4)
            ).is_null(),
        ),
        (
            "array_position",
            pgd.func(
                "array_position",
                pgd.cast("{1,2}", list[pgd.types.Int4]),
                pgd.cast(9, pgd.types.Int4),
            ).is_null(),
        ),
        ("regexp_match", pgd.func("regexp_match", "abc", "xyz").is_null()),
        ("regexp_substr", pgd.func("regexp_substr", "abc", "xyz").is_null()),
        ("to_regclass", pgd.func("to_regclass", "nonexistent_pgdorm_rel").is_null()),
    )

    async with dorm_db.pipeline() as pipe:
        handles = [(name, pipe.add(pgd.select_expr(expr))) for name, expr in null_cases]

    for name, handle in handles:
        assert handle.one() == (True,), f"Expected {name!r} probe to return NULL on live PG 19"
        assert builtin_map[name].nullability == "always_can_be_null", (
            f"Built-in {name!r} returns NULL on non-null args but has "
            f"nullability={builtin_map[name].nullability!r}"
        )
