"""Typed PostgreSQL 18/19 DDL emitter (`CompiledDdl`)."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pgdorm.model import TableIrSpec
from pgdorm.query._compile._ddl_alter import (
    CollationDdlOptions,
    IndexDdlOptions,
    IndexSpecProto,
    QualifiedIndexSpecProto,
    sql_attach_partition,
    sql_comment,
    sql_create_collation,
    sql_create_extension,
    sql_create_index,
    sql_create_partition,
    sql_detach_partition,
    sql_drop_index,
)
from pgdorm.query._compile._ddl_rbac import (
    sql_alter_default_privileges,
    sql_create_policy,
    sql_create_role,
    sql_disable_rls,
    sql_drop_policy,
    sql_drop_role,
    sql_enable_rls,
    sql_grant,
)
from pgdorm.query._compile._ddl_table import (
    TableOpsDdlMixin,
    build_create_table_sql,
    build_table_ir_extra_sqls,
)
from pgdorm.query._compile._ddl_table_ops import sql_create_database, sql_repack_table
from pgdorm.query._compile._ddl_validate import qual_ident, quote_ident
from pgdorm.query._compile._sql_fmt import format_ddl_drop


@dataclass(frozen=True, kw_only=True, slots=True)
class CompiledDdl(TableOpsDdlMixin):
    """Typed, SQL-injection-free compiled PostgreSQL DDL statement."""

    sql: str
    requires_pg19: bool = False

    @classmethod
    def create_database(
        cls,
        name: str,
        *,
        template: str | None = None,
        strategy: Literal["wal_log", "file_copy"] | None = None,
    ) -> CompiledDdl:
        return cls(sql=sql_create_database(name, template=template, strategy=strategy))

    @classmethod
    def drop_database(
        cls, name: str, *, if_exists: bool = True, force: bool = False
    ) -> CompiledDdl:
        suffix = " WITH (FORCE)" if force else ""
        return cls(
            sql=format_ddl_drop("DATABASE", quote_ident(name), if_exists=if_exists, suffix=suffix)
        )

    @classmethod
    def create_schema(cls, schema: str, *, if_not_exists: bool = True) -> CompiledDdl:
        ine = "IF NOT EXISTS " if if_not_exists else ""
        return cls(sql=f"CREATE SCHEMA {ine}{quote_ident(schema)}")

    @classmethod
    def drop_schema(
        cls, schema: str, *, if_exists: bool = True, cascade: bool = False
    ) -> CompiledDdl:
        return cls(
            sql=format_ddl_drop("SCHEMA", quote_ident(schema), if_exists=if_exists, cascade=cascade)
        )

    @classmethod
    def create_extension(
        cls,
        name: str,
        *,
        schema: str | None = None,
        version: str | None = None,
        if_not_exists: bool = True,
    ) -> CompiledDdl:
        return cls(
            sql=sql_create_extension(
                name, schema=schema, version=version, if_not_exists=if_not_exists
            )
        )

    @classmethod
    def drop_extension(
        cls, name: str, *, if_exists: bool = True, cascade: bool = False
    ) -> CompiledDdl:
        return cls(
            sql=format_ddl_drop(
                "EXTENSION", quote_ident(name), if_exists=if_exists, cascade=cascade
            )
        )

    @classmethod
    def create_collation(
        cls, schema: str | None, name: str, *, options: CollationDdlOptions
    ) -> CompiledDdl:
        return cls(sql=sql_create_collation(schema, name, options=options))

    @classmethod
    def drop_collation(
        cls, schema: str | None, name: str, *, if_exists: bool = True, cascade: bool = False
    ) -> CompiledDdl:
        return cls(
            sql=format_ddl_drop(
                "COLLATION", qual_ident(schema, name), if_exists=if_exists, cascade=cascade
            )
        )

    @classmethod
    def create_table(cls, spec: TableIrSpec, *, if_not_exists: bool = True) -> CompiledDdl:
        return cls(sql=build_create_table_sql(spec, if_not_exists=if_not_exists))

    @classmethod
    def create_table_from_ir(
        cls, spec: TableIrSpec, *, if_not_exists: bool = True
    ) -> list[CompiledDdl]:
        """Compile a `TableIrSpec` into ordered CREATE TABLE, indexes, comments, RLS, triggers."""
        ddls: list[CompiledDdl] = [cls.create_table(spec, if_not_exists=if_not_exists)]
        schema = "pg_temp" if spec.temp_mode is not None else spec.schema
        for idx in spec.indexes:
            ddls.append(
                cls.create_index(idx, if_not_exists=if_not_exists, schema=schema, table=spec.name)
            )
        ddls.extend(cls(sql=s) for s in build_table_ir_extra_sqls(spec, schema))
        return ddls

    @classmethod
    def drop_table(
        cls, schema: str | None, table: str, *, if_exists: bool = True, cascade: bool = False
    ) -> CompiledDdl:
        return cls(
            sql=format_ddl_drop(
                "TABLE", qual_ident(schema, table), if_exists=if_exists, cascade=cascade
            )
        )

    @classmethod
    def create_index(
        cls,
        spec: IndexSpecProto,
        *,
        if_not_exists: bool = True,
        schema: str | None = None,
        table: str | None = None,
        only: bool = False,
    ) -> CompiledDdl:
        if isinstance(spec, QualifiedIndexSpecProto):
            idx_schema = spec.schema if spec.schema is not None else schema
            idx_table = spec.table or table or ""
            concurrently = spec.concurrently
        else:
            idx_schema = schema
            idx_table = table or ""
            concurrently = False
        opts = IndexDdlOptions(
            unique=spec.unique,
            nulls_not_distinct=spec.nulls_not_distinct,
            concurrently=concurrently,
            if_not_exists=if_not_exists,
            using=str(spec.using) if spec.using is not None else None,
            where_sql=spec.where_sql,
            column_orders=(
                tuple(str(o) for o in spec.column_orders)
                if spec.column_orders is not None
                else None
            ),
            opclasses=spec.opclasses,
            exprs=spec.exprs,
            include=spec.include,
            storage_params=spec.storage_params,
            only=only,
        )
        return cls(
            sql=sql_create_index(
                idx_schema,
                idx_table,
                spec.name,
                spec.columns,
                options=opts,
            )
        )

    @classmethod
    def drop_index(
        cls,
        schema: str | None,
        name: str,
        *,
        concurrently: bool = False,
        if_exists: bool = True,
    ) -> CompiledDdl:
        return cls(sql=sql_drop_index(schema, name, concurrently=concurrently, if_exists=if_exists))

    @classmethod
    def create_partition(
        cls,
        schema: str | None,
        parent: str,
        name: str,
        *,
        for_values: str | None = None,
        is_default: bool = False,
        if_not_exists: bool = True,
        part_schema: str | None = None,
    ) -> CompiledDdl:
        return cls(
            sql=sql_create_partition(
                schema,
                parent,
                name,
                for_values=for_values,
                is_default=is_default,
                if_not_exists=if_not_exists,
                part_schema=part_schema,
            )
        )

    @classmethod
    def attach_partition(
        cls,
        schema: str | None,
        parent: str,
        name: str,
        *,
        for_values: str | None = None,
        is_default: bool = False,
        part_schema: str | None = None,
    ) -> CompiledDdl:
        return cls(
            sql=sql_attach_partition(
                schema,
                parent,
                name,
                for_values=for_values,
                is_default=is_default,
                part_schema=part_schema,
            )
        )

    @classmethod
    def detach_partition(
        cls,
        schema: str | None,
        parent: str,
        name: str,
        *,
        concurrently: bool = False,
        finalize: bool = False,
        part_schema: str | None = None,
    ) -> CompiledDdl:
        return cls(
            sql=sql_detach_partition(
                schema,
                parent,
                name,
                concurrently=concurrently,
                finalize=finalize,
                part_schema=part_schema,
            )
        )

    @classmethod
    def comment_on_table(cls, schema: str | None, table: str, comment: str | None) -> CompiledDdl:
        return cls(sql=sql_comment("TABLE", qual_ident(schema, table), comment))

    @classmethod
    def comment_on_column(
        cls, schema: str | None, table: str, column: str, comment: str | None
    ) -> CompiledDdl:
        target = f"{qual_ident(schema, table)}.{quote_ident(column)}"
        return cls(sql=sql_comment("COLUMN", target, comment))

    @classmethod
    def comment_on_schema(cls, schema: str, comment: str | None) -> CompiledDdl:
        return cls(sql=sql_comment("SCHEMA", quote_ident(schema), comment))

    @classmethod
    def comment_on_index(cls, schema: str | None, name: str, comment: str | None) -> CompiledDdl:
        return cls(sql=sql_comment("INDEX", qual_ident(schema, name), comment))

    @classmethod
    def comment_on_constraint(
        cls, schema: str | None, table: str, name: str, comment: str | None
    ) -> CompiledDdl:
        target = f"{quote_ident(name)} ON {qual_ident(schema, table)}"
        return cls(sql=sql_comment("CONSTRAINT", target, comment))

    @classmethod
    def enable_rls(cls, schema: str | None, table: str, *, force: bool = False) -> CompiledDdl:
        return cls(sql=sql_enable_rls(schema, table, force=force))

    @classmethod
    def disable_rls(cls, schema: str | None, table: str, *, no_force: bool = False) -> CompiledDdl:
        return cls(sql=sql_disable_rls(schema, table, no_force=no_force))

    @classmethod
    def create_policy(
        cls,
        schema: str | None,
        table: str,
        name: str,
        *,
        cmd: str = "ALL",
        roles: Sequence[str] = (),
        using_sql: str | None = None,
        with_check_sql: str | None = None,
        permissive: bool = True,
    ) -> CompiledDdl:
        return cls(
            sql=sql_create_policy(
                schema,
                table,
                name,
                cmd=cmd,
                roles=roles,
                using_sql=using_sql,
                with_check_sql=with_check_sql,
                permissive=permissive,
            )
        )

    @classmethod
    def drop_policy(
        cls, schema: str | None, table: str, name: str, *, if_exists: bool = True
    ) -> CompiledDdl:
        return cls(sql=sql_drop_policy(schema, table, name, if_exists=if_exists))

    @classmethod
    def create_role(
        cls,
        name: str,
        *,
        login: bool = False,
        inherit: bool = True,
        bypassrls: bool = False,
        in_roles: Sequence[str] = (),
    ) -> CompiledDdl:
        return cls(
            sql=sql_create_role(
                name, login=login, inherit=inherit, bypassrls=bypassrls, in_roles=in_roles
            )
        )

    @classmethod
    def drop_role(cls, name: str, *, if_exists: bool = True) -> CompiledDdl:
        return cls(sql=sql_drop_role(name, if_exists=if_exists))

    @classmethod
    def grant(
        cls,
        privileges: Sequence[str],
        target_kind: str,
        target_sql: str,
        role: str,
        *,
        revoke: bool = False,
    ) -> CompiledDdl:
        return cls(sql=sql_grant(privileges, target_kind, target_sql, role, revoke=revoke))

    @classmethod
    def alter_default_privileges(
        cls,
        schema: str,
        role: str,
        object_kind: str,
        privileges: Sequence[str],
        *,
        for_role: str | None = None,
        revoke: bool = False,
    ) -> CompiledDdl:
        return cls(
            sql=sql_alter_default_privileges(
                schema, privileges, object_kind, role, for_role=for_role, revoke=revoke
            )
        )

    @classmethod
    def analyze_table(cls, schema: str | None, table: str) -> CompiledDdl:
        return cls(sql=f"ANALYZE {qual_ident(schema, table)}")

    @classmethod
    def reindex_index(
        cls, schema: str | None, name: str, *, concurrently: bool = False
    ) -> CompiledDdl:
        conc = "CONCURRENTLY " if concurrently else ""
        return cls(sql=f"REINDEX INDEX {conc}{qual_ident(schema, name)}")

    @classmethod
    def reindex_table(
        cls, schema: str | None, table: str, *, concurrently: bool = False
    ) -> CompiledDdl:
        conc = "CONCURRENTLY " if concurrently else ""
        return cls(sql=f"REINDEX TABLE {conc}{qual_ident(schema, table)}")

    @classmethod
    def repack_table(
        cls,
        schema: str | None,
        table: str,
        *,
        concurrently: bool = True,
        analyze: bool = False,
        using_index: str | None = None,
    ) -> CompiledDdl:
        return cls(
            sql=sql_repack_table(
                schema,
                table,
                concurrently=concurrently,
                analyze=analyze,
                using_index=using_index,
            ),
            requires_pg19=True,
        )

    @classmethod
    def deallocate_all(cls) -> CompiledDdl:
        return cls(sql="DEALLOCATE ALL")
