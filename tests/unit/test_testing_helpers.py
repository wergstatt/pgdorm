import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

import pgdorm as pg
from pgdorm import typing as pgt
from pgdorm.testing import (
    PG18_IMAGE,
    assert_compiles,
    make_syrupy_extension,
    postgres_container,
    write_or_check_readme,
)
from tests.test_support.dorm import SecurityShift


def test_assert_compiles_metadata_and_mismatch() -> None:
    stmt = pg.select(SecurityShift).where(SecurityShift.security_shift_id == 42)
    compiled = assert_compiles(
        stmt,
        "SELECT security_shift_id, shift_code, closed_at\n"
        "FROM security.security_shift\n"
        "WHERE security_shift_id = $1",
        param_types=("BIGINT",),
        search_path="security",
        cacheable=True,
        requires_pg19=False,
    )
    assert compiled.param_types == ("BIGINT",)

    with pytest.raises(AssertionError, match="Compiled SQL mismatch"):
        assert_compiles(stmt, "SELECT 1")


def test_syrupy_extension_and_readme_checks(tmp_path: Path) -> None:
    ext_cls = make_syrupy_extension()
    ext = ext_cls()

    class _Loc:
        snapshot_name = "test_foo[pg18]"

    assert ext_cls.get_snapshot_name(test_location=_Loc(), index=2) == "test_foo.2"
    assert "<datetime(naive)>" in ext.serialize(
        SecurityShift(shift_code="S1", closed_at=datetime(2026, 1, 1, 0, 0))
    )

    readme_p = tmp_path / "README.md"
    with pytest.raises(AssertionError, match="Missing generated artifact"):
        write_or_check_readme(readme_p, "# hi\n", update=False, check=True)
    write_or_check_readme(readme_p, "# hi\n", update=True, check=False)
    write_or_check_readme(readme_p, "# hi\n", update=False, check=True)
    write_or_check_readme(readme_p, "# hi\n", update=False, check=False)
    with pytest.raises(AssertionError, match="Artifact drift"):
        write_or_check_readme(readme_p, "# changed\n", update=False, check=True)


def test_explain_plan_structure_summary_and_snapshot_serializer() -> None:
    import json

    raw_plan = [
        {
            "Plan": {
                "Node Type": "Sort",
                "Total Cost": 12.5,
                "Sort Key": ["t_0123456789ab.sample.sample_id"],
                "Plans": [
                    {
                        "Node Type": "Nested Loop",
                        "Join Type": "Inner",
                        "Parent Relationship": "Outer",
                        "Total Cost": 10.0,
                        "Plans": [
                            {
                                "Node Type": "Index Scan",
                                "Scan Direction": "Backward",
                                "Index Name": "sample_pkey",
                                "Relation Name": "sample",
                                "Parent Relationship": "Outer",
                                "Index Cond": "(sample_id = 1)",
                                "Total Cost": 4.0,
                            },
                            {
                                "Node Type": "Seq Scan",
                                "Relation Name": "other",
                                "Parent Relationship": "Inner",
                                "Filter": "(x = 2)",
                                "Total Cost": 2.0,
                            },
                        ],
                    }
                ],
            }
        }
    ]
    plan = pgt.ExplainPlan(
        "SELECT sample_id\n\nFROM t_0123456789ab.sample",
        json.dumps(raw_plan),
    )
    assert "Sort -> Nested Loop -> Index Scan using sample_pkey -> Seq Scan on other" in (
        plan.summary()
    )
    tree = plan.format_structure()
    assert "Nested Loop (Inner)" in tree
    assert "[Backward]" in tree
    assert "sort_key:" in tree
    ext = make_syrupy_extension()()
    rendered = ext.serialize(plan)
    assert rendered.startswith("ExplainPlan(")
    assert '"t_0123456789ab"' not in rendered


def test_postgres_container_helper_and_lazy_import(monkeypatch: pytest.MonkeyPatch) -> None:
    res = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, pgdorm.testing; assert 'testcontainers' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert PG18_IMAGE == "postgres:18-alpine"
    assert callable(postgres_container)
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:9")
    ctr = postgres_container(command="postgres -c fsync=off")
    assert ctr.image == PG18_IMAGE
    assert ctr._command == "postgres -c fsync=off"


async def test_template_database_unentered_clone_raises() -> None:
    from pgdorm.testing import TemplateDatabase

    tpl = TemplateDatabase("postgresql://u:p@127.0.0.1:5432/db")
    assert tpl.name is None
    with pytest.raises(RuntimeError, match="must be entered"):
        async with tpl.clone():
            pass  # pragma: no cover
