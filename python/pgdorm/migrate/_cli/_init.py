"""Project scaffolding for `pgdorm init`."""

from pathlib import Path


def scaffold_project(package: str, project_dir: Path) -> list[Path]:
    """Create a starter `pgdorm` project layout inside `project_dir`."""
    pkg = package.strip()
    if not pkg or not pkg.isidentifier():
        raise ValueError(f"Invalid Python package name: {package!r}")
    root = project_dir
    pkg_dir = root / pkg
    migs_dir = pkg_dir / "migrations"
    tests_dir = root / "tests"
    migs_dir.mkdir(parents=True, exist_ok=True)
    tests_dir.mkdir(parents=True, exist_ok=True)

    files: dict[Path, str] = {
        pkg_dir / "__init__.py": f'"""Application package `{pkg}`."""\n',
        migs_dir / "__init__.py": '"""Versioned migrations package."""\n',
        pkg_dir / "models.py": (
            '"""Declarative PostgreSQL schema models."""\n\n'
            "import pgdorm as pgd\n\n\n"
            f'class Region(pgd.Table, schema="{pkg}"):\n'
            "    region_id: pgd.Col[int] = pgd.pk()\n"
            "    code: pgd.Col[str] = pgd.col(unique=True)\n"
            "    name: pgd.Col[str] = pgd.col()\n\n\n"
            f'class Dormitory(pgd.Table, schema="{pkg}"):\n'
            "    dormitory_id: pgd.Col[int] = pgd.pk()\n"
            "    region_id: pgd.Col[int] = pgd.fk(Region, on_delete=pgd.enums.OnDelete.RESTRICT)\n"
            "    name: pgd.Col[str] = pgd.col()\n\n\n"
            "SCHEMA = pgd.Registry(Region, Dormitory)\n"
        ),
        pkg_dir / "db.py": (
            '"""MigrationApp and database entrypoint."""\n\n'
            "from pathlib import Path\n\n"
            "import pgdorm.migrate as pgdm\n"
            f"from {pkg}.models import SCHEMA\n\n"
            "APP = pgdm.MigrationApp(\n"
            "    SCHEMA,\n"
            '    migrations_dir=Path(__file__).parent / "migrations",\n'
            ")\n"
        ),
        tests_dir / "conftest.py": (
            '"""Pytest fixtures backed by disposable PostgreSQL schemas."""\n\n'
            "from pgdorm.testing import make_db_fixtures\n"
            f"from {pkg}.models import SCHEMA\n\n"
            "pg_container, db = make_db_fixtures(SCHEMA)\n"
        ),
        tests_dir / "test_migrations.py": (
            '"""Verify versioned migrations upgrade cleanly and leave zero drift."""\n\n'
            "import pgdorm as pgd\n"
            f"from {pkg}.db import APP\n\n\n"
            "async def test_migrations_upgrade_cleanly(db: pgd.Pool) -> None:\n"
            "    await APP.upgrade(db)\n"
            "    drift = await APP.check_drift(db)\n"
            "    assert drift.in_sync\n"
        ),
        root / "pyproject.toml": (
            "[project]\n"
            f'name = "{pkg}"\n'
            'version = "0.1.0"\n'
            'requires-python = ">=3.14"\n'
            'dependencies = ["pgdorm"]\n\n'
            "[dependency-groups]\n"
            'dev = ["pgdorm[cli,testing]", "pytest", "pytest-asyncio"]\n\n'
            "[tool.pgdorm]\n"
            f'app = "{pkg}.db:APP"\n\n'
            "[tool.pytest.ini_options]\n"
            'asyncio_mode = "auto"\n'
        ),
    }
    written: list[Path] = []
    for path, content in files.items():
        if not path.exists():
            path.write_text(content, encoding="utf-8")
            written.append(path)
    return written
