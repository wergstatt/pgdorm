"""Single-source project scaffolding for `pgdorm init` and `starter/`."""

from pathlib import Path

from pgdorm.runtime import engine_version


def render_project_files(package: str, *, min_pgdorm_version: str | None = None) -> dict[Path, str]:
    """Render relative file paths and contents for a starter `pgdorm` project."""
    pkg = package.strip()
    if not pkg or not pkg.isidentifier():
        raise ValueError(f"Invalid Python package name: {package!r}")
    min_ver = engine_version() if min_pgdorm_version is None else min_pgdorm_version.strip()
    dep_spec = f"pgdorm>={min_ver}" if min_ver else "pgdorm"
    return {
        Path(pkg) / "__init__.py": f'"""Application package `{pkg}`."""\n',
        Path(pkg) / "migrations" / "__init__.py": '"""Versioned migrations package."""\n',
        Path(pkg) / "models.py": (
            '"""Declarative PostgreSQL schema models."""\n\n'
            "from datetime import date, datetime, time\n"
            "from decimal import Decimal\n"
            "from typing import Annotated\n"
            "from uuid import UUID\n\n"
            "import pgdorm as pgd\n"
            "from pgdorm import Col\n\n\n"
            'class Region(pgd.Table, schema="public"):\n'
            "    region_id: Col[int] = pgd.pk()\n"
            "    code: Col[str] = pgd.col(unique=True)\n"
            "    name: Col[str]\n\n\n"
            'class Dormitory(pgd.Table, schema="public"):\n'
            "    dormitory_id: Col[int] = pgd.pk()\n"
            "    region_id: Col[int | None] = pgd.fk(\n"
            "        Region, default=None, on_delete=pgd.enums.OnDelete.SET_NULL\n"
            "    )\n"
            "    code: Col[str] = pgd.col(unique=True)\n"
            "    name: Col[str]\n"
            "    city: Col[str]\n"
            "    timezone: Col[str]\n"
            "    check_in: Col[time] = pgd.col(default=time(15, 0))\n"
            "    check_out: Col[time] = pgd.col(default=time(11, 0))\n"
            "    city_tax: Col[Annotated[Decimal, pgd.types.Numeric(10, 2)]] = pgd.col(\n"
            '        default=Decimal("2.50")\n'
            "    )\n"
            "    opened_on: Col[date]\n\n\n"
            'class Guest(pgd.Table, schema="public"):\n'
            "    guest_id: Col[int] = pgd.pk()\n"
            "    public_id: Col[UUID] = pgd.public_id()\n"
            "    email: Col[str] = pgd.col(unique=True)\n"
            "    first_name: Col[str]\n"
            "    last_name: Col[str]\n"
            "    phone: Col[str | None] = pgd.col(default=None)\n"
            "    created_at: Col[datetime] = pgd.col(\n"
            "        default=pgd.fn.now(), server_managed=True\n"
            "    )\n\n\n"
            "SCHEMA = pgd.Registry(Region, Dormitory, Guest)\n"
        ),
        Path(pkg) / "db.py": (
            '"""MigrationApp and database entrypoint."""\n\n'
            "from pathlib import Path\n\n"
            "import pgdorm.migrate as pgdm\n"
            f"from {pkg}.models import SCHEMA\n\n"
            "APP = pgdm.MigrationApp(\n"
            "    SCHEMA,\n"
            f'    migrations=pgdm.discover_migrations(package="{pkg}.migrations"),\n'
            '    migrations_dir=Path(__file__).parent / "migrations",\n'
            ")\n"
        ),
        Path("tests") / "conftest.py": (
            '"""Pytest fixtures backed by disposable PostgreSQL schemas."""\n\n'
            f"from {pkg}.models import SCHEMA\n"
            "from pgdorm.testing import make_db_fixtures\n\n"
            "globals().update(make_db_fixtures(SCHEMA))\n"
        ),
        Path("tests") / "test_migrations.py": (
            '"""Verify versioned migrations upgrade cleanly and leave zero drift."""\n\n'
            "import pgdorm as pgd\n"
            f"from {pkg}.db import APP\n\n\n"
            "async def test_migrations_upgrade_cleanly(db: pgd.Pool) -> None:\n"
            "    await APP.upgrade(db)\n"
            "    drift = await APP.check_drift(db)\n"
            "    assert drift.in_sync\n"
        ),
        Path("pyproject.toml"): (
            "[project]\n"
            f'name = "{pkg}"\n'
            'version = "0.1.0"\n'
            'requires-python = ">=3.14"\n'
            f'dependencies = ["{dep_spec}"]\n\n'
            "[dependency-groups]\n"
            'dev = ["pgdorm[testing]", "pytest", "pytest-asyncio"]\n\n'
            "[tool.pgdorm]\n"
            f'app = "{pkg}.db:APP"\n\n'
            "[tool.pytest.ini_options]\n"
            'asyncio_mode = "auto"\n'
        ),
    }


def scaffold_project(
    package: str,
    project_dir: Path,
    *,
    min_pgdorm_version: str | None = None,
    overwrite: bool = False,
) -> list[Path]:
    """Create a starter `pgdorm` project layout inside `project_dir`."""
    files = render_project_files(package, min_pgdorm_version=min_pgdorm_version)
    written: list[Path] = []
    for rel, content in files.items():
        path = project_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if overwrite or not path.exists():
            path.write_text(content, encoding="utf-8")
            written.append(path)
    return written
