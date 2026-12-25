//! Zero-hydration Rust JSON collection encoders (binary columnar `array_agg` and JSONB fallback).

use pgdorm_wire::{parse_json_array_elements, write_raw_pg_value, BinaryArray1d, PgRow};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::convert::PyTypeCache;
use crate::decode_py::decode_binary_slice_to_py;
use crate::errors::wire_err_to_py;
use crate::hydrate::columnar::parse_columnar_arrays;
use crate::hydrate::json_coerce::{coerce_json_cell, JsonColKind};
use crate::hydrate::json_nested::{
    variant_null_err, write_decorated_json, write_table_obj_with, REDACTED_JSON,
};
use crate::hydrate::nested_slots::DtoCollectionSpec;
use crate::hydrate::table::TableHydrationPlan;
use crate::hydrate::ColPostProcess;

fn write_columnar_cell_json(
    py: Python<'_>,
    arr: &BinaryArray1d<'_>,
    row_idx: usize,
    post: &ColPostProcess,
    is_secret: bool,
    cache: &PyTypeCache,
    out: &mut Vec<u8>,
) -> PyResult<()> {
    if post.has_type_decorator() {
        let raw = match arr.cells[row_idx] {
            None => py.None(),
            Some(slice) => decode_binary_slice_to_py(py, slice, arr.elem_oid, cache)?,
        };
        return write_decorated_json(py, raw, post, is_secret, cache, out);
    }
    match arr.cells[row_idx] {
        None => {
            if post.is_non_null() {
                return Err(post.non_null_err());
            }
            out.extend_from_slice(b"null");
            Ok(())
        }
        Some(_) if is_secret => {
            out.extend_from_slice(REDACTED_JSON);
            Ok(())
        }
        Some(slice) => write_raw_pg_value(slice, arr.elem_oid, out).map_err(wire_err_to_py),
    }
}

fn write_jsonb_cell(
    py: Python<'_>,
    cell: &[u8],
    kind: &JsonColKind,
    post: &ColPostProcess,
    is_secret: bool,
    cache: &PyTypeCache,
    out: &mut Vec<u8>,
) -> PyResult<()> {
    if post.has_type_decorator() {
        let s = std::str::from_utf8(cell)
            .map_err(|e| PyValueError::new_err(format!("invalid UTF-8 JSONB cell: {e}")))?;
        let parsed = cache.json_loads.bind(py).call1((s,))?;
        let coerced = coerce_json_cell(py, &parsed, kind, cache)?;
        return write_decorated_json(py, coerced, post, is_secret, cache, out);
    }
    if cell == b"null" {
        if post.is_non_null() {
            return Err(post.non_null_err());
        }
        out.extend_from_slice(b"null");
    } else if is_secret {
        out.extend_from_slice(REDACTED_JSON);
    } else {
        out.extend_from_slice(cell);
    }
    Ok(())
}

pub(super) fn write_table_columnar_json(
    py: Python<'_>,
    plan: &TableHydrationPlan,
    col_offset: usize,
    col_count: usize,
    row: &PgRow,
    cache: &PyTypeCache,
    out: &mut Vec<u8>,
) -> PyResult<()> {
    let Some((n, cols)) = parse_columnar_arrays(row, col_offset, col_count)? else {
        out.extend_from_slice(b"[]");
        return Ok(());
    };
    let expected = plan.col_order_len();
    if col_count != expected && col_count != expected + 1 {
        return Err(PyValueError::new_err(format!(
            "Columnar include column count mismatch: got {col_count}, expected {expected}"
        )));
    }
    out.push(b'[');
    for r in 0..n {
        if r > 0 {
            out.push(b',');
        }
        let disc_val = match plan.sti_disc_idx() {
            Some(di) => {
                let raw = match cols[di].cells[r] {
                    None => py.None(),
                    Some(s) => decode_binary_slice_to_py(py, s, cols[di].elem_oid, cache)?,
                };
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
                if non_null && cols[idx].cells[r].is_none() {
                    return Err(variant_null_err(label));
                }
                write_columnar_cell_json(
                    py,
                    &cols[idx],
                    r,
                    plan.col_post_at(idx),
                    is_sec,
                    cache,
                    buf,
                )
            },
        )?;
    }
    out.push(b']');
    Ok(())
}

pub(super) fn write_dto_columnar_json(
    py: Python<'_>,
    spec: &DtoCollectionSpec,
    row: &PgRow,
    cache: &PyTypeCache,
    out: &mut Vec<u8>,
) -> PyResult<()> {
    let Some((n, cols)) = parse_columnar_arrays(row, spec.col_idx, spec.fields.len())? else {
        out.extend_from_slice(b"[]");
        return Ok(());
    };
    out.push(b'[');
    for r in 0..n {
        if r > 0 {
            out.push(b',');
        }
        out.push(b'{');
        for (c, f) in spec.fields.iter().enumerate() {
            if c > 0 {
                out.push(b',');
            }
            out.extend_from_slice(&f.json_key);
            write_columnar_cell_json(py, &cols[c], r, &f.post, false, cache, out)?;
        }
        out.push(b'}');
    }
    out.push(b']');
    Ok(())
}

