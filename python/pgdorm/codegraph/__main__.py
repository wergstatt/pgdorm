"""Entry point for `python -m pgdorm.codegraph` (CLI lands with `_cli`)."""

import sys


def main() -> int:
    sys.stderr.write("pgdorm.codegraph CLI is not yet installed in this build.\n")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
