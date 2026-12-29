"""Shared Typer CLI runner returning an integer exit code for `bench` entrypoints."""

from collections.abc import Sequence

import typer


def run_typer_app(app: typer.Typer, argv: Sequence[str] | None = None) -> int:
    """Invoke a Typer app in standalone mode and return its integer exit code."""
    cmd = typer.main.get_command(app)
    try:
        cmd.main(
            args=list(argv) if argv is not None else None,
            prog_name=app.info.name,
            standalone_mode=True,
        )
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    return 0