pub(super) fn write_type_table_columnar_json(
    col_offset: usize,
    row: &PgRow,
    out: &mut Vec<u8>,
) -> PyResult<()> {
    let Some((n, cols)) = parse_columnar_arrays(row, col_offset, 1)? else {
        out.extend_from_slice(b"[]");
        return Ok(());
    };
    let arr = &cols[0];
    out.push(b'[');
    for r in 0..n {
        if r > 0 {
            out.push(b',');
        }
        match arr.cells[r] {
            None => out.extend_from_slice(b"null"),
            Some(slice) => write_raw_pg_value(slice, arr.elem_oid, out).map_err(wire_err_to_py)?,
        }
    }
    out.push(b']');
    Ok(())
}

fn raw_jsonb_slice(row: &PgRow, col_idx: usize) -> PyResult<Option<&[u8]>> {
    match row.raw_col_with_format(col_idx).map_err(wire_err_to_py)? {
        None => Ok(None),
        Some(col) if col.format == 0 => Ok(Some(col.bytes)),
        Some(col) => {
            if col.bytes.is_empty() || col.bytes[0] != 1 {
                return Err(PyValueError::new_err("unsupported JSONB binary version"));
            }
            Ok(Some(&col.bytes[1..]))
        }
    }
}

pub(super) fn write_jsonb_table_collection(
    py: Python<'_>,
    plan: &TableHydrationPlan,
    kinds: &[JsonColKind],
    col_idx: usize,
    row: &PgRow,
    cache: &PyTypeCache,
    out: &mut Vec<u8>,
) -> PyResult<()> {
    let Some(raw) = raw_jsonb_slice(row, col_idx)? else {
        out.extend_from_slice(b"[]");
        return Ok(());
    };
    let rows = parse_json_array_elements(raw).map_err(wire_err_to_py)?;
    let expected = plan.col_order_len();
    out.push(b'[');
    for (r_idx, row_slice) in rows.iter().enumerate() {
        if r_idx > 0 {
            out.push(b',');
        }
        let cells = parse_json_array_elements(row_slice).map_err(wire_err_to_py)?;
        if cells.len() != expected && cells.len() != expected + 1 {
            return Err(PyValueError::new_err(format!(
                "JSONB column count mismatch hydrating table: got {}, expected {expected}",
                cells.len()
            )));
        }
        let disc_val = match plan.sti_disc_idx() {
            Some(di) => {
                let s = std::str::from_utf8(cells[di])
                    .map_err(|e| PyValueError::new_err(format!("invalid UTF-8 JSONB cell: {e}")))?;
                let parsed = cache.json_loads.bind(py).call1((s,))?;
                let coerced = coerce_json_cell(py, &parsed, &kinds[di], cache)?;
                Some(plan.col_post_at(di).apply(py, coerced)?)
            }
            None => None,
        };
        write_table_obj_with(
            py,
            plan,
            disc_val,
            out,
            |idx, is_sec, non_null, label, buf| {
                if non_null && cells[idx] == b"null" {
                    return Err(variant_null_err(label));
                }
                write_jsonb_cell(
                    py,
                    cells[idx],
                    &kinds[idx],
                    plan.col_post_at(idx),
                    is_sec,
                    cache,
                    buf,
                )
            },
        )?;
    }
    out.push(b']');
    Ok(())
}

pub(super) fn write_jsonb_dto_collection(
    py: Python<'_>,
    spec: &DtoCollectionSpec,
    row: &PgRow,
    cache: &PyTypeCache,
    out: &mut Vec<u8>,
) -> PyResult<()> {
    let Some(raw) = raw_jsonb_slice(row, spec.col_idx)? else {
        out.extend_from_slice(b"[]");
        return Ok(());
    };
    let rows = parse_json_array_elements(raw).map_err(wire_err_to_py)?;
    out.push(b'[');
    for (r_idx, row_slice) in rows.iter().enumerate() {
        if r_idx > 0 {
            out.push(b',');
        }
        let cells = parse_json_array_elements(row_slice).map_err(wire_err_to_py)?;
        if cells.len() != spec.fields.len() {
            return Err(PyValueError::new_err(format!(
                "JSONB column count mismatch hydrating collection DTO: got {}, expected {}",
                cells.len(),
                spec.fields.len()
            )));
        }
        out.push(b'{');
        for (c, f) in spec.fields.iter().enumerate() {
            if c > 0 {
                out.push(b',');
            }
            out.extend_from_slice(&f.json_key);
            write_jsonb_cell(py, cells[c], &f.kind, &f.post, false, cache, out)?;
        }
        out.push(b'}');
    }
    out.push(b']');
    Ok(())
}

pub(super) fn write_jsonb_type_table_collection(
    col_idx: usize,
    row: &PgRow,
    out: &mut Vec<u8>,
) -> PyResult<()> {
    let Some(raw) = raw_jsonb_slice(row, col_idx)? else {
        out.extend_from_slice(b"[]");
        return Ok(());
    };
    let rows = parse_json_array_elements(raw).map_err(wire_err_to_py)?;
    out.push(b'[');
    for (r_idx, row_slice) in rows.iter().enumerate() {
        if r_idx > 0 {
            out.push(b',');
        }
        let cells = parse_json_array_elements(row_slice).map_err(wire_err_to_py)?;
        let pk = cells.first().ok_or_else(|| {
            PyValueError::new_err("Empty JSONB row hydrating TypeTable collection")
        })?;
        out.extend_from_slice(pk);
    }
    out.push(b']');
    Ok(())
}
