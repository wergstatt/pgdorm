from docsgen.paths import REPO_ROOT
from docsgen.prose_api_check import check_prose_api_names
from docsgen.sig_sync import render_symbol_code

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


def test_sig_sync_renders_inherited_executor_methods_on_pool_and_tx() -> None:
    pool_sig = render_symbol_code("pgdorm", "Pool")
    for method in (
        "async def one[RetT](",
        "async def all[RetT](",
        "async def get[T: Table](",
        "async def update_versioned[T: Table](",
        "async def copy_from_arrow(",
        "async def json_one(",
        "async def notify(",
    ):
        assert method in pool_sig, f"missing {method} from Pool signature"
    read_sig = render_symbol_code("pgdorm", "ReadPool")
    assert "async def one[RetT](" in read_sig
    assert "async def update_versioned" not in read_sig
