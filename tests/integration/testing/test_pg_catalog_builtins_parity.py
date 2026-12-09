"""Live PostgreSQL 19 `pg_catalog.pg_proc` parity tests for Rust built-in metadata."""

import importlib
import re

import pytest

import pgdorm as pg
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.testing import TestDB

_PGDORM_EXT = importlib.import_module("pgdorm._pgdorm")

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


def _oid(col: pg.Col[int]) -> pg.Expr[int]:
    return pg.cast(col, "oid")


async def _fetch_pg_catalog_proc_snapshot(
    pool: TestDB,
) -> tuple[dict[str, list[tuple[int, str, str, bool, bool, int, str, str]]], set[int]]:
    PgProc = pgm_catalog.PgProc
    PgNamespace = pgm_catalog.PgNamespace
    PgType = pgm_catalog.PgType
    PgOperator = pgm_catalog.PgOperator
    PgCast = pgm_catalog.PgCast
    PgAmproc = pgm_catalog.PgAmproc
    PgAggregate = pgm_catalog.PgAggregate

    async with pool.pipeline() as pipe:
        h_procs = pipe.add(
            pg.select(PgProc)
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
                pg.func("pg_catalog.pg_get_function_identity_arguments", PgProc.oid),
            )
            .where(PgNamespace.nspname == "pg_catalog")
        )
        h_ops = pipe.add(pg.select(PgOperator).columns(_oid(PgOperator.oprcode)))
        h_casts = pipe.add(pg.select(PgCast).columns(PgCast.castfunc).where(PgCast.castfunc != 0))
        h_amprocs = pipe.add(pg.select(PgAmproc).columns(_oid(PgAmproc.amproc)))
        h_types = pipe.add(
            pg.select(PgType).columns(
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
            pg.select(PgAggregate).columns(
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
                oid_val = int(val)  # ty: ignore[invalid-argument-type]
                if oid_val != 0:
                    plumbing_oids.add(oid_val)

    by_name: dict[str, list[tuple[int, str, str, bool, bool, int, str, str]]] = {}
    for row in h_procs.all():
        oid_val = int(row[0])  # ty: ignore[invalid-argument-type]
        proname = str(row[1])
        prokind = str(row[2])
        provolatile = str(row[3])
        proisstrict = bool(row[4])
        proretset = bool(row[5])
        pronargs = int(row[6])  # ty: ignore[invalid-argument-type]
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
    assert type(builtins[0]).__name__ == "RustBuiltinFunc"
    builtin_map = {fn.name: fn for fn in builtins}
    deceptive = set(_PGDORM_EXT.deceptive_stable_builtins())
    session_mut = set(_PGDORM_EXT.session_mutating_builtins())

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
            or proname.startswith("pg_stat_get_")
            or proname in all_excluded
        ):
            continue
        unaccounted.append(proname)
    assert not unaccounted, (
        f"Unaccounted PG 19 IMMUTABLE/STABLE pg_catalog functions ({len(unaccounted)}): "
        f"{unaccounted}"
    )

    # 6. DECEPTIVE_STABLE_BUILTINS & SESSION_MUTATING_BUILTINS live sanity.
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
