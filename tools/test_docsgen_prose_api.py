from docsgen.paths import REPO_ROOT
from docsgen.prose_api_check import check_prose_api_names

_FAKE_DOC = REPO_ROOT / "docs" / "guide" / "_sample.md"


def test_accepts_real_public_apis_and_documented_forbidden_examples() -> None:
    text = (
        "Use `pg.select`, `pg.cte`, `pgm.Migration`, `pool.one()`, `tx.pipeline()`, "
        "and `.allow_full_table(reason=...)`. Never call `pg.raw(...)` or `pool.query_raw()`."
    )
    assert check_prose_api_names(_FAKE_DOC, text) == []


def test_flags_unknown_prose_apis() -> None:
    text = (
        "Call `pg.write_cte`, `pool.first()`, `pg.set_telemetry`, "
        "`pgm.MigrationGhost`, and `.allow_unfiltered()`."
    )
    errors = check_prose_api_names(_FAKE_DOC, text)
    joined = "\n".join(errors)
    assert "`pg.write_cte`" in joined
    assert "`pool.first`" in joined
    assert "`pg.set_telemetry`" in joined
    assert "`pgm.MigrationGhost`" in joined
    assert "`.allow_unfiltered`" in joined


def test_ignores_fenced_code_blocks_and_adrs() -> None:
    text = "```python\npg.nonexistent_in_fence()\n```\n"
    assert check_prose_api_names(_FAKE_DOC, text) == []
    adr = REPO_ROOT / "docs" / "adr" / "0001-sample.md"
    assert check_prose_api_names(adr, "Historical `pg.nonexistent_adr`") == []
