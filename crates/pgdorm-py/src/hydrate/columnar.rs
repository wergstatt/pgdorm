//! Native PostgreSQL binary columnar `array_agg(...)` hydration for decorrelated `Select.include()`.

use pgdorm_ir::PgType;
use pgdorm_wire::{parse_binary_array_1d, BinaryArray1d, ColumnMeta, PgRow};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::decode_py::decode_binary_slice_to_py;
use crate::errors::wire_err_to_py;
use crate::hydrate::nested_slots::{
    call_model_ctor, wrap_collection, DtoCollectionSpec, ModelCtor,
};
use crate::hydrate::post::oids_compatible;
use crate::hydrate::table::TableHydrationPlan;
use crate::hydrate::RowHydrateCtx;

pub(super) fn parse_columnar_arrays<'a>(
    row: &'a PgRow,
    col_offset: usize,
    col_count: usize,
) -> PyResult<Option<(usize, Vec<BinaryArray1d<'a>>)>> {
    let mut cols = Vec::with_capacity(col_count);
    let mut expected_n: Option<usize> = None;
    for c in 0..col_count {
        let raw_opt = row
            .raw_col_with_format(col_offset + c)
            .map_err(wire_err_to_py)?;
        let raw = match (raw_opt, c) {
            (None, 0) => return Ok(None),
            (None, _) => {
                return Err(PyValueError::new_err(
                    "Unexpected NULL columnar array alongside non-NULL sibling column",
                ));
            }
            (Some(r), _) => r,
        };
        if raw.format != 1 {
            return Err(PyValueError::new_err(
                "Columnar include collection requires binary PostgreSQL wire format",
            ));
        }
        let arr = parse_binary_array_1d(raw.bytes).map_err(wire_err_to_py)?;
        match expected_n {
            None => expected_n = Some(arr.cells.len()),
            Some(n) if arr.cells.len() != n => {
                return Err(PyValueError::new_err(format!(
                    "Columnar include length mismatch: column {c} has {} elements, expected {n}",
                    arr.cells.len()
                )));
            }
            Some(_) => {}
        }
        cols.push(arr);
    }
    Ok(expected_n.map(|n| (n, cols)))
}

#[inline]
fn decode_opt_cell(
    py: Python<'_>,
    arr: &BinaryArray1d<'_>,
    row_idx: usize,
    ctx: &RowHydrateCtx<'_>,
) -> PyResult<Py<PyAny>> {
    match arr.cells[row_idx] {
        None => Ok(py.None()),
        Some(slice) => decode_binary_slice_to_py(py, slice, arr.elem_oid, ctx.cache),
    }
}

pub(super) fn hydrate_table_columnar(
    py: Python<'_>,
    plan: &Py<TableHydrationPlan>,
    col_offset: usize,
    col_count: usize,
    as_tuple: bool,
    row: &PgRow,
    ctx: &RowHydrateCtx<'_>,
) -> PyResult<Py<PyAny>> {
    let Some((n, cols)) = parse_columnar_arrays(row, col_offset, col_count)? else {
        return wrap_collection(py, Vec::new(), as_tuple);
    };
    let plan_ref = plan.bind(py).borrow();
    let expected = plan_ref.col_order_len();
    let has_xmin = col_count == expected + 1;
    if col_count != expected && !has_xmin {
        return Err(PyValueError::new_err(format!(
            "Columnar include column count mismatch: got {col_count}, expected {expected}"
        )));
    }
    let mut out = Vec::with_capacity(n);
    for r in 0..n {
        let xmin_holder = if has_xmin {
            let v = decode_opt_cell(py, &cols[expected], r, ctx)?;
            (!v.is_none(py)).then_some(v)
        } else {
            None
        };
        out.push(plan_ref.hydrate_with_decoder(py, xmin_holder, ctx, |c| {
            decode_opt_cell(py, &cols[c], r, ctx)
        })?);
    }
    wrap_collection(py, out, as_tuple)
}

