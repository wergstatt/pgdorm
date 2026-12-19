//! `#[derive(FromPyObject)]` DDL FFI specification structs for `PyCompiledDdl`.

use pgdorm_compiler::{
    ddl::{format_create_index_sql_checked, CreateIndexSqlSpec},
    CreatePolicySpec, DdlColumn, DdlFk, DdlStmt,
};
use pgdorm_ir::{IndexColumnOrder, PartitionSpec, PartitionStrategy, ReferentialAction};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::schema::{
    parse_exclude_constraint, parse_index_method, parse_storage_params, PyCheckIrSpec,
    PyExcludeIrSpec, PyForeignKeyIrSpec, PyPartitionSpec, PyTemporalIrSpec, PyUniqueIrSpec,
};

#[derive(FromPyObject)]
pub(crate) struct PyDdlColSpec {
    pub(crate) name: String,
    pub(crate) pg_type: String,
    pub(crate) nullable: bool,
    pub(crate) identity: bool,
    pub(crate) default_sql: Option<String>,
    pub(crate) generated_expr: Option<String>,
    pub(crate) generated_stored: bool,
    #[pyo3(default)]
    pub(crate) collation: Option<String>,
}

#[derive(FromPyObject)]
pub(crate) struct PyCreateTableSpec {
    pub(crate) schema: String,
    pub(crate) name: String,
    pub(crate) columns: Vec<PyDdlColSpec>,
    #[pyo3(default)]
    pub(crate) primary_key_name: Option<String>,
    pub(crate) pk_columns: Vec<String>,
    pub(crate) uniques: Vec<PyUniqueIrSpec>,
    pub(crate) temporals: Vec<PyTemporalIrSpec>,
    #[pyo3(default)]
    pub(crate) excludes: Vec<PyExcludeIrSpec>,
    pub(crate) fks: Vec<PyForeignKeyIrSpec>,
    pub(crate) checks: Vec<PyCheckIrSpec>,
    pub(crate) partition_by: Option<PyPartitionSpec>,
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
    pub(crate) opclasses: Vec<Option<String>>,
    #[pyo3(default)]
    pub(crate) include: Vec<String>,
    #[pyo3(default)]
    pub(crate) exprs: Vec<Option<String>>,
    #[pyo3(default)]
    pub(crate) storage_params: Vec<(String, String)>,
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
            collation: s.collation,
        }
    }
}

fn require_ddl_name(name: Option<String>, kind: &str) -> PyResult<String> {
    name.filter(|s| !s.is_empty())
        .ok_or_else(|| PyValueError::new_err(format!("DDL {kind} requires non-empty name")))
}

impl TryFrom<PyForeignKeyIrSpec> for DdlFk {
    type Error = PyErr;

    fn try_from(s: PyForeignKeyIrSpec) -> PyResult<Self> {
        let name = require_ddl_name(s.name, "foreign key")?;
        let on_delete = s
            .on_delete
            .as_deref()
            .map(|raw| ReferentialAction::parse(raw, s.on_delete_columns))
            .transpose()
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Self {
            name,
            columns: s.columns,
            ref_schema: s.ref_schema,
            ref_table: s.ref_table,
            ref_columns: s.ref_columns,
            on_delete,
            deferrable: s.deferrable,
            initially_deferred: s.initially_deferred,
            enforced: s.enforced,
            period: s.period,
        })
    }
}

pub(crate) fn build_create_table(spec: PyCreateTableSpec) -> PyResult<DdlStmt> {
    let excludes = spec
        .excludes
        .into_iter()
        .map(parse_exclude_constraint)
        .collect::<PyResult<Vec<_>>>()?;
    let fks = spec
        .fks
        .into_iter()
        .map(DdlFk::try_from)
        .collect::<PyResult<Vec<_>>>()?;
    let uniques = spec
        .uniques
        .into_iter()
        .map(|u| {
            Ok((
                require_ddl_name(u.name, "unique")?,
                u.columns,
                u.nulls_not_distinct,
            ))
        })
        .collect::<PyResult<Vec<_>>>()?;
    let temporals = spec
        .temporals
        .into_iter()
        .map(|t| {
            Ok((
                require_ddl_name(t.name, "temporal")?,
                t.columns,
                t.range_column,
                t.is_primary_key,
            ))
        })
        .collect::<PyResult<Vec<_>>>()?;
    let checks = spec
        .checks
        .into_iter()
        .map(|c| Ok((require_ddl_name(c.name, "check")?, c.expr_sql, c.enforced)))
        .collect::<PyResult<Vec<_>>>()?;
    let partition_by = spec
        .partition_by
        .map(|part| parse_partition_spec(&part.strategy, part.columns))
        .transpose()?;
    Ok(DdlStmt::CreateTable {
        schema: spec.schema,
        name: spec.name,
        columns: spec.columns.into_iter().map(Into::into).collect(),
        primary_key_name: spec.primary_key_name,
        pk_columns: spec.pk_columns,
        uniques,
        temporals,
        excludes,
        fks,
        checks,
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
    if_not_exists: bool,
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
        if_not_exists,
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

pub(crate) fn resolve_index_opclasses(
    opclasses: Vec<Option<String>>,
    opclass: Option<String>,
) -> PyResult<Vec<Option<String>>> {
    if !opclasses.is_empty() {
        pgdorm_ir::validate_opclasses(&opclasses)
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        return Ok(opclasses);
    }
    match opclass {
        Some(oc) => {
            pgdorm_ir::validate_opclass(&oc).map_err(|e| PyValueError::new_err(e.to_string()))?;
            if oc.trim().is_empty() {
                Ok(Vec::new())
            } else {
                Ok(vec![Some(oc)])
            }
        }
        None => Ok(Vec::new()),
    }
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
    let opclasses = resolve_index_opclasses(spec.opclasses, spec.opclass)?;
    let storage_params = parse_storage_params(&spec.storage_params)?;
    let orders = parse_index_orders(&spec.column_orders.unwrap_or_default())?;
    let method = parse_index_method(spec.using.as_deref())?;
    format_create_index_sql_checked(&CreateIndexSqlSpec {
        unique: spec.unique,
        nulls_not_distinct: spec.nulls_not_distinct,
        concurrently: spec.concurrently,
        name: &spec.name,
        schema: Some(&spec.schema),
        table: &spec.table,
        cols: &spec.columns,
        column_orders: &orders,
        where_sql: spec.where_sql.as_deref(),
        method: &method,
        opclasses: &opclasses,
        include: &spec.include,
        exprs: &spec.exprs,
        storage_params: &storage_params,
    })
    .map_err(|e| PyValueError::new_err(e.to_string()))
}

#[derive(FromPyObject)]
pub(crate) struct PyCreateCollationSpec {
    pub(crate) schema: String,
    pub(crate) name: String,
    pub(crate) provider: String,
    pub(crate) locale: String,
    #[pyo3(default = true)]
    pub(crate) deterministic: bool,
    #[pyo3(default = true)]
    pub(crate) if_not_exists: bool,
}

pub(crate) fn build_create_collation(spec: PyCreateCollationSpec) -> DdlStmt {
    DdlStmt::CreateCollation {
        schema: spec.schema,
        name: spec.name,
        provider: spec.provider,
        locale: spec.locale,
        deterministic: spec.deterministic,
        if_not_exists: spec.if_not_exists,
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
