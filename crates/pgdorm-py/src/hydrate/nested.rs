//! Flat and nested `.into(Model)` hydration for `QueryResult`.

use std::collections::HashSet;

use pgdorm_wire::{ColumnMeta, PgRow, QueryResult};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString, PyTuple};

use crate::convert::py_types;
use crate::decode_py::decode_row_col_to_py;
use crate::hydrate::nested_slots::{
    all_cells_null, call_model_ctor, check_non_null_field, hydrate_collection_field,
    parse_collection_field, parse_table_field, pydantic_tuple_validate_fn, DtoCollectionSpec,
    ModelCtor, NestedField, NestedFieldKind, NestedNode,
};
use crate::hydrate::table::oids_compatible;
use crate::hydrate::{with_hydrate_ctx, ColPostProcess, RowHydrateCtx};

impl NestedNode {
    fn from_py(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Self> {
        let tup = obj.cast::<PyTuple>()?;
        let cls = tup.get_item(0)?;
        let nullable: bool = tup.get_item(1)?.extract()?;
        let kw_only: bool = tup.get_item(2)?.extract()?;
        let leaf_start: usize = tup.get_item(3)?.extract()?;
        let leaf_end: usize = tup.get_item(4)?.extract()?;
        let raw_fields = tup.get_item(5)?;
        let fields_tup = raw_fields.cast::<PyTuple>()?;

        let mut fields = Vec::with_capacity(fields_tup.len());
        let mut field_names = Vec::with_capacity(fields_tup.len());
        for item in fields_tup.iter() {
            let pair = item.cast::<PyTuple>()?;
            let name_str: String = pair.get_item(0)?.extract()?;
            let name = PyString::intern(py, &name_str).unbind();
            field_names.push(name.clone_ref(py));
            let target = pair.get_item(1)?;
            let kind = if let Ok(idx) = target.extract::<usize>() {
                NestedFieldKind::Leaf { idx, post: None }
            } else {
                let sub_tup = target.cast::<PyTuple>()?;
                match sub_tup.len() {
                    3 => {
                        let idx: usize = sub_tup.get_item(0)?.extract()?;
                        let post =
                            ColPostProcess::from_pair(&sub_tup.get_item(1)?, &sub_tup.get_item(2)?);
                        NestedFieldKind::Leaf {
                            idx,
                            post: post.is_active().then_some(post),
                        }
                    }
                    4 => parse_table_field(py, sub_tup)?,
                    5 => parse_collection_field(py, sub_tup)?,
                    _ => NestedFieldKind::Child(Self::from_py(py, &target)?),
                }
            };
            fields.push(NestedField { name, kind });
        }

        let tuple_validate = pydantic_tuple_validate_fn(py, &cls, &field_names)?;
        let model_validate = if tuple_validate.is_some() {
            None
        } else {
            cls.getattr("model_validate").ok().map(Bound::unbind)
        };

        Ok(Self {
            cls: cls.unbind(),
            tuple_validate,
            model_validate,
            nullable,
            kw_only,
            leaf_start,
            leaf_end,
            fields,
        })
    }

    fn check_oids(&self, py: Python<'_>, columns: &[ColumnMeta]) -> PyResult<()> {
        for field in &self.fields {
            match &field.kind {
                NestedFieldKind::Leaf { .. } => {}
                NestedFieldKind::Table {
                    plan, col_offset, ..
                } => {
                    plan.bind(py)
                        .borrow()
                        .check_column_oids(columns, *col_offset)?;
                }
                NestedFieldKind::TypeTable {
                    cls_name,
                    col_offset,
                    ..
                } => {
                    let meta = &columns[*col_offset];
                    if !oids_compatible(23, meta.pg_oid) {
                        return Err(PyValueError::new_err(format!(
                            "Schema drift hydrating TypeTable {cls_name} (wire column {:?}): expected PostgreSQL OID 23, server returned OID {}",
                            meta.name, meta.pg_oid
                        )));
                    }
                }
                NestedFieldKind::TableCollection { col_idx, .. }
                | NestedFieldKind::TypeTableCollection { col_idx, .. }
                | NestedFieldKind::DtoCollection(DtoCollectionSpec { col_idx, .. }) => {
                    let meta = &columns[*col_idx];
                    if !oids_compatible(3802, meta.pg_oid) {
                        return Err(PyValueError::new_err(format!(
                            "Schema drift hydrating nested collection (wire column {:?}): expected JSONB OID 3802, server returned OID {}",
                            meta.name, meta.pg_oid
                        )));
                    }
                }
                NestedFieldKind::Child(child) => child.check_oids(py, columns)?,
            }
        }
        Ok(())
    }

    fn hydrate_field(
        py: Python<'_>,
        field: &NestedField,
        row: &PgRow,
        ctx: &RowHydrateCtx<'_>,
    ) -> PyResult<Py<PyAny>> {
        match &field.kind {
            NestedFieldKind::Leaf { idx, post } => {
                let raw = decode_row_col_to_py(py, row, *idx, ctx.cache)?;
                match post {
                    Some(p) => p.apply(py, raw),
                    None => Ok(raw),
                }
            }
            NestedFieldKind::Table {
                plan,
                cls_name,
                nullable,
                col_offset,
                col_end,
            } => {
                if check_non_null_field(row, *col_offset, *col_end, *nullable, cls_name, "table")? {
                    return Ok(py.None());
                }
                let plan_ref = plan.bind(py).borrow();
                let xmin_col = (*col_end == *col_offset + plan_ref.col_order_len() + 1)
                    .then_some(*col_offset + plan_ref.col_order_len());
                plan_ref.hydrate_row_at(py, row, *col_offset, xmin_col, ctx)
            }
            NestedFieldKind::TypeTable {
                cls,
                cls_name,
                nullable,
                col_offset,
                col_end,
            } => {
                if check_non_null_field(
                    row,
                    *col_offset,
                    *col_end,
                    *nullable,
                    cls_name,
                    "TypeTable",
                )? {
                    return Ok(py.None());
                }
                let pk_val = decode_row_col_to_py(py, row, *col_offset, ctx.cache)?;
                Ok(cls.bind(py).call1((pk_val,))?.unbind())
            }
            NestedFieldKind::TableCollection { .. }
            | NestedFieldKind::TypeTableCollection { .. }
            | NestedFieldKind::DtoCollection(_) => {
                hydrate_collection_field(py, &field.kind, row, ctx)
            }
            NestedFieldKind::Child(child) => child.hydrate(py, row, ctx),
        }
    }

    fn hydrate(&self, py: Python<'_>, row: &PgRow, ctx: &RowHydrateCtx<'_>) -> PyResult<Py<PyAny>> {
        if self.nullable
            && self.leaf_start < self.leaf_end
            && all_cells_null(row, self.leaf_start, self.leaf_end)?
        {
            return Ok(py.None());
        }

        let ctor = ModelCtor {
            cls: &self.cls,
            tuple_validate: self.tuple_validate.as_ref(),
            model_validate: self.model_validate.as_ref(),
            kw_only: self.kw_only,
        };
        call_model_ctor(
            py,
            &ctor,
            self.fields.len(),
            |i| &self.fields[i].name,
            |i| Self::hydrate_field(py, &self.fields[i], row, ctx),
        )
    }
}

pub(super) fn hydrate_nested_model(
    py: Python<'_>,
    carrier: &Bound<'_, PyAny>,
    res: &QueryResult,
) -> PyResult<Vec<Py<PyAny>>> {
    let plan_obj = carrier.getattr("__pg_nested_plan__")?;
    let root = NestedNode::from_py(py, &plan_obj)?;
    let expected = root.leaf_end;
    if !res.rows.is_empty() && res.columns.len() != expected {
        return Err(PyValueError::new_err(format!(
            "Column count mismatch hydrating nested model: query returned {}, expected {}",
            res.columns.len(),
            expected
        )));
    }
    if !res.columns.is_empty() {
        if res.columns.len() < expected {
            return Err(PyValueError::new_err(format!(
                "Column count mismatch hydrating nested model: query returned {}, expected {}",
                res.columns.len(),
                expected
            )));
        }
        root.check_oids(py, &res.columns)?;
    }
    with_hydrate_ctx(py, |ctx| {
        let mut out = Vec::with_capacity(res.rows.len());
        for row in &res.rows {
            out.push(root.hydrate(py, row, ctx)?);
        }
        Ok(out)
    })
}

pub(super) fn hydrate_into_plan(
    py: Python<'_>,
    carrier: &Bound<'_, PyAny>,
    res: &QueryResult,
) -> PyResult<Vec<Py<PyAny>>> {
    let plan_obj = carrier.getattr("__pg_into_plan__")?;
    let plan_tup = plan_obj.cast::<PyTuple>()?;
    let model_cls = plan_tup.get_item(0)?;
    let post_map_obj = plan_tup.get_item(1)?;
    let post_map = post_map_obj.cast::<PyDict>()?;
    let mut posts = Vec::with_capacity(res.columns.len());
    for col in res.columns.iter() {
        let post = match post_map.get_item(col.name.as_str())? {
            Some(val) => ColPostProcess::from_opt_tuple(&val)?,
            None => None,
        };
        posts.push(post);
    }
    hydrate_into_model_with_posts(py, &model_cls, res, Some(&posts))
}

pub(super) fn hydrate_into_model(
    py: Python<'_>,
    model_cls: &Bound<'_, PyAny>,
    res: &QueryResult,
) -> PyResult<Vec<Py<PyAny>>> {
    hydrate_into_model_with_posts(py, model_cls, res, None)
}

fn hydrate_into_model_with_posts(
    py: Python<'_>,
    model_cls: &Bound<'_, PyAny>,
    res: &QueryResult,
    posts: Option<&[Option<ColPostProcess>]>,
) -> PyResult<Vec<Py<PyAny>>> {
    let ncols = res.columns.len();
    let mut col_names: Vec<Py<PyString>> = Vec::with_capacity(ncols);
    let mut seen = HashSet::with_capacity(ncols);
    for col in res.columns.iter() {
        if !seen.insert(col.name.as_str()) {
            let cls_name = model_cls
                .getattr("__name__")
                .and_then(|n| n.extract::<String>())
                .unwrap_or_else(|_| "model".to_string());
            return Err(PyValueError::new_err(format!(
                "Duplicate column name {:?} when hydrating into {}; use .alias(...) to disambiguate",
                col.name, cls_name
            )));
        }
        col_names.push(PyString::intern(py, &col.name).unbind());
    }
    let cache = py_types(py)?;
    if let Some(validate_fn) = pydantic_tuple_validate_fn(py, model_cls, &col_names)? {
        let validate_bound = validate_fn.bind(py);
        let mut out = Vec::with_capacity(res.rows.len());
        for row in &res.rows {
            let mut vals = Vec::with_capacity(ncols);
            for i in 0..ncols {
                let raw = decode_row_col_to_py(py, row, i, cache)?;
                let val = match posts.and_then(|ps| ps.get(i)).and_then(Option::as_ref) {
                    Some(post) => post.apply(py, raw)?,
                    None => raw,
                };
                vals.push(val);
            }
            let tup = PyTuple::new(py, vals)?;
            out.push(validate_bound.call1((tup,))?.unbind());
        }
        return Ok(out);
    }
    let model_validate = model_cls.getattr("model_validate").ok();
    let mut out = Vec::with_capacity(res.rows.len());
    for row in &res.rows {
        let kwargs = PyDict::new(py);
        for (i, name) in col_names.iter().enumerate() {
            let raw = decode_row_col_to_py(py, row, i, cache)?;
            let val = match posts.and_then(|ps| ps.get(i)).and_then(Option::as_ref) {
                Some(post) => post.apply(py, raw)?,
                None => raw,
            };
            kwargs.set_item(name.bind(py), val)?;
        }
        let inst = if let Some(ref validate_fn) = model_validate {
            validate_fn.call1((&kwargs,))?
        } else {
            model_cls.call((), Some(&kwargs))?
        };
        out.push(inst.unbind());
    }
    Ok(out)
}