pub(super) fn hydrate_type_table_columnar(
    py: Python<'_>,
    cls: &Py<PyAny>,
    col_offset: usize,
    as_tuple: bool,
    row: &PgRow,
    ctx: &RowHydrateCtx<'_>,
) -> PyResult<Py<PyAny>> {
    let Some((n, cols)) = parse_columnar_arrays(row, col_offset, 1)? else {
        return wrap_collection(py, Vec::new(), as_tuple);
    };
    let cls_bound = cls.bind(py);
    let mut out = Vec::with_capacity(n);
    for r in 0..n {
        let pk = decode_opt_cell(py, &cols[0], r, ctx)?;
        out.push(cls_bound.call1((pk,))?.unbind());
    }
    wrap_collection(py, out, as_tuple)
}

pub(super) fn hydrate_dto_columnar(
    py: Python<'_>,
    spec: &DtoCollectionSpec,
    row: &PgRow,
    ctx: &RowHydrateCtx<'_>,
) -> PyResult<Py<PyAny>> {
    let Some((n, cols)) = parse_columnar_arrays(row, spec.col_idx, spec.fields.len())? else {
        return wrap_collection(py, Vec::new(), spec.as_tuple);
    };
    let ctor = ModelCtor {
        cls: &spec.cls,
        dict_validate: spec.dict_validate.as_ref(),
        kw_only: spec.kw_only,
    };
    let mut out = Vec::with_capacity(n);
    for r in 0..n {
        out.push(call_model_ctor(
            py,
            &ctor,
            spec.fields.len(),
            |i| &spec.fields[i].name,
            |i| {
                let raw = decode_opt_cell(py, &cols[i], r, ctx)?;
                spec.fields[i].post.apply(py, raw)
            },
        )?);
    }
    wrap_collection(py, out, spec.as_tuple)
}

fn array_elem_oid(meta: &ColumnMeta) -> Option<u32> {
    match PgType::from_oid(meta.pg_oid)? {
        PgType::Array(inner) => Some(inner.pg_oid()),
        _ => None,
    }
}

pub(super) fn check_columnar_table_oids(
    plan: &TableHydrationPlan,
    columns: &[ColumnMeta],
    col_offset: usize,
    col_count: usize,
) -> PyResult<()> {
    for ((col_name, exp_oid), meta) in plan.expected_oids().iter().zip(&columns[col_offset..]) {
        let Some(elem_oid) = array_elem_oid(meta) else {
            return Err(PyValueError::new_err(format!(
                "Schema drift hydrating columnar include column {col_name:?} (wire column {:?}): expected array OID, server returned OID {}",
                meta.name, meta.pg_oid
            )));
        };
        if !oids_compatible(*exp_oid, elem_oid) {
            return Err(PyValueError::new_err(format!(
                "Schema drift hydrating columnar include column {col_name:?} (wire column {:?}): expected element OID {exp_oid}, server returned array OID {} (element OID {elem_oid})",
                meta.name, meta.pg_oid
            )));
        }
    }
    if col_count == plan.col_order_len() + 1 {
        let meta = &columns[col_offset + plan.col_order_len()];
        if !array_elem_oid(meta).is_some_and(|e| oids_compatible(28, e)) {
            return Err(PyValueError::new_err(format!(
                "Schema drift hydrating columnar include xmin (wire column {:?}): expected xid[] OID, server returned OID {}",
                meta.name, meta.pg_oid
            )));
        }
    }
    Ok(())
}

pub(super) fn check_columnar_type_table_oid(
    columns: &[ColumnMeta],
    col_offset: usize,
) -> PyResult<()> {
    let meta = &columns[col_offset];
    if !array_elem_oid(meta).is_some_and(|e| oids_compatible(23, e)) {
        return Err(PyValueError::new_err(format!(
            "Schema drift hydrating columnar TypeTable include (wire column {:?}): expected integer array OID, server returned OID {}",
            meta.name, meta.pg_oid
        )));
    }
    Ok(())
}

pub(super) fn check_columnar_dto_oids(
    columns: &[ColumnMeta],
    col_offset: usize,
    col_count: usize,
) -> PyResult<()> {
    for meta in &columns[col_offset..col_offset + col_count] {
        if array_elem_oid(meta).is_none() {
            return Err(PyValueError::new_err(format!(
                "Schema drift hydrating columnar DTO include (wire column {:?}): expected array OID, server returned OID {}",
                meta.name, meta.pg_oid
            )));
        }
    }
    Ok(())
}
