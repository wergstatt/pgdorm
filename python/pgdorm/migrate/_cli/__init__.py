"""`pgdorm.migrate._cli` facade: CLI entry points and bundled Agent Skills installer."""

from pgdorm.migrate._cli._app import main as main
from pgdorm.migrate._cli._app import run_cli as run_cli
from pgdorm.migrate._cli._format import format_pg_error as format_pg_error
from pgdorm.migrate._cli._format import format_plan as format_plan
from pgdorm.migrate._cli._skills import BUNDLED_SKILLS as BUNDLED_SKILLS
from pgdorm.migrate._cli._skills import install_skills as install_skills
