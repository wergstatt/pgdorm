import argparse
import importlib
import tomllib
from collections.abc import Sequence
from pathlib import Path

from pgdorm.migrate._assimilate import AdoptionMap
from pgdorm.migrate._catalog import CliCommandEnum
from pgdorm.migrate._plan import MigrationApp
from pgdorm.model import JsonObject

CMD_ENUM: dict[str, CliCommandEnum] = {
    "status": CliCommandEnum.STATUS,
    "plan": CliCommandEnum.PLAN,
    "sync": CliCommandEnum.SYNC,
    "upgrade": CliCommandEnum.UPGRADE,
    "drift": CliCommandEnum.DRIFT,
    "baseline": CliCommandEnum.BASELINE,
    "history": CliCommandEnum.HISTORY,
    "render": CliCommandEnum.RENDER,
    "audit": CliCommandEnum.AUDIT,
    "audit-schema": CliCommandEnum.AUDIT_SCHEMA,
    "scaffold": CliCommandEnum.SCAFFOLD,
    "adopt-plan": CliCommandEnum.ADOPT_PLAN,
}


def sanitize_argv(raw_argv: Sequence[str]) -> list[str]:
    """Redact `--dsn` values before persisting CLI invocations in `_pgdorm.cli_invocation`."""
    out: list[str] = []
    redact_next = False
    for tok in raw_argv:
        if redact_next:
            out.append("<redacted>")
            redact_next = False
        elif tok == "--dsn":
            out.append(tok)
            redact_next = True
        elif tok.startswith("--dsn="):
            out.append("--dsn=<redacted>")
        else:
            out.append(tok)
    return out


def load_pyproject_config(config_path: Path | None = None) -> JsonObject:
    path = config_path or Path.cwd() / "pyproject.toml"
    if not path.is_file():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    tool = data.get("tool", {})
    pgdorm_cfg = tool.get("pgdorm", {}) if isinstance(tool, dict) else {}
    return pgdorm_cfg if isinstance(pgdorm_cfg, dict) else {}


def import_migration_app(target: str) -> MigrationApp:
    if ":" not in target:
        raise ValueError(f"Invalid app target {target!r}: expected 'module.path:attr'")
    mod_name, attr_name = target.split(":", 1)
    mod = importlib.import_module(mod_name)
    obj = getattr(mod, attr_name)
    if not isinstance(obj, MigrationApp):
        raise TypeError(f"{target!r} resolved to {type(obj).__name__}, expected pg.MigrationApp")
    return obj


