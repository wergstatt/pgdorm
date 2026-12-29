"""Typed PostgreSQL 18/19 DDL emitter (`CompiledDdl`)."""

from dataclasses import dataclass
from typing import Literal

from pgdorm.model import QueryBuildError, TableIrSpec
from pgdorm.query._clauses import qual_ident, quote_ident
from pgdorm.query._compile._ddl_alter import AlterIndexDdlMixin
from pgdorm.query._compile._ddl_rbac import RbacDdlMixin
from pgdorm.query._compile._ddl_table import build_create_table_sql
from pgdorm.query._compile._ddl_table_ops import TableOpsDdlMixin
from pgdorm.query._compile._sql_fmt import format_ddl_drop

type _S = str | None

_CREATE_DB_STRATEGIES: dict[str, str] = {"wal_log": "WAL_LOG", "file_copy": "FILE_COPY"}


@dataclass(frozen=True, kw_only=True, slots=True)
class CompiledDdl(TableOpsDdlMixin, AlterIndexDdlMixin, RbacDdlMixin):
    """Typed, SQL-injection-free compiled PostgreSQL DDL statement."""

    sql: str
    requires_pg19: bool = False

    @classmethod
    def _drop(
        cls, kind: str, target: str, *, if_exists: bool, cascade: bool = False, suffix: str = ""
    ) -> CompiledDdl:
        return cls(
            sql=format_ddl_drop(kind, target, if_exists=if_exists, cascade=cascade, suffix=suffix)
        )

    @classmethod
    def create_database(
        cls,
        name: str,
        *,
        template: _S = None,
        strategy: Literal["wal_log", "file_copy"] | None = None,
    ) -> CompiledDdl:
        tpl = f" TEMPLATE {quote_ident(template)}" if template else ""
        if strategy is None:
            strat = ""
        else:
            strat_sql = _CREATE_DB_STRATEGIES.get(strategy)
            if strat_sql is None:
                raise QueryBuildError(
                    f"create_database() strategy must be 'wal_log', 'file_copy', or None, "
                    f"got {strategy!r}"
                )
            strat = f" STRATEGY = {strat_sql}"
        return cls(sql=f"CREATE DATABASE {quote_ident(name)}{tpl}{strat}")

    @classmethod
    def drop_database(
        cls, name: str, *, if_exists: bool = True, force: bool = False
    ) -> CompiledDdl:
        return cls._drop(
            "DATABASE",
            quote_ident(name),
            if_exists=if_exists,
            suffix=" WITH (FORCE)" if force else "",
        )

    @classmethod
    def create_schema(cls, schema: str, *, if_not_exists: bool = True) -> CompiledDdl:
        return cls(
            sql=f"CREATE SCHEMA {'IF NOT EXISTS ' if if_not_exists else ''}{quote_ident(schema)}"
        )

    @classmethod
    def drop_schema(
        cls, schema: str, *, if_exists: bool = True, cascade: bool = False
    ) -> CompiledDdl:
        return cls._drop("SCHEMA", quote_ident(schema), if_exists=if_exists, cascade=cascade)

    @classmethod
    def create_table(cls, spec: TableIrSpec, *, if_not_exists: bool = True) -> CompiledDdl:
        return cls(sql=build_create_table_sql(spec, if_not_exists=if_not_exists))

    @classmethod
    def _table_ir_extra_ddls(cls, spec: TableIrSpec, schema: _S) -> list[CompiledDdl]:
        ddls: list[CompiledDdl] = []
        if spec.comment is not None:
            ddls.append(cls.comment_on_table(schema, spec.name, spec.comment))
        for col in spec.columns:
            if col.comment is not None:
                ddls.append(cls.comment_on_column(schema, spec.name, col.name, col.comment))
        if spec.rls_enabled:
            ddls.append(cls.enable_rls(schema, spec.name, force=False))
        if spec.rls_forced:
            ddls.append(cls.enable_rls(schema, spec.name, force=True))
        for pol in spec.policies:
            ddls.append(
                cls.create_policy(
                    schema,
                    spec.name,
                    pol.name,
                    cmd=str(pol.cmd),
                    roles=pol.roles,
                    using_sql=pol.using_sql,
                    with_check_sql=pol.with_check_sql,
                    permissive=pol.permissive,
                )
            )
        if spec.append_only:
            eff_schema = schema or "public"
            ddls.append(cls.create_append_only_function(eff_schema))
            ddls.append(cls.create_append_only_trigger(eff_schema, spec.name))
            ddls.append(cls.create_append_only_truncate_trigger(eff_schema, spec.name))
        return ddls

    @classmethod
    def create_table_from_ir(
        cls, spec: TableIrSpec, *, if_not_exists: bool = True
    ) -> list[CompiledDdl]:
        """Compile a `TableIrSpec` into ordered CREATE TABLE, indexes, comments, RLS, triggers."""
        schema = "pg_temp" if spec.temp_mode is not None else spec.schema
        return [
            cls.create_table(spec, if_not_exists=if_not_exists),
            *(
                cls.create_index(ix, if_not_exists=if_not_exists, schema=schema, table=spec.name)
                for ix in spec.indexes
            ),
            *cls._table_ir_extra_ddls(spec, schema),
        ]

    @classmethod
    def drop_table(
        cls, schema: _S, table: str, *, if_exists: bool = True, cascade: bool = False
    ) -> CompiledDdl:
        return cls._drop("TABLE", qual_ident(schema, table), if_exists=if_exists, cascade=cascade)

    @classmethod
    def analyze_table(cls, schema: _S, table: str) -> CompiledDdl:
        return cls(sql=f"ANALYZE {qual_ident(schema, table)}")

    @classmethod
    def reindex_index(cls, schema: _S, name: str, *, concurrently: bool = False) -> CompiledDdl:
        conc = "CONCURRENTLY " if concurrently else ""
        return cls(sql=f"REINDEX INDEX {conc}{qual_ident(schema, name)}")

    @classmethod
    def reindex_table(cls, schema: _S, table: str, *, concurrently: bool = False) -> CompiledDdl:
        conc = "CONCURRENTLY " if concurrently else ""
        return cls(sql=f"REINDEX TABLE {conc}{qual_ident(schema, table)}")

    @classmethod
    def repack_table(
        cls,
        schema: _S,
        table: str,
        *,
        concurrently: bool = True,
        analyze: bool = False,
        using_index: _S = None,
    ) -> CompiledDdl:
        opts = [*("CONCURRENTLY",) * concurrently, *("ANALYZE",) * analyze]
        opt_sql = f"({', '.join(opts)}) " if opts else ""
        idx_sql = f" USING INDEX {quote_ident(using_index)}" if using_index else ""
        return cls(sql=f"REPACK {opt_sql}{qual_ident(schema, table)}{idx_sql}", requires_pg19=True)

    @classmethod
    def deallocate_all(cls) -> CompiledDdl:
        return cls(sql="DEALLOCATE ALL")
