//! Direct PyO3 Rust slot hydration (`QueryResult` -> slotted `pg.Table` instances).
//!
//! Bypasses intermediate per-row Python tuples, Python `zip(...)` loops, and per-cell
//! `__pg_columns__` dict lookups by pre-interning CPython slot names once per query and
//! writing decoded values directly into `object.__new__(TableCls)` slots inside Rust.

use pgdorm_ir::Value;
use pgdorm_wire::{PgRow, QueryResult};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};

use crate::convert::value_to_py;
use crate::errors::wire_err_to_py;

static OBJECT_NEW: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
static OMITTED_MASK_ATTR: PyOnceLock<Py<PyString>> = PyOnceLock::new();
static XMIN_ATTR: PyOnceLock<Py<PyString>> = PyOnceLock::new();
static HYDRATION_PLAN_ATTR: PyOnceLock<Py<PyString>> = PyOnceLock::new();

fn omitted_mask_attr(py: Python<'_>) -> &Bound<'_, PyString> {
    OMITTED_MASK_ATTR
        .get_or_init(py, || PyString::intern(py, "_pg_omitted_mask").unbind())
        .bind(py)
}

fn xmin_attr(py: Python<'_>) -> &Bound<'_, PyString> {
    XMIN_ATTR
        .get_or_init(py, || PyString::intern(py, "_pg_xmin").unbind())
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
    /// `(column_name, expected_pg_oid)` aligned to `table_cls.__pg_column_order__` (`0` = custom).
    expected_oids: Vec<(String, u32)>,
    kind: HydrateKind,
}

fn oids_compatible(expected: u32, actual: u32) -> bool {
    if expected == 0 || actual == 0 || expected == actual {
        return true;
    }
    // Text-family aliases ("char"/name/text/pg_node_tree/bpchar/varchar/cstring)
    const TEXT_FAMILY: &[u32] = &[18, 19, 25, 194, 1042, 1043, 2275];
    if TEXT_FAMILY.contains(&expected) && TEXT_FAMILY.contains(&actual) {
        return true;
    }
    // Integer-family coercions (int2/int4/int8/oid/xid)
    const INT_FAMILY: &[u32] = &[20, 21, 23, 26, 28];
    if INT_FAMILY.contains(&expected) && INT_FAMILY.contains(&actual) {
        return true;
    }
    // Integer-array & int2vector catalog coercions
    const INT_ARRAY_FAMILY: &[u32] = &[22, 1005, 1007, 1016];
    if INT_ARRAY_FAMILY.contains(&expected) && INT_ARRAY_FAMILY.contains(&actual) {
        return true;
    }
    // Floating-point coercions (float4/float8)
    const FLOAT_FAMILY: &[u32] = &[700, 701];
    if FLOAT_FAMILY.contains(&expected) && FLOAT_FAMILY.contains(&actual) {
        return true;
    }
    // JSON / JSONB
    const JSON_FAMILY: &[u32] = &[114, 3802];
    if JSON_FAMILY.contains(&expected) && JSON_FAMILY.contains(&actual) {
        return true;
    }
    // Timestamp / Timestamptz
    const TS_FAMILY: &[u32] = &[1114, 1184];
    if TS_FAMILY.contains(&expected) && TS_FAMILY.contains(&actual) {
        return true;
    }
    // CIDR / INET
    const NET_FAMILY: &[u32] = &[650, 869];
    NET_FAMILY.contains(&expected) && NET_FAMILY.contains(&actual)
}

impl TableHydrationPlan {
    fn from_table_cls(py: Python<'_>, table_cls: &Bound<'_, PyAny>) -> PyResult<Self> {
        let col_order: Vec<String> = table_cls.getattr("__pg_column_order__")?.extract()?;
        let cols_dict = table_cls.getattr("__pg_columns__")?;

        let variants_obj = table_cls.getattr("__pg_variants__")?;
        let variants_dict = variants_obj.cast::<PyDict>()?;
        let col_order_len = col_order.len();
        let variants_len = variants_dict.len();
        let mut expected_oids = Vec::with_capacity(col_order.len());
        for col_name in &col_order {
            let col_desc = cols_dict.get_item(col_name)?;
            let oid: u32 = col_desc
                .getattr("rust_pg_type")?
                .getattr("oid")?
                .extract()?;
            expected_oids.push((col_name.clone(), oid));
        }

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
                expected_oids,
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
            expected_oids,
            kind: HydrateKind::Direct { slots },
        })
    }

    fn hydrate_row_at(
        &self,
        py: Python<'_>,
        row: &PgRow,
        col_offset: usize,
        xmin_col: Option<usize>,
    ) -> PyResult<Py<PyAny>> {
        let obj_new = object_new_fn(py)?;
        let omitted_attr = omitted_mask_attr(py);
        let xmin_a = xmin_attr(py);
        let xmin_val: Py<PyAny> = match xmin_col {
            Some(idx) => value_to_py(py, row.decode_col(idx).map_err(wire_err_to_py)?)?,
            None => py.None(),
        };

        match &self.kind {
            HydrateKind::Direct { slots } => {
                let cls_bound = self.table_cls.bind(py);
                let inst = obj_new.call1((cls_bound,))?;
                inst.setattr(omitted_attr, 0u8)?;
                inst.setattr(xmin_a, xmin_val.bind(py))?;
                for (i, (slot_name, post)) in slots.iter().enumerate() {
                    let val = row.decode_col(col_offset + i).map_err(wire_err_to_py)?;
                    let py_val = post.apply(py, value_to_py(py, val)?)?;
                    inst.setattr(slot_name.bind(py), py_val)?;
                }
                Ok(inst.unbind())
            }
            HydrateKind::PolymorphicSti {
                col_post,
                disc_idx,
                root_slots,
                variants,
            } => {
                let root_cls = self.table_cls.bind(py);
                let mut decoded: Vec<Py<PyAny>> = Vec::with_capacity(col_post.len());
                for (i, post) in col_post.iter().enumerate() {
                    let val = row.decode_col(col_offset + i).map_err(wire_err_to_py)?;
                    let py_val = post.apply(py, value_to_py(py, val)?)?;
                    decoded.push(py_val);
                }
                let disc_val = decoded[*disc_idx].bind(py);
                for v in variants {
                    if disc_val.eq(v.key.bind(py))? {
                        let inst = obj_new.call1((v.cls.bind(py),))?;
                        inst.setattr(omitted_attr, 0u8)?;
                        inst.setattr(xmin_a, xmin_val.bind(py))?;
                        for (slot_name, root_idx) in &v.slots {
                            inst.setattr(slot_name.bind(py), decoded[*root_idx].bind(py))?;
                        }
                        return Ok(inst.unbind());
                    }
                }
                let inst = obj_new.call1((root_cls,))?;
                inst.setattr(omitted_attr, 0u8)?;
                inst.setattr(xmin_a, xmin_val.bind(py))?;
                for (slot_name, py_val) in root_slots.iter().zip(decoded.iter()) {
                    inst.setattr(slot_name.bind(py), py_val.bind(py))?;
                }
                Ok(inst.unbind())
            }
        }
    }

    fn hydrate_record_values(&self, py: Python<'_>, values: Vec<Value>) -> PyResult<Py<PyAny>> {
        let obj_new = object_new_fn(py)?;
        let omitted_attr = omitted_mask_attr(py);
        let xmin_a = xmin_attr(py);
        let has_xmin = values.len() == self.col_order_len + 1;
        if values.len() != self.col_order_len && !has_xmin {
            return Err(PyValueError::new_err(format!(
                "Record field count mismatch hydrating table: got {}, expected {}",
                values.len(),
                self.col_order_len
            )));
        }
        let mut iter = values.into_iter();
        match &self.kind {
            HydrateKind::Direct { slots } => {
                let cls_bound = self.table_cls.bind(py);
                let inst = obj_new.call1((cls_bound,))?;
                inst.setattr(omitted_attr, 0u8)?;
                for (slot_name, post) in slots {
                    let val = iter.next().unwrap_or(Value::Null);
                    let py_val = post.apply(py, value_to_py(py, val)?)?;
                    inst.setattr(slot_name.bind(py), py_val)?;
                }
                let xmin_val = match iter.next() {
                    Some(v) => value_to_py(py, v)?,
                    None => py.None(),
                };
                inst.setattr(xmin_a, xmin_val.bind(py))?;
                Ok(inst.unbind())
            }
            HydrateKind::PolymorphicSti {
                col_post,
                disc_idx,
                root_slots,
                variants,
            } => {
                let root_cls = self.table_cls.bind(py);
                let mut decoded: Vec<Py<PyAny>> = Vec::with_capacity(col_post.len());
                for post in col_post {
                    let val = iter.next().unwrap_or(Value::Null);
                    let py_val = post.apply(py, value_to_py(py, val)?)?;
                    decoded.push(py_val);
                }
                let xmin_val = match iter.next() {
                    Some(v) => value_to_py(py, v)?,
                    None => py.None(),
                };
                let disc_val = decoded[*disc_idx].bind(py);
                for v in variants {
                    if disc_val.eq(v.key.bind(py))? {
                        let inst = obj_new.call1((v.cls.bind(py),))?;
                        inst.setattr(omitted_attr, 0u8)?;
                        inst.setattr(xmin_a, xmin_val.bind(py))?;
                        for (slot_name, root_idx) in &v.slots {
                            inst.setattr(slot_name.bind(py), decoded[*root_idx].bind(py))?;
                        }
                        return Ok(inst.unbind());
                    }
                }
                let inst = obj_new.call1((root_cls,))?;
                inst.setattr(omitted_attr, 0u8)?;
                inst.setattr(xmin_a, xmin_val.bind(py))?;
                for (slot_name, py_val) in root_slots.iter().zip(decoded.iter()) {
                    inst.setattr(slot_name.bind(py), py_val.bind(py))?;
                }
                Ok(inst.unbind())
            }
        }
    }

    fn validate_result_oids(&self, res: &QueryResult) -> PyResult<()> {
        for ((col_name, expected_oid), meta) in self.expected_oids.iter().zip(res.columns.iter()) {
            if !oids_compatible(*expected_oid, meta.pg_oid) {
                return Err(PyValueError::new_err(format!(
                    "Schema drift hydrating column {col_name:?} (wire column {:?}): expected PostgreSQL OID {expected_oid}, server returned OID {}",
                    meta.name, meta.pg_oid
                )));
            }
        }
        Ok(())
    }

    fn hydrate_rows(&self, py: Python<'_>, res: &QueryResult) -> PyResult<Vec<Py<PyAny>>> {
        let expected = self.col_order_len;
        let has_xmin = !res.rows.is_empty() && res.columns.len() == expected + 1;
        if !res.rows.is_empty() && res.columns.len() != expected && !has_xmin {
            return Err(PyValueError::new_err(format!(
                "Column count mismatch hydrating table: query returned {}, expected {}",
                res.columns.len(),
                expected
            )));
        }
        if !res.columns.is_empty() && res.columns.len() >= expected {
            self.validate_result_oids(res)?;
        }
        let xmin_col = if has_xmin { Some(expected) } else { None };
        let mut out = Vec::with_capacity(res.rows.len());
        for row in &res.rows {
            out.push(self.hydrate_row_at(py, row, 0, xmin_col)?);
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

fn hydrate_into_model(
    py: Python<'_>,
    model_cls: &Bound<'_, PyAny>,
    res: &QueryResult,
) -> PyResult<Vec<Py<PyAny>>> {
    let ncols = res.columns.len();
    let mut col_names: Vec<Bound<'_, PyString>> = Vec::with_capacity(ncols);
    let mut seen = std::collections::HashSet::with_capacity(ncols);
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
        col_names.push(PyString::intern(py, &col.name));
    }
    let model_validate = model_cls.getattr("model_validate").ok();
    let mut out = Vec::with_capacity(res.rows.len());
    for row in &res.rows {
        let kwargs = PyDict::new(py);
        for (i, name) in col_names.iter().enumerate() {
            let val = row.decode_col(i).map_err(wire_err_to_py)?;
            kwargs.set_item(name, value_to_py(py, val)?)?;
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

pub fn hydrate_query_result_with_py(
    py: Python<'_>,
    res: QueryResult,
    hydrate_cls: Option<&Py<PyAny>>,
) -> PyResult<Py<PyAny>> {
    let py_rows = if let Some(cls_obj) = hydrate_cls {
        let bound = cls_obj.bind(py);
        if let Ok(pair) = bound.cast::<PyTuple>() {
            // Binary composite nested load (`(ParentCls, ChildCls)`, E10)
            let parent_cls = pair.get_item(0)?;
            let child_cls = pair.get_item(1)?;
            let parent_plan = get_or_build_plan(py, &parent_cls)?;
            let child_plan = get_or_build_plan(py, &child_cls)?;
            let p_ref = parent_plan.borrow();
            let c_ref = child_plan.borrow();
            let p_cols = p_ref.col_order_len;
            let p_has_xmin = !res.rows.is_empty() && res.columns.len() == p_cols + 2;
            let p_xmin_col = if p_has_xmin { Some(p_cols) } else { None };
            let arr_col_idx = if p_has_xmin { p_cols + 1 } else { p_cols };
            let mut rows = Vec::with_capacity(res.rows.len());
            for row in &res.rows {
                let parent_inst = p_ref.hydrate_row_at(py, row, 0, p_xmin_col)?;
                let arr_val = row.decode_col(arr_col_idx).map_err(wire_err_to_py)?;
                let mut child_insts = Vec::new();
                if let Value::Array(_, items) = arr_val {
                    child_insts.reserve(items.len());
                    for item in items {
                        if let Value::Record(fields) = item {
                            child_insts.push(c_ref.hydrate_record_values(py, fields)?);
                        }
                    }
                }
                let child_list = PyList::new(py, child_insts)?.into_any().unbind();
                rows.push(
                    PyTuple::new(py, [parent_inst, child_list])?
                        .into_any()
                        .unbind(),
                );
            }
            rows
        } else if bound.hasattr("__pg_column_order__")? {
            let plan = get_or_build_plan(py, bound)?;
            plan.borrow().hydrate_rows(py, &res)?
        } else {
            hydrate_into_model(py, bound, &res)?
        }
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