def import_adoption_map(target: str) -> AdoptionMap:
    if ":" not in target:
        raise ValueError(f"Invalid adoption target {target!r}: expected 'module.path:attr'")
    mod_name, attr_name = target.split(":", 1)
    mod = importlib.import_module(mod_name)
    obj = getattr(mod, attr_name)
    if not isinstance(obj, AdoptionMap):
        raise TypeError(f"{target!r} resolved to {type(obj).__name__}, expected pgm.AdoptionMap")
    return obj


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pgdorm",
        description="PostgreSQL 18+ self-hosted (_pgdorm) migration CLI for pgdorm.",
    )
    parser.add_argument(
        "--app",
        help="Dotted Python target 'module:attr' pointing to a `pg.MigrationApp` "
        "(default: [tool.pgdorm].app in pyproject.toml).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="Path to pyproject.toml containing [tool.pgdorm].",
    )
    parser.add_argument(
        "--dsn",
        help="PostgreSQL DSN (default: $DATABASE_URL or [tool.pgdorm].dsn).",
    )
    parser.add_argument("--schema", help="Override target PostgreSQL schema.")
    parser.add_argument(
        "--ignore-table",
        dest="ignore_tables",
        action="append",
        default=[],
        help="Table name to leave untouched during introspection/diffing (repeatable).",
    )
    parser.add_argument(
        "--pool-mode",
        choices=("direct", "transaction"),
        default="direct",
        help="Connection pool mode (use 'transaction' for PgBouncer).",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Show latest applied migration, drift, and pending op count.")

    p_plan = sub.add_parser("plan", help="Dry-run schema diff and print PG 18 compiled steps.")
    p_plan.add_argument("--name", default="sync")

    p_sync = sub.add_parser("sync", help="Zero-file declarative sync encoded directly in _pgdorm.")
    p_sync.add_argument("--name", default="sync")
    p_sync.add_argument("--allow-destructive", action="store_true")
    p_sync.add_argument("--allow-breaking", action="store_true")
    p_sync.add_argument("--allow-drift", action="store_true")

    p_up = sub.add_parser("upgrade", help="Apply code-defined `pg.Migration` values.")
    p_up.add_argument("--allow-destructive", action="store_true")
    p_up.add_argument("--allow-breaking", action="store_true")

    sub.add_parser(
        "drift", help="Check live pg_catalog against last recorded snapshot (exit 2 on drift)."
    )

    p_base = sub.add_parser("baseline", help="Adopt an existing schema into _pgdorm.")
    p_base.add_argument("--version", default="0000_baseline")
    p_base.add_argument("--name", default="baseline")

    sub.add_parser("history", help="Print DB-stored migration history.")

    p_ren = sub.add_parser("render", help="Render a `pg.Migration` Python value from current diff.")
    p_ren.add_argument("--version", default="0001")
    p_ren.add_argument("--name", default="auto")
    p_ren.add_argument("--var-name", default=None)

    sub.add_parser("audit", help="Print full DB-stored CLI invocation audit log.")

    p_doc = sub.add_parser(
        "doctor", help="Probe live PostgreSQL 18+ compatibility (works without --app)."
    )
    p_doc.add_argument(
        "--write-probe",
        action="store_true",
        help="Also exercise pg_temp, UNNEST, and RETURNING OLD/NEW inside a rolled-back tx.",
    )
    p_doc.add_argument(
        "--no-prepared-statements",
        dest="prepared_statements",
        action="store_false",
        default=True,
        help="Run probes with unnamed statements (for max_prepared_statements=0 proxies).",
    )

    p_as = sub.add_parser(
        "audit-schema",
        help="Audit an existing PG 18+ schema for assimilation readiness (works without --app).",
    )
    p_as.add_argument(
        "--no-definitions",
        dest="include_definitions",
        action="store_false",
        default=True,
        help="Omit live SQL definitions for unmanaged views, triggers, and routines in JSON.",
    )

    p_scaf = sub.add_parser(
        "scaffold",
        help="Generate compliant Python 3.15+ pgdorm models + AdoptionMap (works without --app).",
    )
    p_scaf.add_argument(
        "--mode",
        choices=("assimilate", "bind"),
        default="assimilate",
        help=(
            "Scaffolding mode: 'assimilate' (default) normalizes names/PKs to pgdorm conventions; "
            "'bind' binds to the live schema with zero DDL (preserving existing contracts)."
        ),
    )
    p_scaf.add_argument(
        "--type-table",
        dest="type_tables",
        action="append",
        default=[],
        help="Legacy lookup table to promote into a pg.TypeTable + Enum (repeatable).",
    )
    p_scaf.add_argument(
        "--modernize",
        action="store_true",
        help=(
            "Apply zero-rewrite metadata-only modernizations: upgrade SERIAL/BIGSERIAL PKs "
            "to IDENTITY and legacy UUID defaults (gen_random_uuid) to uuidv7()."
        ),
    )
    p_scaf.add_argument(
        "--surrogate-pk",
        choices=("bigint", "uuidv7"),
        default="bigint",
        help=(
            "PK type for newly added surrogate primary keys on composite/keyless/natural-PK "
            "tables (default: bigint)."
        ),
    )
    p_scaf.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Write generated Python module to this file path (default: stdout).",
    )

    p_adopt = sub.add_parser(
        "adopt-plan",
        help="Validate an AdoptionMap and dry-run the exact assimilation plan + impact warnings.",
    )
    p_adopt.add_argument(
        "--adoption",
        required=True,
        help="Dotted Python target 'module:attr' pointing to a `pgm.AdoptionMap`.",
    )
    p_adopt.add_argument("--version", default="0001_assimilate")
    p_adopt.add_argument("--name", default="assimilate")
    p_adopt.add_argument(
        "--format",
        dest="output_format",
        choices=("text", "json", "sql"),
        default="text",
        help="Output format (use 'sql' for a 4-phase external-TX SQL blueprint).",
    )
    return parser


def extract_flags(args: argparse.Namespace) -> JsonObject:
    return {
        "pool_mode": args.pool_mode,
        "as_json": bool(args.as_json),
        "allow_destructive": bool(getattr(args, "allow_destructive", False)),
        "allow_breaking": bool(getattr(args, "allow_breaking", False)),
        "allow_drift": bool(getattr(args, "allow_drift", False)),
    }
