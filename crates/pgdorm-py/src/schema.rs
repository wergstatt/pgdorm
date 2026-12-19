//! Python `TableIrSpec` dataclass -> Rust `TableDef` parser and SVG ERD entrypoint.

use pgdorm_erd::to_svg_erd_focus;
use pgdorm_ir::{
    CheckConstraint, ColumnDef, ExcludeConstraintDef, ForeignKeyDef, GeneratedCol, IndexDef,
    IndexMethod, ReferentialAction, StorageParam, TableDef, TempMode, TemporalConstraint,
    UniqueConstraint,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::convert::PyPgTypeArg;
use crate::ddl::specs::{parse_index_orders, parse_partition_spec, resolve_index_opclasses};

#[derive(FromPyObject)]
struct PyGeneratedSpec {
    expr_sql: String,
    stored: bool,
}

#[derive(FromPyObject)]
struct PyColumnIrSpec {
    name: String,
    pg_type: PyPgTypeArg,
    nullable: bool,
    primary_key: bool,
    unique: bool,
    #[pyo3(default)]
    nulls_not_distinct: bool,
    identity: bool,
    is_discriminator: bool,
    default_sql: Option<String>,
    generated: Option<PyGeneratedSpec>,
    #[pyo3(default)]
    collation: Option<String>,
    #[pyo3(default)]
    comment: Option<String>,
}

#[derive(FromPyObject)]
pub(crate) struct PyForeignKeyIrSpec {
    pub(crate) name: Option<String>,
    pub(crate) columns: Vec<String>,
    pub(crate) ref_schema: Option<String>,
    pub(crate) ref_table: String,
    pub(crate) ref_columns: Vec<String>,
    pub(crate) on_delete: Option<String>,
    #[pyo3(default)]
    pub(crate) on_delete_columns: Vec<String>,
    #[pyo3(default = true)]
    pub(crate) auto_index: bool,
    pub(crate) deferrable: bool,
    pub(crate) initially_deferred: bool,
    #[pyo3(default = true)]
    pub(crate) enforced: bool,
    #[pyo3(default)]
    pub(crate) period: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyUniqueIrSpec {
    pub(crate) name: Option<String>,
    pub(crate) columns: Vec<String>,
    #[pyo3(default)]
    pub(crate) nulls_not_distinct: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyIndexIrSpec {
    name: String,
    columns: Vec<String>,
    #[pyo3(default)]
    column_orders: Vec<String>,
    unique: bool,
    #[pyo3(default)]
    nulls_not_distinct: bool,
    where_sql: Option<String>,
    #[pyo3(default)]
    using: Option<String>,
    #[pyo3(default)]
    opclass: Option<String>,
    #[pyo3(default)]
    opclasses: Vec<Option<String>>,
    #[pyo3(default)]
    include: Vec<String>,
    #[pyo3(default)]
    exprs: Vec<Option<String>>,
    #[pyo3(default)]
    storage_params: Vec<(String, String)>,
}

#[derive(FromPyObject)]
pub(crate) struct PyExcludeIrSpec {
    pub(crate) name: String,
    pub(crate) using: String,
    pub(crate) elements: Vec<(String, String)>,
    #[pyo3(default)]
    pub(crate) where_sql: Option<String>,
}

#[derive(FromPyObject)]
pub(crate) struct PyTemporalIrSpec {
    pub(crate) name: Option<String>,
    pub(crate) columns: Vec<String>,
    pub(crate) range_column: String,
    pub(crate) is_primary_key: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyCheckIrSpec {
    pub(crate) name: Option<String>,
    pub(crate) expr_sql: String,
    #[pyo3(default = true)]
    pub(crate) enforced: bool,
}

#[derive(FromPyObject)]
pub(crate) struct PyPartitionSpec {
    pub(crate) strategy: String,
    pub(crate) columns: Vec<String>,
}

#[derive(FromPyObject)]
pub struct PyTableIrSpec {
    schema: Option<String>,
    name: String,
    columns: Vec<PyColumnIrSpec>,
    #[pyo3(default)]
    pk_order: Vec<String>,
    foreign_keys: Vec<PyForeignKeyIrSpec>,
    unique_constraints: Vec<PyUniqueIrSpec>,
    indexes: Vec<PyIndexIrSpec>,
    temporal_constraints: Vec<PyTemporalIrSpec>,
    #[pyo3(default)]
    excludes: Vec<PyExcludeIrSpec>,
    checks: Vec<PyCheckIrSpec>,
    partition_by: Option<PyPartitionSpec>,
    #[pyo3(default)]
    external_partition: bool,
    temp_mode: Option<String>,
    #[pyo3(default)]
    unlogged: bool,
    #[pyo3(default)]
    comment: Option<String>,
}

#[pyfunction]
#[pyo3(signature = (table_specs, focus = Vec::new()))]
pub fn render_svg_erd(table_specs: Vec<PyTableIrSpec>, focus: Vec<String>) -> PyResult<String> {
    let defs: Vec<TableDef> = table_specs
        .into_iter()
        .map(parse_table_def)
        .collect::<PyResult<_>>()?;
    Ok(to_svg_erd_focus(&defs, &focus))
}

/// `(name, columns, where_sql)` of one auto-generated FK index.
type AutoFkIndex = (String, Vec<String>, Option<String>);

/// `(name, columns, where_sql)` of every auto-FK index `create_table` emits, in DDL order.
///
/// The single source of auto-FK index naming for Python's schema-set and migrate snapshots.
#[pyfunction]
pub fn auto_fk_indexes(table_spec: PyTableIrSpec) -> PyResult<Vec<AutoFkIndex>> {
    let def = parse_table_def(table_spec)?;
    let explicit = def.indexes.len();
    Ok(def
        .resolved_indexes()
        .split_off(explicit)
        .into_iter()
        .map(|idx| (idx.name, idx.columns, idx.where_sql))
        .collect())
}

fn parse_foreign_key(fk: PyForeignKeyIrSpec) -> PyResult<ForeignKeyDef> {
    let on_delete = fk
        .on_delete
        .as_deref()
        .map(|raw| ReferentialAction::parse(raw, fk.on_delete_columns))
        .transpose()
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(ForeignKeyDef {
        name: fk.name,
        columns: fk.columns,
        ref_schema: fk.ref_schema,
        ref_table: fk.ref_table,
        ref_columns: fk.ref_columns,
        on_delete,
        auto_index: fk.auto_index,
        deferrable: fk.deferrable,
        initially_deferred: fk.initially_deferred,
        enforced: fk.enforced,
        period: fk.period,
    })
}

pub(crate) fn parse_index_method(using: Option<&str>) -> PyResult<IndexMethod> {
    match using {
        None => Ok(IndexMethod::Btree),
        Some(raw) => IndexMethod::parse(raw).map_err(|e| PyValueError::new_err(e.to_string())),
    }
}

pub(crate) fn parse_storage_params(params: &[(String, String)]) -> PyResult<Vec<StorageParam>> {
    params
        .iter()
        .map(|(k, v)| StorageParam::new(k, v).map_err(|e| PyValueError::new_err(e.to_string())))
        .collect()
}

pub(crate) fn parse_exclude_constraint(spec: PyExcludeIrSpec) -> PyResult<ExcludeConstraintDef> {
    let using =
        IndexMethod::parse(&spec.using).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let def = ExcludeConstraintDef {
        name: spec.name,
        using,
        elements: spec.elements,
        where_sql: spec.where_sql,
    };
    def.validate()
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(def)
}

fn parse_temp_mode(temp_mode: Option<&str>) -> PyResult<Option<TempMode>> {
    match temp_mode {
        None => Ok(None),
        Some("delete_rows") => Ok(Some(TempMode::DeleteRows)),
        Some("drop") => Ok(Some(TempMode::Drop)),
        Some(other) => Err(PyValueError::new_err(format!("unknown temp_mode: {other}"))),
    }
}

fn validate_opt_comment(comment: Option<String>) -> PyResult<Option<String>> {
    pgdorm_ir::validate_opt_comment(comment.as_deref())
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(comment)
}

fn parse_column_def(c: PyColumnIrSpec) -> PyResult<ColumnDef> {
    if let Some(coll) = c.collation.as_deref() {
        pgdorm_ir::parse_collation_name(coll).map_err(|e| PyValueError::new_err(e.to_string()))?;
    }
    Ok(ColumnDef {
        name: c.name,
        pg_type: c.pg_type.0,
        nullable: c.nullable,
        primary_key: c.primary_key,
        unique: c.unique,
        nulls_not_distinct: c.nulls_not_distinct,
        identity: c.identity,
        is_discriminator: c.is_discriminator,
        default_sql: c.default_sql,
        generated: c.generated.map(|g| GeneratedCol {
            expr_sql: g.expr_sql,
            stored: g.stored,
        }),
        collation: c.collation,
        comment: validate_opt_comment(c.comment)?,
    })
}

pub fn parse_table_def(spec: PyTableIrSpec) -> PyResult<TableDef> {
    let table_comment = validate_opt_comment(spec.comment)?;
    let columns = spec
        .columns
        .into_iter()
        .map(parse_column_def)
        .collect::<PyResult<Vec<_>>>()?;
    let foreign_keys = spec
        .foreign_keys
        .into_iter()
        .map(parse_foreign_key)
        .collect::<PyResult<_>>()?;
    let unique_constraints = spec
        .unique_constraints
        .into_iter()
        .map(|uq| UniqueConstraint {
            name: uq.name,
            columns: uq.columns,
            nulls_not_distinct: uq.nulls_not_distinct,
        })
        .collect();
    let indexes = spec
        .indexes
        .into_iter()
        .map(|idx| -> PyResult<IndexDef> {
            let opclasses = resolve_index_opclasses(idx.opclasses, idx.opclass)?;
            let storage_params = parse_storage_params(&idx.storage_params)?;
            let column_orders = parse_index_orders(&idx.column_orders)?;
            let method = parse_index_method(idx.using.as_deref())?;
            Ok(IndexDef {
                name: idx.name,
                columns: idx.columns,
                column_orders,
                unique: idx.unique,
                nulls_not_distinct: idx.nulls_not_distinct,
                where_sql: idx.where_sql,
                method,
                opclasses,
                include: idx.include,
                exprs: idx.exprs,
                storage_params,
            })
        })
        .collect::<PyResult<Vec<_>>>()?;
    let temporal_constraints = spec
        .temporal_constraints
        .into_iter()
        .map(|tc| TemporalConstraint {
            name: tc.name,
            columns: tc.columns,
            range_column: tc.range_column,
            is_primary_key: tc.is_primary_key,
        })
        .collect();
    let excludes = spec
        .excludes
        .into_iter()
        .map(parse_exclude_constraint)
        .collect::<PyResult<Vec<_>>>()?;
    let checks = spec
        .checks
        .into_iter()
        .map(|chk| CheckConstraint {
            name: chk.name,
            expr_sql: chk.expr_sql,
            enforced: chk.enforced,
        })
        .collect();

    Ok(TableDef {
        schema: spec.schema,
        name: spec.name,
        columns,
        pk_order: spec.pk_order,
        foreign_keys,
        unique_constraints,
        indexes,
        temporal_constraints,
        excludes,
        checks,
        partition_by: spec
            .partition_by
            .map(|p| parse_partition_spec(&p.strategy, p.columns))
            .transpose()?,
        external_partition: spec.external_partition,
        temp_mode: parse_temp_mode(spec.temp_mode.as_deref())?,
        unlogged: spec.unlogged,
        comment: table_comment,
    })
}
