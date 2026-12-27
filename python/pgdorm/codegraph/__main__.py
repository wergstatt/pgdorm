"""`python -m pgdorm.codegraph` entrypoint."""

from pgdorm.codegraph._cli import main

__all__ = ["main"]

if __name__ == "__main__":
    raise SystemExit(main())
