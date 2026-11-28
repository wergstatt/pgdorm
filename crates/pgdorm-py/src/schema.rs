//! Python `TableIrSpec` dataclass -> Rust `TableDef` parser and SVG ERD entrypoint.

use pgdorm_ir::{
    to_svg_erd, CheckConstraint, ColumnDef, ForeignKeyDef, GeneratedCol, IndexDef, PartitionSpec,
    PartitionStrategy, ReferentialAction, TableDef, TempMode, TemporalConstraint, UniqueConstraint,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::convert::parse_pg_type;

#[pyfunction]
pub fn render_svg_erd(table_specs: &Bound<'_, PyAny>) -> PyResult<String> {
    let mut defs = Vec::new();
    for item in table_specs.try_iter()? {
        defs.push(parse_table_def(&item?)?);
    }
    Ok(to_svg_erd(&defs))
}

pub fn parse_table_def(spec: &Bound<'_, PyAny>) -> PyResult<TableDef> {
    let schema: Option<String> = spec.getattr("schema")?.extract()?;
    let name: String = spec.getattr("name")?.extract()?;

    let mut columns = Vec::new();
    for item in spec.getattr("columns")?.try_iter()? {
        let c = item?;
        let pg_type_str: String = c.getattr("pg_type")?.extract()?;
        let gen_obj = c.getattr("generated")?;
        let generated = if gen_obj.is_none() {
            None
        } else {
            Some(GeneratedCol {
                expr_sql: gen_obj.getattr("expr_sql")?.extract()?,
                stored: gen_obj.getattr("stored")?.extract()?,
            })
        };
        columns.push(ColumnDef {
            name: c.getattr("name")?.extract()?,
            pg_type: parse_pg_type(&pg_type_str)?,
            nullable: c.getattr("nullable")?.extract()?,
            primary_key: c.getattr("primary_key")?.extract()?,
            unique: c.getattr("unique")?.extract()?,
            identity: c.getattr("identity")?.extract()?,
            is_discriminator: c.getattr("is_discriminator")?.extract()?,
            default_sql: c.getattr("default_sql")?.extract()?,
            generated,
        });
    }

    let mut foreign_keys = Vec::new();
    for item in spec.getattr("foreign_keys")?.try_iter()? {
        let fk = item?;
        let on_delete_str: Option<String> = fk.getattr("on_delete")?.extract()?;
        let on_delete_cols: Vec<String> = fk.getattr("on_delete_columns")?.extract()?;
        let on_delete = match on_delete_str.as_deref() {
            None => None,
            Some("no_action") => Some(ReferentialAction::NoAction),
            Some("restrict") => Some(ReferentialAction::Restrict),
            Some("cascade") => Some(ReferentialAction::Cascade),
            Some("set_default") => Some(ReferentialAction::SetDefault),
            Some("set_null") => Some(ReferentialAction::SetNull(on_delete_cols)),
            Some(other) => {
                return Err(PyValueError::new_err(format!("unknown on_delete: {other}")));
            }
        };
        foreign_keys.push(ForeignKeyDef {
            name: fk.getattr("name")?.extract()?,
            columns: fk.getattr("columns")?.extract()?,
            ref_schema: fk.getattr("ref_schema")?.extract()?,
            ref_table: fk.getattr("ref_table")?.extract()?,
            ref_columns: fk.getattr("ref_columns")?.extract()?,
            on_delete,
            auto_index: fk.getattr("auto_index")?.extract()?,
        });
    }

    let mut unique_constraints = Vec::new();
    for item in spec.getattr("unique_constraints")?.try_iter()? {
        let uq = item?;
        unique_constraints.push(UniqueConstraint {
            name: uq.getattr("name")?.extract()?,
            columns: uq.getattr("columns")?.extract()?,
        });
    }

    let mut indexes = Vec::new();
    for item in spec.getattr("indexes")?.try_iter()? {
        let idx = item?;
        indexes.push(IndexDef {
            name: idx.getattr("name")?.extract()?,
            columns: idx.getattr("columns")?.extract()?,
            unique: idx.getattr("unique")?.extract()?,
            where_sql: idx.getattr("where_sql")?.extract()?,
        });
    }

    let mut temporal_constraints = Vec::new();
    for item in spec.getattr("temporal_constraints")?.try_iter()? {
        let tc = item?;
        temporal_constraints.push(TemporalConstraint {
            name: tc.getattr("name")?.extract()?,
            columns: tc.getattr("columns")?.extract()?,
            range_column: tc.getattr("range_column")?.extract()?,
            is_primary_key: tc.getattr("is_primary_key")?.extract()?,
        });
    }

    let mut checks = Vec::new();
    for item in spec.getattr("checks")?.try_iter()? {
        let chk = item?;
        checks.push(CheckConstraint {
            name: chk.getattr("name")?.extract()?,
            expr_sql: chk.getattr("expr_sql")?.extract()?,
        });
    }

    let part_obj = spec.getattr("partition_by")?;
    let partition_by = if part_obj.is_none() {
        None
    } else {
        let strat_str: String = part_obj.getattr("strategy")?.extract()?;
        let strategy = match strat_str.as_str() {
            "range" => PartitionStrategy::Range,
            "list" => PartitionStrategy::List,
            "hash" => PartitionStrategy::Hash,
            other => {
                return Err(PyValueError::new_err(format!(
                    "unknown partition strategy: {other}"
                )));
            }
        };
        let columns: Vec<String> = part_obj.getattr("columns")?.extract()?;
        Some(PartitionSpec { strategy, columns })
    };

    let temp_mode_str: Option<String> = spec.getattr("temp_mode")?.extract()?;
    let temp_mode = match temp_mode_str.as_deref() {
        None => None,
        Some("delete_rows") => Some(TempMode::DeleteRows),
        Some("drop") => Some(TempMode::Drop),
        Some(other) => {
            return Err(PyValueError::new_err(format!("unknown temp_mode: {other}")));
        }
    };

    let pk_order: Vec<String> = match spec.getattr("pk_order") {
        Ok(attr) => attr.extract()?,
        Err(_) => Vec::new(),
    };

    Ok(TableDef {
        schema,
        name,
        columns,
        pk_order,
        foreign_keys,
        unique_constraints,
        indexes,
        temporal_constraints,
        checks,
        partition_by,
        temp_mode,
    })
}
