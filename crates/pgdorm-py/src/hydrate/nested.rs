//! Flat and nested `.into(Model)` hydration for `QueryResult`.

use std::collections::HashSet;

use pgdorm_wire::{ColumnMeta, PgRow, QueryResult};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyDict, PyString, PyTuple};

use crate::convert::py_types;
use crate::decode_py::decode_row_col_to_py;
use crate::hydrate::columnar::{
    check_columnar_dto_oids, check_columnar_table_oids, check_columnar_type_table_oid,
};
use crate::hydrate::nested_slots::{
    all_cells_null, call_model_ctor, check_non_null_field, hydrate_collection_field, make_json_key,
    parse_collection_field, parse_table_field, pydantic_dict_validate_fn, DtoCollectionSpec,
    ModelCtor, NestedField, NestedFieldKind, NestedNode,
};
use crate::hydrate::post::oids_compatible;
use crate::hydrate::{with_hydrate_ctx, ColPostProcess, RowHydrateCtx};

static NESTED_PLAN_ATTR: PyOnceLock<Py<PyString>> = PyOnceLock::new();

#[pyclass(name = "RustNestedPlan", frozen)]
pub(super) struct RustNestedPlan {
    pub(super) root: NestedNode,
}

pub(super) fn get_or_build_nested_plan<'py>(
    py: Python<'py>,
    carrier: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, RustNestedPlan>> {
    let attr = NESTED_PLAN_ATTR
        .get_or_init(py, || {
            PyString::intern(py, "__pg_rust_nested_plan__").unbind()
        })
        .bind(py);
    if let Ok(existing) = carrier.getattr(attr) {
        if let Ok(cached) = existing.cast::<RustNestedPlan>() {
            return Ok(cached.clone());
        }
    }
    let plan_obj = carrier.getattr("__pg_nested_plan__")?;
    let plan = Bound::new(
        py,
        RustNestedPlan {
            root: NestedNode::from_py(py, &plan_obj)?,
        },
    )?;
    let _ = carrier.setattr(attr, &plan);
    Ok(plan)
}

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
        for item in fields_tup.iter() {
            let pair = item.cast::<PyTuple>()?;
            let name_str: String = pair.get_item(0)?.extract()?;
            let name = PyString::intern(py, &name_str).unbind();
            let target = pair.get_item(1)?;
            let kind = if let Ok(idx) = target.extract::<usize>() {
                NestedFieldKind::Leaf { idx, post: None }
            } else {
                let sub_tup = target.cast::<PyTuple>()?;
                match sub_tup.len() {
                    3 | 7 => {
                        let idx: usize = sub_tup.get_item(0)?.extract()?;
                        let post = ColPostProcess::from_extended_tuple(sub_tup, 1)?;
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
            fields.push(NestedField {
                name,
                json_key: make_json_key(&name_str),
                kind,
            });
        }

        let dict_validate = pydantic_dict_validate_fn(py, &cls)?;

        Ok(Self {
            cls: cls.unbind(),
            dict_validate,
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
                NestedFieldKind::TableCollectionColumnar {
                    plan,
                    col_offset,
                    col_count,
                    ..
                } => {
                    check_columnar_table_oids(
                        &plan.bind(py).borrow(),
                        columns,
                        *col_offset,
                        *col_count,
                    )?;
                }
                NestedFieldKind::TypeTableCollectionColumnar { col_offset, .. } => {
                    check_columnar_type_table_oid(columns, *col_offset)?;
                }
                NestedFieldKind::DtoCollectionColumnar(spec) => {
                    check_columnar_dto_oids(columns, spec.col_idx, spec.fields.len())?;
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
            | NestedFieldKind::TableCollectionColumnar { .. }
            | NestedFieldKind::TypeTableCollection { .. }
            | NestedFieldKind::TypeTableCollectionColumnar { .. }
            | NestedFieldKind::DtoCollection(_)
            | NestedFieldKind::DtoCollectionColumnar(_) => {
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
            dict_validate: self.dict_validate.as_ref(),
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
    pub(super) fn validate_columns(&self, py: Python<'_>, res: &QueryResult) -> PyResult<()> {
        let expected = self.leaf_end;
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
            self.check_oids(py, &res.columns)?;
        }
        Ok(())
    }
}

pub(super) fn hydrate_nested_model(
    py: Python<'_>,
    carrier: &Bound<'_, PyAny>,
    res: &QueryResult,
) -> PyResult<Vec<Py<PyAny>>> {
    let plan = get_or_build_nested_plan(py, carrier)?;
    let root = &plan.borrow().root;
    root.validate_columns(py, res)?;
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
    let dict_validate = pydantic_dict_validate_fn(py, model_cls)?;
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
        let inst = if let Some(ref validate_fn) = dict_validate {
            validate_fn.bind(py).call1((&kwargs,))?
        } else {
            model_cls.call((), Some(&kwargs))?
        };
        out.push(inst.unbind());
    }
    Ok(out)
}
