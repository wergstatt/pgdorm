"""`pgdorm.migrate._cli` facade: CLI entry points and bundled Agent Skills installer."""

from pgdorm.migrate._cli._app import main, run_cli
from pgdorm.migrate._cli._format import format_pg_error, format_plan
from pgdorm.migrate._cli._skills import BUNDLED_SKILLS, install_skills

__all__ = [
    "BUNDLED_SKILLS",
    "format_pg_error",
    "format_plan",
    "install_skills",
    "main",
    "run_cli",
]
