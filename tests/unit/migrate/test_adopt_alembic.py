"""Unit tests for pure-AST Alembic versions parsing and multi-head DAG topological sorting."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

import pgdorm.migrate as pgdm
import pgdorm.migrate._plan as pgm_plan

pytestmark = pytest.mark.unit


def test_parse_alembic_versions_and_multi_head_dag(tmp_path: Path) -> None:
    # Non-revision helper script is skipped cleanly
    (tmp_path / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "helper.py").write_text("VALUE: int = 42\n", encoding="utf-8")

    # Root revision (annotated assignment + naive Create Date -> UTC)
    (tmp_path / "0001_init.py").write_text(
        '"""\n'
        "initial schema\n\n"
        "Revision ID: r1\n"
        "Revises:\n"
        "Create Date: 2024-01-01 10:00:00\n"
        '"""\n'
        "from typing import Sequence, Union\n\n"
        "revision: str = 'r1'\n"
        "down_revision: Union[str, Sequence[str], None] = None\n"
        "branch_labels = ('main',)\n"
        "depends_on = None\n"
        "unrelated_var = 123\n"
        "pair_a, pair_b = 1, 2\n"
        "annotated_only: int\n",
        encoding="utf-8",
    )

    # Branch A from r1 (non-UTC timezone-aware Create Date -> normalized to UTC)
    (tmp_path / "0002a_users.py").write_text(
        '"""add users\n\n'
        "Create Date: 2024-01-02T14:30:00+02:00\n"
        '"""\n'
        "revision = 'r2a'\n"
        "down_revision = 'r1'\n"
        "branch_labels = 'users'\n"
        "depends_on = ()\n",
        encoding="utf-8",
    )

    # Branch B from r1 (invalid Create Date -> None, depends_on r2a)
    (tmp_path / "0002b_billing.py").write_text(
        '"""add billing\n\n'
        "Create Date: not-a-date\n"
        '"""\n'
        "revision = 'r2b'\n"
        "down_revision = ('r1',)\n"
        "depends_on = ['r2a']\n",
        encoding="utf-8",
    )

    # Merge revision joining r2a and r2b (no docstring, non-literal branch_labels ignored)
    (tmp_path / "0003_merge.py").write_text(
        "revision = 'r3'\n"
        "down_revision = ('r2a', 'r2b')\n"
        "branch_labels = some_expr()\n"
        "depends_on = (123,)\n",
        encoding="utf-8",
    )

    # Separate second head branching directly from r1 (docstring without Create Date)
    (tmp_path / "0004_audit.py").write_text(
        '"""audit branch"""\nrevision = \'r4_audit\'\ndown_revision = \'r1\'\n',
        encoding="utf-8",
    )

    # Unreachable head (must be excluded when sorting for ['r3', 'r4_audit'])
    (tmp_path / "0005_future.py").write_text(
        "revision = 'r5_future'\ndown_revision = 'r3'\n",
        encoding="utf-8",
    )

    revs = pgm_plan.parse_alembic_versions_dir(tmp_path)
    assert set(revs) == {"r1", "r2a", "r2b", "r3", "r4_audit", "r5_future"}
    assert revs["r1"].title == "initial schema"
    r1_dt = revs["r1"].create_date
    assert r1_dt == datetime(2024, 1, 1, 10, 0, 0, tzinfo=UTC)
    assert r1_dt is not None
    assert r1_dt.tzinfo is UTC
    assert revs["r1"].branch_labels == ("main",)
    assert revs["r1"].source_file == "0001_init.py"
    assert revs["r2a"].title == "add users"
    r2a_dt = revs["r2a"].create_date
    assert r2a_dt == datetime(2024, 1, 2, 12, 30, 0, tzinfo=UTC)
    assert r2a_dt is not None
    assert r2a_dt.tzinfo is UTC
    assert revs["r2a"].branch_labels == ("users",)
    assert revs["r2a"].source_file == "0002a_users.py"
    assert revs["r2b"].create_date is None
    assert revs["r2b"].depends_on == ("r2a",)
    assert revs["r2b"].source_file == "0002b_billing.py"
    assert revs["r3"].title == ""
    assert revs["r3"].down_revision == ("r2a", "r2b")
    assert revs["r3"].branch_labels == ()
    assert revs["r3"].depends_on == ()
    assert revs["r3"].source_file == "0003_merge.py"
    assert revs["r4_audit"].title == "audit branch"
    assert revs["r4_audit"].create_date is None
    assert revs["r4_audit"].source_file == "0004_audit.py"
    assert revs["r5_future"].source_file == "0005_future.py"

    # Multi-head resolution: includes r1, r2a, r2b, r3, r4_audit in valid topo order; excludes r5
    lineage = pgm_plan.resolve_alembic_lineage(revs, ["r3", "r4_audit", "r3"])
    ids = [r.revision for r in lineage]
    assert set(ids) == {"r1", "r2a", "r2b", "r3", "r4_audit"}
    assert ids.index("r1") < ids.index("r2a") < ids.index("r2b") < ids.index("r3")
    assert ids.index("r1") < ids.index("r4_audit")


