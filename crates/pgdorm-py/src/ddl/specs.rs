//! `#[derive(FromPyObject)]` DDL FFI specification structs for `PyCompiledDdl`.

use pgdorm_compiler::{
    ddl::{format_create_index_sql, CreateIndexSqlSpec},
    BackfillEnumFkSpec, CreatePolicySpec, DdlColumn, DdlFk, DdlStmt, GrantScope,
    IdentitySeqOptions,
};
use pgdorm_ir::{
    validate_sql_ident_path, IndexColumnOrder, PartitionSpec, PartitionStrategy, ReferentialAction,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

#[derive(FromPyObject)]
pub(crate) struct PyRepackTableSpec {
    pub(crate) schema: String,
    pub(crate) table: String,
    pub(crate) using_index: Option<String>,
    pub(crate) concurrently: bool,
    pub(crate) analyze: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyDdlColSpec {
    pub(crate) name: String,
    pub(crate) pg_type: String,
    pub(crate) nullable: bool,
    pub(crate) identity: bool,
    pub(crate) default_sql: Option<String>,
    pub(crate) generated_expr: Option<String>,
    pub(crate) generated_stored: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyDdlFkSpec {
    pub(crate) name: String,
    pub(crate) columns: Vec<String>,
    pub(crate) ref_schema: Option<String>,
    pub(crate) ref_table: String,
    pub(crate) ref_columns: Vec<String>,
    pub(crate) on_delete: Option<String>,
    #[pyo3(default)]
    pub(crate) on_delete_columns: Vec<String>,
    pub(crate) deferrable: bool,
    pub(crate) initially_deferred: bool,
    pub(crate) enforced: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyDdlUniqueSpec {
    pub(crate) name: String,
    pub(crate) columns: Vec<String>,
    pub(crate) nulls_not_distinct: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyDdlTemporalSpec {
    pub(crate) name: String,
    pub(crate) columns: Vec<String>,
    pub(crate) range_column: String,
    pub(crate) is_primary_key: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyDdlCheckSpec {
    pub(crate) name: String,
    pub(crate) expr_sql: String,
    pub(crate) enforced: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyDdlPartitionSpec {
    pub(crate) strategy: String,
    pub(crate) columns: Vec<String>,
}

#[derive(FromPyObject)]
pub(crate) struct PyIdentitySeqOptions {
    pub(crate) start_with: Option<i64>,
    pub(crate) increment_by: Option<i64>,
    pub(crate) min_value: Option<i64>,
    pub(crate) max_value: Option<i64>,
    pub(crate) cache: Option<i64>,
    pub(crate) cycle: Option<bool>,
}

#[derive(FromPyObject)]
pub(crate) struct PyCreateTableSpec {
    pub(crate) schema: String,
    pub(crate) name: String,
    pub(crate) columns: Vec<PyDdlColSpec>,
    pub(crate) pk_columns: Vec<String>,
    pub(crate) uniques: Vec<PyDdlUniqueSpec>,
    pub(crate) temporals: Vec<PyDdlTemporalSpec>,
    pub(crate) fks: Vec<PyDdlFkSpec>,
    pub(crate) checks: Vec<PyDdlCheckSpec>,
    pub(crate) partition_by: Option<PyDdlPartitionSpec>,
}

#[derive(FromPyObject)]
pub(crate) struct PyCreateIndexSpec {
    pub(crate) schema: String,
    pub(crate) table: String,
    pub(crate) name: String,
    pub(crate) columns: Vec<String>,
    #[pyo3(default)]
    pub(crate) unique: bool,
    #[pyo3(default)]
    pub(crate) nulls_not_distinct: bool,
    #[pyo3(default)]
    pub(crate) concurrently: bool,
    #[pyo3(default)]
    pub(crate) where_sql: Option<String>,
    #[pyo3(default)]
    pub(crate) column_orders: Option<Vec<String>>,
    #[pyo3(default)]
    pub(crate) using: Option<String>,
    #[pyo3(default)]
    pub(crate) opclass: Option<String>,
    #[pyo3(default)]
    pub(crate) exprs: Vec<Option<String>>,
}

impl From<PyDdlColSpec> for DdlColumn {
    fn from(s: PyDdlColSpec) -> Self {
        Self {
            name: s.name,
            pg_type: s.pg_type,
            nullable: s.nullable,
            identity: s.identity,
            default_sql: s.default_sql,
            generated_expr: s.generated_expr,
            generated_stored: s.generated_stored,
        }
    }
}

impl TryFrom<PyDdlFkSpec> for DdlFk {
    type Error = PyErr;

    fn try_from(s: PyDdlFkSpec) -> PyResult<Self> {
        let on_delete = s
            .on_delete
            .as_deref()
            .map(|raw| ReferentialAction::parse(raw, s.on_delete_columns))
            .transpose()
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Self {
            name: s.name,
            columns: s.columns,
            ref_schema: s.ref_schema,
            ref_table: s.ref_table,
            ref_columns: s.ref_columns,
            on_delete,
            deferrable: s.deferrable,
            initially_deferred: s.initially_deferred,
            enforced: s.enforced,
        })
    }
}

pub(crate) fn build_create_table(spec: PyCreateTableSpec) -> PyResult<DdlStmt> {
    let fks = spec
        .fks
        .into_iter()
        .map(DdlFk::try_from)
        .collect::<PyResult<Vec<_>>>()?;
    let partition_by = spec
        .partition_by
        .map(|part| parse_partition_spec(&part.strategy, part.columns))
        .transpose()?;
    Ok(DdlStmt::CreateTable {
        schema: spec.schema,
        name: spec.name,
        columns: spec.columns.into_iter().map(Into::into).collect(),
        pk_columns: spec.pk_columns,
        uniques: spec
            .uniques
            .into_iter()
            .map(|u| (u.name, u.columns, u.nulls_not_distinct))
            .collect(),
        temporals: spec
            .temporals
            .into_iter()
            .map(|t| (t.name, t.columns, t.range_column, t.is_primary_key))
            .collect(),
        fks,
        checks: spec
            .checks
            .into_iter()
            .map(|c| (c.name, c.expr_sql, c.enforced))
            .collect(),
        partition_by,
    })
}

fn validate_partition_for_values(raw: &str) -> PyResult<()> {
    let trimmed = raw.trim();
    let upper = trimmed.to_ascii_uppercase();
    let valid_head = ["IN ", "IN(", "FROM ", "FROM(", "WITH ", "WITH("]
        .iter()
        .any(|p| upper.starts_with(p));
    if !valid_head || trimmed.contains('\0') {
        return Err(PyValueError::new_err(format!(
            "invalid partition FOR VALUES clause: {raw:?}"
        )));
    }
    let bytes = trimmed.as_bytes();
    let (mut in_single, mut depth, mut i) = (false, 0i32, 0usize);
    while i < bytes.len() {
        match bytes[i] {
            b'\'' if in_single && bytes.get(i + 1) == Some(&b'\'') => i += 1,
            b'\'' => in_single = !in_single,
            _ if in_single => {}
            b';' => {
                return Err(PyValueError::new_err(
                    "partition FOR VALUES clause must not contain ';'",
                ))
            }
            b'-' if bytes.get(i + 1) == Some(&b'-') => {
                return Err(PyValueError::new_err(
                    "partition FOR VALUES clause must not contain SQL comments",
                ));
            }
            b'/' if bytes.get(i + 1) == Some(&b'*') => {
                return Err(PyValueError::new_err(
                    "partition FOR VALUES clause must not contain SQL comments",
                ));
            }
            b'(' => depth += 1,
            b')' => {
                depth -= 1;
                if depth < 0 {
                    return Err(PyValueError::new_err(
                        "unbalanced parentheses in partition FOR VALUES clause",
                    ));
                }
            }
            _ => {}
        }
        i += 1;
    }
    if in_single || depth != 0 {
        return Err(PyValueError::new_err(
            "unterminated quote or parentheses in partition FOR VALUES clause",
        ));
    }
    Ok(())
}

pub(crate) fn build_create_partition(
    schema: Option<String>,
    parent: String,
    name: String,
    for_values: Option<String>,
    is_default: bool,
) -> PyResult<DdlStmt> {
    if !is_default {
        let Some(ref fv) = for_values else {
            return Err(PyValueError::new_err(
                "create_partition requires either `for_values=...` or `default=True`",
            ));
        };
        validate_partition_for_values(fv)?;
    }
    Ok(DdlStmt::CreatePartition {
        schema,
        parent,
        name,
        for_values,
        is_default,
    })
}

#[derive(FromPyObject)]
pub(crate) struct PyAttachPartitionSpec {
    #[pyo3(attribute("schema"))]
    pub schema: Option<String>,
    #[pyo3(attribute("parent"))]
    pub parent: String,
    #[pyo3(attribute("partition_schema"))]
    pub partition_schema: Option<String>,
    #[pyo3(attribute("partition"))]
    pub partition: String,
    #[pyo3(attribute("for_values"))]
    pub for_values: Option<String>,
    #[pyo3(attribute("is_default"))]
    pub is_default: bool,
}

pub(crate) fn build_attach_partition(spec: PyAttachPartitionSpec) -> PyResult<DdlStmt> {
    if !spec.is_default {
        let Some(ref fv) = spec.for_values else {
            return Err(PyValueError::new_err(
                "attach_partition requires either `bounds=...`/`for_values=...` or `default=True`",
            ));
        };
        validate_partition_for_values(fv)?;
    }
    Ok(DdlStmt::AttachPartition {
        schema: spec.schema,
        parent: spec.parent,
        partition_schema: spec.partition_schema,
        partition: spec.partition,
        for_values: spec.for_values,
        is_default: spec.is_default,
    })
}

#[derive(FromPyObject)]
pub(crate) struct PyDetachPartitionSpec {
    #[pyo3(attribute("schema"))]
    pub schema: Option<String>,
    #[pyo3(attribute("parent"))]
    pub parent: String,
    #[pyo3(attribute("partition_schema"))]
    pub partition_schema: Option<String>,
    #[pyo3(attribute("partition"))]
    pub partition: String,
    #[pyo3(attribute("concurrently"))]
    pub concurrently: bool,
    #[pyo3(attribute("finalize"))]
    pub finalize: bool,
}

pub(crate) fn build_detach_partition(spec: PyDetachPartitionSpec) -> PyResult<DdlStmt> {
    if spec.concurrently && spec.finalize {
        return Err(PyValueError::new_err(
            "detach_partition cannot combine `concurrently=True` and `finalize=True`",
        ));
    }
    Ok(DdlStmt::DetachPartition {
        schema: spec.schema,
        parent: spec.parent,
        partition_schema: spec.partition_schema,
        partition: spec.partition,
        concurrently: spec.concurrently,
        finalize: spec.finalize,
    })
}

pub(crate) fn parse_grant_scope(scope: &str) -> PyResult<GrantScope> {
    match scope {
        "schema_usage" => Ok(GrantScope::SchemaUsage),
        "all_tables" => Ok(GrantScope::AllTables),
        "all_sequences" => Ok(GrantScope::AllSequences),
        other => Err(PyValueError::new_err(format!(
            "unknown grant scope: {other}"
        ))),
    }
}

pub(crate) fn validate_opclass(opclass: Option<&str>) -> PyResult<()> {
    if let Some(oc) = opclass.map(str::trim).filter(|s| !s.is_empty()) {
        if !validate_sql_ident_path(oc) {
            return Err(PyValueError::new_err(format!(
                "invalid PostgreSQL index operator class: {oc:?}"
            )));
        }
    }
    Ok(())
}

pub(crate) fn parse_index_orders(raw: &[String]) -> PyResult<Vec<IndexColumnOrder>> {
    raw.iter()
        .map(|o| {
            o.parse::<IndexColumnOrder>()
                .map_err(|e| PyValueError::new_err(e.to_string()))
        })
        .collect()
}

pub(crate) fn parse_partition_spec(
    strategy: &str,
    columns: Vec<String>,
) -> PyResult<PartitionSpec> {
    let strategy: PartitionStrategy = strategy
        .parse()
        .map_err(|e: pgdorm_ir::IrError| PyValueError::new_err(e.to_string()))?;
    Ok(PartitionSpec { strategy, columns })
}

pub(crate) fn compile_create_index_sql(spec: PyCreateIndexSpec) -> PyResult<String> {
    validate_opclass(spec.opclass.as_deref())?;
    let orders = parse_index_orders(&spec.column_orders.unwrap_or_default())?;
    let method = spec
        .using
        .as_deref()
        .and_then(pgdorm_ir::IndexMethod::parse)
        .unwrap_or(pgdorm_ir::IndexMethod::Btree);
    Ok(format_create_index_sql(&CreateIndexSqlSpec {
        unique: spec.unique,
        nulls_not_distinct: spec.nulls_not_distinct,
        concurrently: spec.concurrently,
        name: &spec.name,
        schema: Some(&spec.schema),
        table: &spec.table,
        cols: &spec.columns,
        column_orders: &orders,
        where_sql: spec.where_sql.as_deref(),
        method,
        opclass: spec.opclass.as_deref(),
        exprs: &spec.exprs,
    }))
}

impl From<PyIdentitySeqOptions> for IdentitySeqOptions {
    fn from(o: PyIdentitySeqOptions) -> Self {
        Self {
            start_with: o.start_with,
            increment_by: o.increment_by,
            min_value: o.min_value,
            max_value: o.max_value,
            cache: o.cache,
            cycle: o.cycle,
        }
    }
}

#[derive(FromPyObject)]
pub(crate) struct PyCreatePolicySpec {
    pub(crate) schema: String,
    pub(crate) table: String,
    pub(crate) name: String,
    pub(crate) using_sql: Option<String>,
    pub(crate) with_check_sql: Option<String>,
    pub(crate) cmd: String,
    pub(crate) permissive: bool,
    pub(crate) roles: Vec<String>,
}

pub(crate) fn build_create_policy(spec: PyCreatePolicySpec) -> PyResult<DdlStmt> {
    let cmd = spec.cmd.trim().to_ascii_uppercase();
    if !matches!(
        cmd.as_str(),
        "ALL" | "SELECT" | "INSERT" | "UPDATE" | "DELETE"
    ) {
        return Err(PyValueError::new_err(format!(
            "invalid RLS policy command: {cmd:?} (expected ALL, SELECT, INSERT, UPDATE, or DELETE)"
        )));
    }
    if spec.using_sql.is_none() && spec.with_check_sql.is_none() {
        return Err(PyValueError::new_err(
            "create_policy requires at least one of `using_sql` or `with_check_sql`",
        ));
    }
    Ok(DdlStmt::CreatePolicy {
        spec: CreatePolicySpec {
            schema: spec.schema,
            table: spec.table,
            name: spec.name,
            using_sql: spec.using_sql,
            with_check_sql: spec.with_check_sql,
            cmd,
            permissive: spec.permissive,
            roles: spec.roles,
        },
    })
}

#[derive(FromPyObject)]
pub(crate) struct PyBackfillEnumFkSpec {
    pub(crate) schema: String,
    pub(crate) table: String,
    pub(crate) fk_col: String,
    pub(crate) old_col: String,
    pub(crate) type_schema: String,
    pub(crate) type_table: String,
    pub(crate) type_pk: String,
}

impl From<PyBackfillEnumFkSpec> for BackfillEnumFkSpec {
    fn from(s: PyBackfillEnumFkSpec) -> Self {
        Self {
            schema: s.schema,
            table: s.table,
            fk_col: s.fk_col,
            old_col: s.old_col,
            type_schema: s.type_schema,
            type_table: s.type_table,
            type_pk: s.type_pk,
        }
    }
}
