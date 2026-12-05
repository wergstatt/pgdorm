import sys

from docsgen.lint import check_all
from docsgen.sync import sync
from docsgen.usage_index import format_coverage_report

USAGE = "usage: python tools/docsgen [sync | check | coverage-report]"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    cmd = args[0] if args else "check"
    if cmd == "sync":
        changed = sync()
        for path in changed:
            print(f"synced {path}")
        print(f"OK: {len(changed)} file(s) regenerated")
        return 0
    if cmd == "check":
        errors = check_all()
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        if errors:
            return 1
        print("OK: book regions, registry, comics and art are in sync")
        return 0
    if cmd == "coverage-report":
        print(format_coverage_report())
        return 0
    print(USAGE, file=sys.stderr)
    return 2
