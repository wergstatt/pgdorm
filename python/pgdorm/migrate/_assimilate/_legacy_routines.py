"""Migrate-only legacy PL/pgSQL routine loader with checksum tracking and `plpgsql_check`."""

import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.enums import RoutineCheck, _require_enum
from pgdorm.migrate._catalog import MigrationError, extension_installed
from pgdorm.model import Table
from pgdorm.query import func, lit, select_expr
from pgdorm.runtime import Pool, Transaction

_ROUTINE_SKIP_RE = re.compile(
    r"\bBEGIN\s+ATOMIC\b.*?\bEND\b|--[^\n]*|/\*(?:[^*]|\*(?!/))*\*/|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|(\$[A-Za-z0-9_]*\$).*?\1|;",
    re.DOTALL | re.IGNORECASE,
)
_LEAD_COMMENT_RE = re.compile(r"^(?:\s|--[^\n]*(?:\n|$)|/\*(?:[^*]|\*(?!/))*\*/)+")
_ROUTINE_STMT_RE = re.compile(
    r"^(?:CREATE\s+(?:OR\s+REPLACE\s+)?(?:FUNCTION|PROCEDURE)|COMMENT\s+ON\s+(?:FUNCTION|PROCEDURE))\b",
    re.IGNORECASE,
)


def _normalize_table_key(item: type[Table] | tuple[str, str]) -> tuple[str, str]:
    return item if isinstance(item, tuple) else (item.__pg_schema__ or "public", item.__pg_table__)


def _check_routine_stmt(part: str, file_path: Path) -> None:
    if not _ROUTINE_STMT_RE.match(part):
        raise ValueError(
            f"pgm.legacy_routines({file_path}) only allows CREATE/COMMENT FUNCTION/PROCEDURE DDL"
        )


def _validate_routine_sql(sql: str, file_path: Path) -> None:
    start, found = 0, False
    for m in _ROUTINE_SKIP_RE.finditer(sql):
        if m.group(0) == ";":
            if part := _LEAD_COMMENT_RE.sub("", sql[start : m.start()].strip()):
                found = True
                _check_routine_stmt(part, file_path)
            start = m.end()
    if tail := _LEAD_COMMENT_RE.sub("", sql[start:].strip()):
        found = True
        _check_routine_stmt(tail, file_path)
    if not found:
        raise ValueError(f"pgm.legacy_routines({file_path}) requires a non-empty SQL file")


@dataclass(frozen=True, kw_only=True, slots=True)
class LegacyRoutines:
    """Managed legacy SQL/PLpgSQL routine file tracked by SHA-256 checksum in `pgdorm.migrate`."""

    path: Path
    sql: str
    checksum: str
    depends_on: tuple[tuple[str, str], ...]
    check: RoutineCheck

    def to_ddl(self) -> RustCompiledDdl:
        """Return the sealed `RustCompiledDdl` carrier for this legacy routine file."""
        return RustCompiledDdl.legacy_routine(self.sql)

    def has_changed(self, previous_checksum: str | None) -> bool:
        """Return True if the file's SHA-256 checksum differs from `previous_checksum`."""
        return previous_checksum != self.checksum

    def needs_recheck(self, changed_tables: Iterable[type[Table] | tuple[str, str]]) -> bool:
        """Return True if any `depends_on` table is present in `changed_tables`."""
        changed = {_normalize_table_key(t) for t in changed_tables}
        return any(dep in changed for dep in self.depends_on)

    async def apply_and_verify(
        self,
        target: Pool | Transaction,
        *,
        changed_tables: Iterable[type[Table] | tuple[str, str]] = (),
        routine_signatures: Sequence[str] = (),
    ) -> list[str]:
        """Apply the legacy routine DDL and run transactional `plpgsql_check` when configured."""
        ddl = self.to_ddl()
        changed_list = list(changed_tables)
        should_check = self.check is RoutineCheck.PLPGSQL_CHECK and (
            not changed_list or self.needs_recheck(changed_list)
        )
        if isinstance(target, Pool):  # pragma: no branch
            async with target.transaction() as tx:
                return await self._exec_in_tx(tx, ddl, should_check, routine_signatures)
        return await self._exec_in_tx(  # pragma: no cover
            target, ddl, should_check, routine_signatures
        )

    async def _exec_in_tx(
        self,
        tx: Transaction,
        ddl: RustCompiledDdl,
        should_check: bool,
        routine_signatures: Sequence[str],
    ) -> list[str]:
        await tx._rust.execute_ddl(ddl)
        if not should_check or not routine_signatures:  # pragma: no cover
            return []
        if not await extension_installed(tx, "plpgsql_check"):
            return []
        # pragma: no cover - requires optional plpgsql_check extension
        diagnostics: list[str] = []  # pragma: no cover
        for sig in routine_signatures:  # pragma: no cover
            rows = await tx.all(
                select_expr(
                    func("plpgsql_check_function", lit(sig), returns=str).alias("diag")
                ).allow_unprobeable(
                    reason="optional third-party plpgsql_check_function SRF diagnostic"
                )
            )
            diagnostics.extend(str(r[0]) for r in rows if r[0])
        if diagnostics:  # pragma: no cover
            raise MigrationError(
                f"plpgsql_check failed for {self.path.name}: " + "; ".join(diagnostics)
            )
        return diagnostics  # pragma: no cover


def legacy_routines(
    path: str | Path,
    *,
    depends_on: Sequence[type[Table]] = (),
    check: RoutineCheck = RoutineCheck.PLPGSQL_CHECK,
) -> LegacyRoutines:
    """Load a legacy `.sql` routine file for `pgdorm.migrate` with checksum tracking."""
    _require_enum(check, RoutineCheck, param="check")
    file_path = Path(path)
    sql = file_path.read_text(encoding="utf-8").strip()
    if not sql:
        raise ValueError(f"pgm.legacy_routines({file_path}) requires a non-empty SQL file")
    _validate_routine_sql(sql, file_path)
    return LegacyRoutines(
        path=file_path,
        sql=sql,
        checksum=hashlib.sha256(sql.encode("utf-8")).hexdigest(),
        depends_on=tuple(_normalize_table_key(tbl) for tbl in depends_on),
        check=check,
    )
