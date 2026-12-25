//! Zero-hydration Rust JSON encoder for nested `.into(Dto)` and `Select.include(...)` queries.

use pgdorm_wire::{write_raw_pg_value, PgRow, QueryResult, RawCol};
use pyo3::exceptions::{PyLookupError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;

use crate::convert::{py_types, PyTypeCache};
use crate::decode_py::decode_row_col_to_py;
use crate::errors::wire_err_to_py;
use crate::hydrate::json_nested_collect::{
    write_dto_columnar_json, write_jsonb_dto_collection, write_jsonb_table_collection,
    write_jsonb_type_table_collection, write_table_columnar_json, write_type_table_columnar_json,
};
use crate::hydrate::nested::get_or_build_nested_plan;
use crate::hydrate::nested_slots::{
    all_cells_null, check_non_null_field, NestedField, NestedFieldKind, NestedNode,
};
use crate::hydrate::table::TableHydrationPlan;
use crate::hydrate::ColPostProcess;

pub(super) const REDACTED_JSON: &[u8] = b"\"<redacted>\"";

#[cold]
pub(super) fn write_decorated_json(
    py: Python<'_>,
    raw: Py<PyAny>,
    post: &ColPostProcess,
    is_secret: bool,
    cache: &PyTypeCache,
    out: &mut Vec<u8>,
) -> PyResult<()> {
    let val = post.apply(py, raw)?;
    if val.is_none(py) {
        out.extend_from_slice(b"null");
    } else if is_secret {
        out.extend_from_slice(REDACTED_JSON);
    } else {
        let dumped = cache.dump_json(py)?.bind(py).call1((val.bind(py),))?;
        let s: &str = dumped.extract()?;
        out.extend_from_slice(s.as_bytes());
    }
    Ok(())
}

#[cold]
pub(super) fn variant_null_err(label: Option<&str>) -> PyErr {
    PyValueError::new_err(format!(
        "{}: received SQL NULL for non-nullable column",
        label.unwrap_or("column")
    ))
}

#[inline]
fn write_raw_col_json(col: RawCol<'_>, out: &mut Vec<u8>) -> PyResult<()> {
    if col.format == 0 {
        let s = std::str::from_utf8(col.bytes)
            .map_err(|e| PyValueError::new_err(format!("invalid UTF-8 text: {e}")))?;
        pgdorm_wire::write_json_str(s, out);
        return Ok(());
    }
    write_raw_pg_value(col.bytes, col.pg_oid, out).map_err(wire_err_to_py)
}

fn write_row_leaf_json(
    py: Python<'_>,
    row: &PgRow,
    col_idx: usize,
    post: Option<&ColPostProcess>,
    is_secret: bool,
    cache: &PyTypeCache,
    out: &mut Vec<u8>,
) -> PyResult<()> {
    if let Some(p) = post.filter(|p| p.has_type_decorator()) {
        let raw = decode_row_col_to_py(py, row, col_idx, cache)?;
        return write_decorated_json(py, raw, p, is_secret, cache, out);
    }
    match row.raw_col_with_format(col_idx).map_err(wire_err_to_py)? {
        None => {
            if let Some(p) = post.filter(|p| p.is_non_null()) {
                return Err(p.non_null_err());
            }
            out.extend_from_slice(b"null");
            Ok(())
        }
        Some(_) if is_secret => {
            out.extend_from_slice(REDACTED_JSON);
            Ok(())
        }
        Some(col) => write_raw_col_json(col, out),
    }
}

pub(super) fn write_table_obj_with(
    py: Python<'_>,
    plan: &TableHydrationPlan,
    disc_val: Option<Py<PyAny>>,
    out: &mut Vec<u8>,
    mut write_col: impl FnMut(usize, bool, bool, Option<&str>, &mut Vec<u8>) -> PyResult<()>,
) -> PyResult<()> {
    let cols = plan.json_cols();
    out.push(b'{');
    if let Some(dv) = disc_val {
        if let Some(vcols) = plan.sti_variant_cols(py, dv.bind(py))? {
            for (pos, (root_idx, non_null, label)) in vcols.into_iter().enumerate() {
                if pos > 0 {
                    out.push(b',');
                }
                let (key, is_secret) = &cols[root_idx];
                out.extend_from_slice(key);
                write_col(root_idx, *is_secret, non_null, Some(label), out)?;
            }
            out.push(b'}');
            return Ok(());
        }
    }
    for (idx, (key, is_secret)) in cols.iter().enumerate() {
        if idx > 0 {
            out.push(b',');
        }
        out.extend_from_slice(key);
        write_col(idx, *is_secret, false, None, out)?;
    }
    out.push(b'}');
    Ok(())
}

fn write_table_from_row(
    py: Python<'_>,
    plan: &TableHydrationPlan,
    row: &PgRow,
    col_offset: usize,
    cache: &PyTypeCache,
    out: &mut Vec<u8>,
) -> PyResult<()> {
    let disc_val = match plan.sti_disc_idx() {
        Some(di) => {
            let raw = decode_row_col_to_py(py, row, col_offset + di, cache)?;
            Some(plan.col_post_at(di).apply(py, raw)?)
        }
        None => None,
    };
    write_table_obj_with(
        py,
        plan,
        disc_val,
        out,
        |idx, is_sec, non_null, label, buf| {
            if non_null
                && row
                    .raw_col_with_format(col_offset + idx)
                    .map_err(wire_err_to_py)?
                    .is_none()
            {
                return Err(variant_null_err(label));
            }
            write_row_leaf_json(
                py,
                row,
                col_offset + idx,
                Some(plan.col_post_at(idx)),
                is_sec,
                cache,
                buf,
            )
        },
    )
}

fn write_field_json(
    py: Python<'_>,
    field: &NestedField,
    row: &PgRow,
    cache: &PyTypeCache,
    out: &mut Vec<u8>,
) -> PyResult<()> {
    match &field.kind {
        NestedFieldKind::Leaf { idx, post } => {
            write_row_leaf_json(py, row, *idx, post.as_ref(), false, cache, out)
        }
        NestedFieldKind::Table {
            plan,
            cls_name,
            nullable,
            col_offset,
            col_end,
        } => {
            if check_non_null_field(row, *col_offset, *col_end, *nullable, cls_name, "table")? {
                out.extend_from_slice(b"null");
                return Ok(());
            }
            let plan_ref = plan.bind(py).borrow();
            write_table_from_row(py, &plan_ref, row, *col_offset, cache, out)
        }
        NestedFieldKind::TypeTable {
            cls_name,
            nullable,
            col_offset,
            col_end,
            ..
        } => {
            if check_non_null_field(row, *col_offset, *col_end, *nullable, cls_name, "TypeTable")? {
                out.extend_from_slice(b"null");
                return Ok(());
            }
            write_row_leaf_json(py, row, *col_offset, None, false, cache, out)
        }
        NestedFieldKind::TableCollectionColumnar {
            plan,
            col_offset,
            col_count,
            ..
        } => {
            let plan_ref = plan.bind(py).borrow();
            write_table_columnar_json(py, &plan_ref, *col_offset, *col_count, row, cache, out)
        }
        NestedFieldKind::DtoCollectionColumnar(spec) => {
            write_dto_columnar_json(py, spec, row, cache, out)
        }
        NestedFieldKind::TypeTableCollectionColumnar { col_offset, .. } => {
            write_type_table_columnar_json(*col_offset, row, out)
        }
        NestedFieldKind::TableCollection {
            plan,
            kinds,
            col_idx,
            ..
        } => {
            let plan_ref = plan.bind(py).borrow();
            write_jsonb_table_collection(py, &plan_ref, kinds, *col_idx, row, cache, out)
        }
        NestedFieldKind::DtoCollection(spec) => {
            write_jsonb_dto_collection(py, spec, row, cache, out)
        }
        NestedFieldKind::TypeTableCollection { col_idx, .. } => {
            write_jsonb_type_table_collection(*col_idx, row, out)
        }
        NestedFieldKind::Child(child) => write_node_json(py, child, row, cache, out),
    }
}

fn write_node_json(
    py: Python<'_>,
    node: &NestedNode,
    row: &PgRow,
    cache: &PyTypeCache,
    out: &mut Vec<u8>,
) -> PyResult<()> {
    if node.nullable
        && node.leaf_start < node.leaf_end
        && all_cells_null(row, node.leaf_start, node.leaf_end)?
    {
        out.extend_from_slice(b"null");
        return Ok(());
    }
    out.push(b'{');
    for (idx, field) in node.fields.iter().enumerate() {
        if idx > 0 {
            out.push(b',');
        }
        out.extend_from_slice(&field.json_key);
        write_field_json(py, field, row, cache, out)?;
    }
    out.push(b'}');
    Ok(())
}

/// Serialize a nested `.into(Dto)` / `Select.include(...)` `QueryResult` directly to UTF-8 JSON bytes.
pub(crate) fn encode_nested_json_bytes(
    py: Python<'_>,
    carrier: &Bound<'_, PyAny>,
    res: &QueryResult,
    single_object: bool,
) -> PyResult<Py<PyAny>> {
    if single_object && res.rows.len() != 1 {
        return Err(PyLookupError::new_err(format!(
            "Expected exactly 1 row, got {}",
            res.rows.len()
        )));
    }
    let plan = get_or_build_nested_plan(py, carrier)?;
    let root = &plan.borrow().root;
    root.validate_columns(py, res)?;
    let cache = py_types(py)?;
    let est = res
        .rows
        .len()
        .saturating_mul((res.columns.len() * 32).max(64))
        + 2;
    let mut out = Vec::with_capacity(est);
    if single_object {
        write_node_json(py, root, &res.rows[0], cache, &mut out)?;
    } else {
        out.push(b'[');
        for (idx, row) in res.rows.iter().enumerate() {
            if idx > 0 {
                out.push(b',');
            }
            write_node_json(py, root, row, cache, &mut out)?;
        }
        out.push(b']');
    }
    Ok(PyBytes::new(py, &out).into_any().unbind())
}
