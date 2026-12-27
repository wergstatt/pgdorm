"""Module entry point (`python -m pgdorm.migrate`)."""

from pgdorm.migrate._cli import main

if __name__ == "__main__":
    raise SystemExit(main())
