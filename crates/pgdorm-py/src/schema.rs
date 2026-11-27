//! Python table-spec dict -> Rust `TableDef` parser and SVG ERD entrypoint.

use pgdorm_ir::{
    to_svg_erd, CheckConstraint, ColumnDef, ForeignKeyDef, GeneratedCol, IndexDef, PartitionSpec,
    PartitionStrategy, ReferentialAction, TableDef, TempMode, TemporalConstraint, UniqueConstraint,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::convert::parse_pg_type;

#[pyfunction]
pub fn render_svg_erd(table_specs: &Bound<'_, PyList>) -> PyResult<String> {
    let mut defs = Vec::with_capacity(table_specs.len());
    for item in table_specs.iter() {
        let d = item.cast::<PyDict>()?;
        defs.push(parse_table_def(d)?);
    }
    Ok(to_svg_erd(&defs))
}

pub fn parse_table_def(spec: &Bound<'_, PyDict>) -> PyResult<TableDef> {
    let schema: Option<String> = spec.get_item("schema")?.and_then(|v| v.extract().ok());
    let name: String = spec
        .get_item("name")?
        .ok_or_else(|| PyValueError::new_err("table spec missing 'name'"))?
        .extract()?;

    let mut columns = Vec::new();
    let py_cols = spec
        .get_item("columns")?
        .ok_or_else(|| PyValueError::new_err("table spec missing 'columns'"))?;
    for item in py_cols.cast::<PyList>()?.iter() {
        let d = item.cast::<PyDict>()?;
        let pg_type_str: String = d.get_item("pg_type")?.unwrap().extract()?;
        let generated = match d.get_item("generated")? {
            Some(g) if !g.is_none() => {
                let gd = g.cast::<PyDict>()?;
                Some(GeneratedCol {
                    expr_sql: gd.get_item("expr_sql")?.unwrap().extract()?,
                    stored: gd.get_item("stored")?.unwrap().extract()?,
                })
            }
            _ => None,
        };
        columns.push(ColumnDef {
            name: d.get_item("name")?.unwrap().extract()?,
            pg_type: parse_pg_type(&pg_type_str)?,
            nullable: d.get_item("nullable")?.unwrap().extract()?,
            primary_key: d.get_item("primary_key")?.unwrap().extract()?,
            unique: d.get_item("unique")?.unwrap().extract()?,
            identity: d.get_item("identity")?.unwrap().extract()?,
            is_discriminator: d
                .get_item("is_discriminator")?
                .map(|v| v.extract())
                .transpose()?
                .unwrap_or(false),
            default_sql: d.get_item("default_sql")?.and_then(|v| v.extract().ok()),
            generated,
        });
    }

    let mut foreign_keys = Vec::new();
    if let Some(py_fks) = spec.get_item("foreign_keys")? {
        for item in py_fks.cast::<PyList>()?.iter() {
            let d = item.cast::<PyDict>()?;
            let on_delete_str: Option<String> =
                d.get_item("on_delete")?.and_then(|v| v.extract().ok());
            let on_delete_cols: Vec<String> = d
                .get_item("on_delete_columns")?
                .and_then(|v| v.extract().ok())
                .unwrap_or_default();
            let on_delete = match on_delete_str.as_deref() {
                None => None,
                Some("no_action") => Some(ReferentialAction::NoAction),
                Some("restrict") => Some(ReferentialAction::Restrict),
                Some("cascade") => Some(ReferentialAction::Cascade),
                Some("set_null") => Some(ReferentialAction::SetNull(on_delete_cols)),
                Some(other) => {
                    return Err(PyValueError::new_err(format!("unknown on_delete: {other}")))
                }
            };
            foreign_keys.push(ForeignKeyDef {
                name: d.get_item("name")?.and_then(|v| v.extract().ok()),
                columns: d.get_item("columns")?.unwrap().extract()?,
                ref_schema: d.get_item("ref_schema")?.and_then(|v| v.extract().ok()),
                ref_table: d.get_item("ref_table")?.unwrap().extract()?,
                ref_columns: d.get_item("ref_columns")?.unwrap().extract()?,
                on_delete,
                auto_index: d
                    .get_item("auto_index")?
                    .map(|v| v.extract())
                    .transpose()?
                    .unwrap_or(true),
            });
        }
    }

    let mut unique_constraints = Vec::new();
    if let Some(py_uqs) = spec.get_item("unique_constraints")? {
        for item in py_uqs.cast::<PyList>()?.iter() {
            let d = item.cast::<PyDict>()?;
            unique_constraints.push(UniqueConstraint {
                name: d.get_item("name")?.and_then(|v| v.extract().ok()),
                columns: d.get_item("columns")?.unwrap().extract()?,
            });
        }
    }

    let mut indexes = Vec::new();
    if let Some(py_idxs) = spec.get_item("indexes")? {
        for item in py_idxs.cast::<PyList>()?.iter() {
            let d = item.cast::<PyDict>()?;
            indexes.push(IndexDef {
                name: d.get_item("name")?.unwrap().extract()?,
                columns: d.get_item("columns")?.unwrap().extract()?,
                unique: d
                    .get_item("unique")?
                    .map(|v| v.extract())
                    .transpose()?
                    .unwrap_or(false),
                where_sql: d.get_item("where_sql")?.and_then(|v| v.extract().ok()),
            });
        }
    }

    let mut temporal_constraints = Vec::new();
    if let Some(py_tcs) = spec.get_item("temporal_constraints")? {
        for item in py_tcs.cast::<PyList>()?.iter() {
            let d = item.cast::<PyDict>()?;
            temporal_constraints.push(TemporalConstraint {
                name: d.get_item("name")?.and_then(|v| v.extract().ok()),
                columns: d.get_item("columns")?.unwrap().extract()?,
                range_column: d.get_item("range_column")?.unwrap().extract()?,
                is_primary_key: d.get_item("is_primary_key")?.unwrap().extract()?,
            });
        }
    }

    let mut checks = Vec::new();
    if let Some(py_chks) = spec.get_item("checks")? {
        for item in py_chks.cast::<PyList>()?.iter() {
            let d = item.cast::<PyDict>()?;
            checks.push(CheckConstraint {
                name: d.get_item("name")?.and_then(|v| v.extract().ok()),
                expr_sql: d.get_item("expr_sql")?.unwrap().extract()?,
            });
        }
    }

    let partition_by = match spec.get_item("partition_by")? {
        Some(p) if !p.is_none() => {
            let pd = p.cast::<PyDict>()?;
            let strat_str: String = pd.get_item("strategy")?.unwrap().extract()?;
            let strategy = match strat_str.as_str() {
                "range" => PartitionStrategy::Range,
                "list" => PartitionStrategy::List,
                "hash" => PartitionStrategy::Hash,
                other => {
                    return Err(PyValueError::new_err(format!(
                        "unknown partition strategy: {other}"
                    )))
                }
            };
            let columns: Vec<String> = pd.get_item("columns")?.unwrap().extract()?;
            Some(PartitionSpec { strategy, columns })
        }
        _ => None,
    };

    let temp_mode_str: Option<String> = spec.get_item("temp_mode")?.and_then(|v| v.extract().ok());
    let temp_mode = match temp_mode_str.as_deref() {
        None => None,
        Some("delete_rows") => Some(TempMode::DeleteRows),
        Some("drop") => Some(TempMode::Drop),
        Some(other) => return Err(PyValueError::new_err(format!("unknown temp_mode: {other}"))),
    };

    Ok(TableDef {
        schema,
        name,
        columns,
        foreign_keys,
        unique_constraints,
        indexes,
        temporal_constraints,
        checks,
        partition_by,
        temp_mode,
    })
}
