//! Direct PyO3 Rust slot hydration (`QueryResult` -> slotted `pg.Table` instances).
//!
//! Bypasses intermediate per-row Python tuples, Python `zip(...)` loops, and per-cell
//! `__pg_columns__` dict lookups by pre-interning CPython slot names once per query and
//! writing decoded values directly into `object.__new__(TableCls)` slots inside Rust.

use pgdorm_wire::QueryResult;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};

use crate::convert::value_to_py;
use crate::errors::wire_err_to_py;

static OBJECT_NEW: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
static OMITTED_MASK_ATTR: PyOnceLock<Py<PyString>> = PyOnceLock::new();
static HYDRATION_PLAN_ATTR: PyOnceLock<Py<PyString>> = PyOnceLock::new();

fn omitted_mask_attr(py: Python<'_>) -> &Bound<'_, PyString> {
    OMITTED_MASK_ATTR
        .get_or_init(py, || PyString::intern(py, "_pg_omitted_mask").unbind())
        .bind(py)
}

fn hydration_plan_attr(py: Python<'_>) -> &Bound<'_, PyString> {
    HYDRATION_PLAN_ATTR
        .get_or_init(py, || {
            PyString::intern(py, "__pg_hydration_plan__").unbind()
        })
        .bind(py)
}

fn object_new_fn(py: Python<'_>) -> PyResult<&Bound<'_, PyAny>> {
    OBJECT_NEW
        .get_or_try_init(py, || {
            Ok(py
                .import("builtins")?
                .getattr("object")?
                .getattr("__new__")?
                .unbind())
        })
        .map(|f| f.bind(py))
}

struct ColPostProcess {
    enum_cls: Option<Py<PyAny>>,
    type_decorator: Option<Py<PyAny>>,
    json_adapter: Option<Py<PyAny>>,
}

impl ColPostProcess {
    fn from_col_desc(col_desc: &Bound<'_, PyAny>) -> PyResult<Self> {
        let opt = |attr: &str| -> PyResult<Option<Py<PyAny>>> {
            let v = col_desc.getattr(attr)?;
            Ok(if v.is_none() { None } else { Some(v.unbind()) })
        };
        Ok(Self {
            enum_cls: opt("enum_type")?,
            type_decorator: opt("type_decorator")?,
            json_adapter: opt("json_adapter")?,
        })
    }

    #[inline]
    fn apply(&self, py: Python<'_>, mut py_val: Py<PyAny>) -> PyResult<Py<PyAny>> {
        if py_val.is_none(py) {
            return Ok(py_val);
        }
        if let Some(dec) = &self.type_decorator {
            py_val = dec
                .bind(py)
                .call_method1("process_result_value", (py_val,))?
                .unbind();
            if py_val.is_none(py) {
                return Ok(py_val);
            }
        }
        if let Some(et) = &self.enum_cls {
            py_val = et.bind(py).call1((py_val,))?.unbind();
        }
        if let Some(adapter) = &self.json_adapter {
            py_val = adapter
                .bind(py)
                .call_method1("validate_python", (py_val,))?
                .unbind();
        }
        Ok(py_val)
    }
}

struct VariantTarget {
    key: Py<PyAny>,
    cls: Py<PyAny>,
    /// `(interned_slot_name, root_column_index)`
    slots: Vec<(Py<PyString>, usize)>,
}

enum HydrateKind {
    Direct {
        /// `(interned_slot_name, post_processor)` aligned to `table_cls.__pg_column_order__`.
        slots: Vec<(Py<PyString>, ColPostProcess)>,
    },
    PolymorphicSti {
        col_post: Vec<ColPostProcess>,
        disc_idx: usize,
        root_slots: Vec<Py<PyString>>,
        variants: Vec<VariantTarget>,
    },
}

#[pyclass(name = "RustHydrationPlan", frozen)]
pub struct TableHydrationPlan {
    col_order_len: usize,
    variants_len: usize,
    table_cls: Py<PyAny>,
    kind: HydrateKind,
}

impl TableHydrationPlan {
    fn from_table_cls(py: Python<'_>, table_cls: &Bound<'_, PyAny>) -> PyResult<Self> {
        let col_order: Vec<String> = table_cls.getattr("__pg_column_order__")?.extract()?;
        let cols_dict = table_cls.getattr("__pg_columns__")?;

        let variants_obj = table_cls.getattr("__pg_variants__")?;
        let variants_dict = variants_obj.cast::<PyDict>()?;
        let col_order_len = col_order.len();
        let variants_len = variants_dict.len();

        if !variants_dict.is_empty() {
            let disc_col_name: String = table_cls
                .getattr("__pg_inheritance__")?
                .getattr("discriminator_col")?
                .extract()?;
            let mut col_post = Vec::with_capacity(col_order.len());
            let mut root_slots = Vec::with_capacity(col_order.len());
            let mut disc_idx = None;
            for (idx, col_name) in col_order.iter().enumerate() {
                if col_name == &disc_col_name {
                    disc_idx = Some(idx);
                }
                let col_desc = cols_dict.get_item(col_name)?;
                let slot_str: String = col_desc.getattr("slot_name")?.extract()?;
                root_slots.push(PyString::intern(py, &slot_str).unbind());
                col_post.push(ColPostProcess::from_col_desc(&col_desc)?);
            }
            let disc_idx = disc_idx.ok_or_else(|| {
                PyValueError::new_err(format!(
                    "Discriminator column {disc_col_name:?} not found in __pg_column_order__"
                ))
            })?;

            let mut variants = Vec::with_capacity(variants_dict.len());
            for (v_key, v_cls) in variants_dict.iter() {
                let v_order: Vec<String> = v_cls.getattr("__pg_column_order__")?.extract()?;
                let v_cols = v_cls.getattr("__pg_columns__")?;
                let mut v_slots = Vec::with_capacity(v_order.len());
                for v_col_name in &v_order {
                    let root_idx =
                        col_order
                            .iter()
                            .position(|n| n == v_col_name)
                            .ok_or_else(|| {
                                PyValueError::new_err(format!(
                                    "Variant column {v_col_name:?} missing from STI root"
                                ))
                            })?;
                    let slot_str: String = v_cols
                        .get_item(v_col_name)?
                        .getattr("slot_name")?
                        .extract()?;
                    v_slots.push((PyString::intern(py, &slot_str).unbind(), root_idx));
                }
                variants.push(VariantTarget {
                    key: v_key.unbind(),
                    cls: v_cls.unbind(),
                    slots: v_slots,
                });
            }
            return Ok(Self {
                col_order_len,
                variants_len,
                table_cls: table_cls.clone().unbind(),
                kind: HydrateKind::PolymorphicSti {
                    col_post,
                    disc_idx,
                    root_slots,
                    variants,
                },
            });
        }

        let mut slots = Vec::with_capacity(col_order.len());
        for col_name in &col_order {
            let col_desc = cols_dict.get_item(col_name)?;
            let slot_str: String = col_desc.getattr("slot_name")?.extract()?;
            let post = ColPostProcess::from_col_desc(&col_desc)?;
            slots.push((PyString::intern(py, &slot_str).unbind(), post));
        }

        Ok(Self {
            col_order_len,
            variants_len,
            table_cls: table_cls.clone().unbind(),
            kind: HydrateKind::Direct { slots },
        })
    }

    fn hydrate_rows(&self, py: Python<'_>, res: &QueryResult) -> PyResult<Vec<Py<PyAny>>> {
        let obj_new = object_new_fn(py)?;
        let omitted_attr = omitted_mask_attr(py);
        let mut out = Vec::with_capacity(res.rows.len());

        match &self.kind {
            HydrateKind::Direct { slots } => {
                if !res.rows.is_empty() && res.columns.len() != slots.len() {
                    return Err(PyValueError::new_err(format!(
                        "Column count mismatch hydrating table: query returned {}, expected {}",
                        res.columns.len(),
                        slots.len()
                    )));
                }
                let cls_bound = self.table_cls.bind(py);
                for row in &res.rows {
                    let inst = obj_new.call1((cls_bound,))?;
                    inst.setattr(omitted_attr, 0u8)?;
                    for (i, (slot_name, post)) in slots.iter().enumerate() {
                        let val = row.decode_col(i).map_err(wire_err_to_py)?;
                        let py_val = post.apply(py, value_to_py(py, val)?)?;
                        inst.setattr(slot_name.bind(py), py_val)?;
                    }
                    out.push(inst.unbind());
                }
            }
            HydrateKind::PolymorphicSti {
                col_post,
                disc_idx,
                root_slots,
                variants,
            } => {
                if !res.rows.is_empty() && res.columns.len() != col_post.len() {
                    return Err(PyValueError::new_err(format!(
                        "Column count mismatch hydrating STI table: query returned {}, expected {}",
                        res.columns.len(),
                        col_post.len()
                    )));
                }
                let root_cls = self.table_cls.bind(py);
                let mut decoded: Vec<Py<PyAny>> = Vec::with_capacity(col_post.len());
                for row in &res.rows {
                    decoded.clear();
                    for (i, post) in col_post.iter().enumerate() {
                        let val = row.decode_col(i).map_err(wire_err_to_py)?;
                        let py_val = post.apply(py, value_to_py(py, val)?)?;
                        decoded.push(py_val);
                    }
                    let disc_val = decoded[*disc_idx].bind(py);
                    let mut matched = None;
                    for v in variants {
                        if disc_val.eq(v.key.bind(py))? {
                            matched = Some(v);
                            break;
                        }
                    }
                    if let Some(v) = matched {
                        let inst = obj_new.call1((v.cls.bind(py),))?;
                        inst.setattr(omitted_attr, 0u8)?;
                        for (slot_name, root_idx) in &v.slots {
                            inst.setattr(slot_name.bind(py), decoded[*root_idx].bind(py))?;
                        }
                        out.push(inst.unbind());
                    } else {
                        let inst = obj_new.call1((root_cls,))?;
                        inst.setattr(omitted_attr, 0u8)?;
                        for (slot_name, py_val) in root_slots.iter().zip(decoded.iter()) {
                            inst.setattr(slot_name.bind(py), py_val.bind(py))?;
                        }
                        out.push(inst.unbind());
                    }
                }
            }
        }
        Ok(out)
    }
}

fn get_or_build_plan<'py>(
    py: Python<'py>,
    table_cls: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, TableHydrationPlan>> {
    let plan_attr = hydration_plan_attr(py);
    let cur_cols_len = table_cls.getattr("__pg_column_order__")?.len()?;
    let cur_variants_len = table_cls.getattr("__pg_variants__")?.len()?;
    if let Ok(existing) = table_cls.getattr(plan_attr) {
        if let Ok(cached) = existing.cast::<TableHydrationPlan>() {
            let plan_ref = cached.borrow();
            if plan_ref.col_order_len == cur_cols_len
                && plan_ref.variants_len == cur_variants_len
                && plan_ref.table_cls.bind(py).is(table_cls)
            {
                drop(plan_ref);
                return Ok(cached.clone());
            }
        }
    }
    let plan = Bound::new(py, TableHydrationPlan::from_table_cls(py, table_cls)?)?;
    let _ = table_cls.setattr(plan_attr, &plan);
    Ok(plan)
}

pub fn hydrate_query_result_with_py(
    py: Python<'_>,
    res: QueryResult,
    hydrate_cls: Option<&Py<PyAny>>,
) -> PyResult<Py<PyAny>> {
    let py_rows = if let Some(cls_obj) = hydrate_cls {
        let plan = get_or_build_plan(py, cls_obj.bind(py))?;
        plan.borrow().hydrate_rows(py, &res)?
    } else {
        let mut rows = Vec::with_capacity(res.rows.len());
        let ncols = res.columns.len();
        for row in &res.rows {
            let mut cols = Vec::with_capacity(ncols);
            for i in 0..ncols {
                let val = row.decode_col(i).map_err(wire_err_to_py)?;
                cols.push(value_to_py(py, val)?);
            }
            rows.push(PyTuple::new(py, cols)?.into_any().unbind());
        }
        rows
    };
    let rows_list = PyList::new(py, py_rows)?;
    Ok(PyTuple::new(
        py,
        [
            rows_list.into_any().unbind(),
            res.rows_affected.into_pyobject(py)?.into_any().unbind(),
        ],
    )?
    .into_any()
    .unbind())
}

pub fn hydrate_query_result(
    res: QueryResult,
    hydrate_cls: Option<Py<PyAny>>,
) -> PyResult<Py<PyAny>> {
    Python::attach(|py| hydrate_query_result_with_py(py, res, hydrate_cls.as_ref()))
}

pub fn hydrate_pipeline_results(
    results: Vec<QueryResult>,
    hydrate_classes: Option<Vec<Option<Py<PyAny>>>>,
) -> PyResult<Py<PyAny>> {
    Python::attach(|py| {
        let out = PyList::empty(py);
        match hydrate_classes {
            Some(classes) => {
                for (res, cls_opt) in results.into_iter().zip(classes) {
                    out.append(hydrate_query_result_with_py(py, res, cls_opt.as_ref())?)?;
                }
            }
            None => {
                for res in results {
                    out.append(hydrate_query_result_with_py(py, res, None)?)?;
                }
            }
        }
        Ok(out.into_any().unbind())
    })
}