def test_alembic_utc_normalization_and_lineage_tiebreaking(tmp_path: Path) -> None:
    (tmp_path / "a_undated.py").write_text("revision = 'undated'\n", encoding="utf-8")
    (tmp_path / "b_plus.py").write_text(
        '"""earlier utc instant\n\nCreate Date: 2024-06-01T15:00:00+05:00\n"""\n'
        "revision = 'rev_z'\n",
        encoding="utf-8",
    )
    (tmp_path / "c_minus.py").write_text(
        '"""later utc instant\n\nCreate Date: 2024-06-01T07:00:00-05:00\n"""\n'
        "revision = 'rev_a'\n",
        encoding="utf-8",
    )
    revs = pgm_plan.parse_alembic_versions_dir(tmp_path)
    z_dt, a_dt = revs["rev_z"].create_date, revs["rev_a"].create_date
    assert z_dt == datetime(2024, 6, 1, 10, 0, 0, tzinfo=UTC)
    assert z_dt is not None
    assert z_dt.tzinfo is UTC
    assert a_dt == datetime(2024, 6, 1, 12, 0, 0, tzinfo=UTC)
    assert a_dt is not None
    assert a_dt.tzinfo is UTC
    assert revs["rev_z"].source_file == "b_plus.py"
    assert revs["rev_a"].source_file == "c_minus.py"
    lineage = pgm_plan.resolve_alembic_lineage(revs, ["rev_a", "rev_z", "undated"])
    assert [r.revision for r in lineage] == ["undated", "rev_z", "rev_a"]


def test_parse_alembic_errors_and_cycles(tmp_path: Path) -> None:
    with pytest.raises(pgdm.MigrationError, match="does not exist"):
        pgm_plan.parse_alembic_versions_dir(tmp_path / "missing")

    bad_syntax = tmp_path / "bad_syntax"
    bad_syntax.mkdir()
    (bad_syntax / "broken.py").write_text("def (\n", encoding="utf-8")
    with pytest.raises(pgdm.MigrationError, match="Failed to parse Alembic"):
        pgm_plan.parse_alembic_versions_dir(bad_syntax)

    dup_dir = tmp_path / "dups"
    dup_dir.mkdir()
    (dup_dir / "a.py").write_text("revision = 'dup1'\n", encoding="utf-8")
    (dup_dir / "b.py").write_text("revision = 'dup1'\n", encoding="utf-8")
    with pytest.raises(pgdm.MigrationError, match="Duplicate Alembic revision"):
        pgm_plan.parse_alembic_versions_dir(dup_dir)

    revs = {
        "r1": pgm_plan.AlembicRevision(revision="r1", down_revision=("missing_parent",)),
    }
    with pytest.raises(pgdm.MigrationError, match="not found in parsed"):
        pgm_plan.resolve_alembic_lineage(revs, ["unknown_head"])
    with pytest.raises(pgdm.MigrationError, match="missing parent"):
        pgm_plan.resolve_alembic_lineage(revs, ["r1"])

    cycle = {
        "a": pgm_plan.AlembicRevision(revision="a", down_revision=("b",)),
        "b": pgm_plan.AlembicRevision(revision="b", down_revision=("a",)),
    }
    with pytest.raises(pgdm.MigrationError, match="Cycle detected"):
        pgm_plan.resolve_alembic_lineage(cycle, ["a"])


async def test_adopt_cli_argv_validation_and_online_render_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib
    from typing import Any, cast

    from tests.test_support.dorm import Region

    typer_mod = importlib.import_module("pgdorm.migrate._cli._typer_app")
    online_mod = importlib.import_module("pgdorm.migrate._cli._online")
    types_mod = importlib.import_module("pgdorm.migrate._cli._types")
    adopt_mod = importlib.import_module("pgdorm.migrate._exec._adopt")

    # Trailing --from-alembic at end of argv must not IndexError and expands to default sentinel
    assert typer_mod._normalize_adopt_argv(["adopt", "--from-alembic"]) == [
        "adopt",
        f"--from-alembic={typer_mod._ALEMBIC_DEFAULT_SENTINEL}",
    ]
    assert typer_mod._normalize_adopt_argv(["adopt", "--from-alembic", "alembic/versions"]) == [
        "adopt",
        "--from-alembic=alembic/versions",
    ]

    # adopt_schema rejects invalid source and checks PgNamespace.nspname == vt_sch
    seen_sqls: list[str] = []

    class _FakeRwPool:
        search_path = "core"

        def transaction(self) -> object:
            return None

        async def execute(self, _stmt: object) -> int:
            return 0

        async def one_or_none(self, stmt: Any) -> None:
            import pgdorm as pgd

            seen_sqls.append(pgd.compile(stmt).sql)

    fake_pool: Any = _FakeRwPool()
    with pytest.raises(pgdm.MigrationError, match="Unsupported adoption source"):
        await adopt_mod.adopt_schema(fake_pool, (Region,), source="flyway")
    with pytest.raises(pgdm.MigrationError, match="does not exist"):
        await adopt_mod.adopt_schema(fake_pool, (Region,), source="alembic", schema="core")
    assert len(seen_sqls) == 1
    assert "nspname = $1" in seen_sqls[0]
    assert "relnamespace = " in seen_sqls[0]

    # handle_plan_render_sync dispatches RenderCmd vs SyncCmd accurately
    calls: list[str] = []

    async def _fake_render(*_a: object, **_kw: object) -> int:
        calls.append("render")
        return 17

    monkeypatch.setattr(online_mod, "_handle_render_online", _fake_render)

    class _FakeApp:
        async def sync(self, *_a: object, **_kw: object) -> None:
            calls.append("sync")

    common = types_mod.CommonOptions(json_output=True)
    pol = pgdm.MigrationPolicy()
    rc_render = await online_mod.handle_plan_render_sync(
        types_mod.RenderCmd(), cast(Any, _FakeApp()), fake_pool, common, "core", pol
    )
    rc_sync = await online_mod.handle_plan_render_sync(
        types_mod.SyncCmd(), cast(Any, _FakeApp()), fake_pool, common, "core", pol
    )
    assert (rc_render, rc_sync) == (17, 0)
    assert calls == ["render", "sync"]
