"""Lazy CLI entrypoint facade for `pgdorm-codegraph` (`run_cli` and `main`)."""

import asyncio
from collections.abc import Sequence
from typing import TextIO


async def run_cli(
    argv: Sequence[str] | None = None,
    *,
    in_stream: TextIO | None = None,
    out_stream: TextIO | None = None,
    err_stream: TextIO | None = None,
) -> int:
    """Async entrypoint for `pgdorm-codegraph`, returning a POSIX exit code."""
    from pgdorm.codegraph._cli._typer_app import run_typer_cli  # noqa: PLC0415

    return await run_typer_cli(
        argv,
        in_stream=in_stream,
        out_stream=out_stream,
        err_stream=err_stream,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Console script entry point (`pgdorm-codegraph`), returning a POSIX exit code."""
    return asyncio.run(run_cli(argv))
