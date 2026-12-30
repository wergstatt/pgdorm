"""Standalone mutation audit verifying local `.testmondata` catches injected bugs.

Run manually or weekly (never on every push):
    uv run --no-sync python tools/check_testmon_selection.py --count 5
"""

import ast
import random
import subprocess
import sys
from pathlib import Path
from typing import Annotated

import typer

from cli_runner import run_typer_app

REPO_ROOT = Path(__file__).resolve().parent.parent

app = typer.Typer(
    name="check_testmon_selection.py",
    help="Inject random single-line mutations and verify local testmon catches each bug.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


def _candidate_mutation(
    child: ast.AST, fn_name: str, lines: list[str]
) -> tuple[int, str, str, str] | None:
    if isinstance(child, ast.Return) and child.value is not None and child.lineno:
        ln = lines[child.lineno - 1]
        if "return " in ln and "return None" not in ln and "\n" in ln:
            indent = ln[: len(ln) - len(ln.lstrip())]
            return (child.lineno, fn_name, ln, f"{indent}return None\n")
    if isinstance(child, ast.If) and child.lineno:
        ln = lines[child.lineno - 1]
        stripped = ln.lstrip()
        if stripped.startswith("if ") and stripped.rstrip().endswith(":"):
            indent = ln[: len(ln) - len(stripped)]
            cond = stripped[3:].rstrip()[:-1]
            return (child.lineno, fn_name, ln, f"{indent}if not ({cond}):\n")
    return None


def _mutate_source(src: str, rng: random.Random) -> tuple[str, str] | None:
    """Mutate one condition or return statement inside a random function; return (new_src, desc)."""
    tree = ast.parse(src)
    lines = src.splitlines(keepends=True)
    candidates = [
        cand
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        for child in ast.walk(node)
        if (cand := _candidate_mutation(child, node.name, lines)) is not None
    ]
    if not candidates:
        return None
    lineno, fn_name, orig, repl = rng.choice(candidates)
    lines[lineno - 1] = repl
    return "".join(lines), f"{fn_name}:{lineno} ({orig.strip()} -> {repl.strip()})"


@app.command()
def _cmd(
    *,
    count: Annotated[int, typer.Option("--count", help="Number of random mutations to test.")] = 5,
    seed: Annotated[int, typer.Option("--seed", help="Random seed for reproducibility.")] = 42,
    root: Annotated[Path, typer.Option("--root", help="Repository root.")] = REPO_ROOT,
) -> None:
    resolved = root.resolve()
    if not (resolved / ".testmondata").is_file():
        print(
            "Missing .testmondata — run `python tools/impact.py --record` first.", file=sys.stderr
        )
        raise typer.Exit(2)
    rng = random.Random(seed)  # noqa: S311
    py_files = sorted((resolved / "python" / "pgdorm").rglob("*.py"))
    rng.shuffle(py_files)
    tested = 0
    missed: list[str] = []
    for path in py_files:
        if tested >= count:
            break
        orig = path.read_text(encoding="utf-8")
        mut = _mutate_source(orig, rng)
        if mut is None:
            continue
        new_src, desc = mut
        rel = path.relative_to(resolved).as_posix()
        tested += 1
        try:
            path.write_text(new_src, encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "--testmon-forceselect",
                    "--testmon-nocollect",
                    "-m",
                    "unit or architecture or typing",
                    "-q",
                    "-x",
                ],
                cwd=resolved,
                capture_output=True,
                text=True,
                check=False,
            )
        finally:
            path.write_text(orig, encoding="utf-8")
        caught = proc.returncode not in (0, 5)
        status = "CAUGHT" if caught else "MISSED"
        print(f"[{status}] {rel} :: {desc} (rc={proc.returncode})")
        if not caught:
            missed.append(f"{rel} :: {desc}")
    if missed:
        print(f"\nERROR: {len(missed)}/{tested} mutations missed by testmon.", file=sys.stderr)
        raise typer.Exit(1)
    print(f"\nOK: {tested}/{tested} injected bugs caught by local .testmondata.")


def main(argv: list[str] | None = None) -> int:
    return run_typer_app(app, argv if argv is not None else sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
