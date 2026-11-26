from collections.abc import Awaitable
from typing import Any

def engine_version() -> str: ...
def min_postgres_version() -> int: ...

class RustExpr:
    @staticmethod
    def column(name: str) -> RustExpr: ...
    @staticmethod
    def param(value: Any, pg_type: str) -> RustExpr: ...
    @staticmethod
    def binary(left: RustExpr, op: str, right: RustExpr) -> RustExpr: ...
    @staticmethod
    def is_null(inner: RustExpr) -> RustExpr: ...
    @staticmethod
    def is_not_null(inner: RustExpr) -> RustExpr: ...
    @staticmethod
    def not_(inner: RustExpr) -> RustExpr: ...

class RustPool:
    @staticmethod
    def connect(
        dsn: str,
        max_size: int = 8,
        search_path: str | None = None,
    ) -> Awaitable[RustPool]: ...
    @property
    def server_version_num(self) -> int: ...
    @property
    def is_pg19(self) -> bool: ...
    def create_table(
        self,
        table_spec: dict[str, Any],
        schema_override: str | None = None,
    ) -> Awaitable[list[str]]: ...
    def execute_raw(self, sql: str) -> Awaitable[None]: ...
    def execute_insert(
        self,
        schema: str | None,
        table: str,
        columns: list[str],
        values: list[Any],
        value_types: list[str],
        returning: list[str],
    ) -> Awaitable[list[tuple[Any, ...]]]: ...
    def execute_select(
        self,
        schema: str | None,
        table: str,
        columns: list[str],
        filter: RustExpr | None = None,
        order_by: list[tuple[str, bool, bool]] | None = None,
        limit: int | None = None,
    ) -> Awaitable[list[tuple[Any, ...]]]: ...
