//! Direct PyO3 Rust slot hydration for `pg.Table` models (direct + STI polymorphic).

use pgdorm_wire::{PgRow, QueryResult};
use pyo3::exceptions::PyValueError;
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyDict, PyInt, PyList, PyString};

use crate::convert::{py_types, PyTypeCache};
use crate::decode_py::decode_row_col_to_py;
use crate::hydrate::json_coerce::{coerce_json_cell, JsonColKind};
use crate::hydrate::{ClassSlotPlan, ColPostProcess, SlotTarget};

static OBJECT_NEW: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
static HYDRATION_PLAN_ATTR: PyOnceLock<Py<PyString>> = PyOnceLock::new();

pub(super) fn object_new_fn(py: Python<'_>) -> PyResult<&Bound<'_, PyAny>> {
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

struct VariantTarget {
    key: Py<PyAny>,
    alloc: ClassSlotPlan,
    slots: Vec<(SlotTarget, usize)>,
}

enum HydrateKind {
    Direct {
        slots: Vec<(SlotTarget, ColPostProcess)>,
        has_any_post_process: bool,
    },
    PolymorphicSti {
        col_post: Vec<ColPostProcess>,
        disc_idx: usize,
        root_slots: Vec<SlotTarget>,
        variants: Vec<VariantTarget>,
    },
}

#[pyclass(name = "RustHydrationPlan", frozen)]
pub struct TableHydrationPlan {
    col_order_len: usize,
    variants_len: usize,
    root_alloc: ClassSlotPlan,
    expected_oids: Vec<(String, u32)>,
    kind: HydrateKind,
}

pub(super) fn oids_compatible(expected: u32, actual: u32) -> bool {
    if expected == 0 || actual == 0 || expected == actual {
        return true;
    }
    const FAMILIES: &[&[u32]] = &[
        &[18, 19, 25, 194, 1042, 1043, 2275],
        &[20, 21, 23, 26, 28],
        &[22, 1005, 1007, 1016],
        &[700, 701],
        &[114, 3802],
        &[1114, 1184],
        &[650, 869],
    ];
    FAMILIES
        .iter()
        .any(|fam| fam.contains(&expected) && fam.contains(&actual))
}

fn build_sti_kind(
    py: Python<'_>,
    table_cls: &Bound<'_, PyAny>,
    root_allow_direct: bool,
    col_order: &[String],
    cols_dict: &Bound<'_, PyAny>,
    variants_dict: &Bound<'_, PyDict>,
) -> PyResult<HydrateKind> {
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
        root_slots.push(SlotTarget::resolve(
            py,
            table_cls,
            &slot_str,
            root_allow_direct,
        ));
        col_post.push(ColPostProcess::from_col_desc(&col_desc)?);
    }
    let disc_idx = disc_idx.ok_or_else(|| {
        PyValueError::new_err(format!(
            "Discriminator column {disc_col_name:?} not found in __pg_column_order__"
        ))
    })?;
    let mut variants = Vec::with_capacity(variants_dict.len());
    for (v_key, v_cls) in variants_dict.iter() {
        let v_alloc = ClassSlotPlan::from_cls(py, &v_cls);
        let v_order: Vec<String> = v_cls.getattr("__pg_column_order__")?.extract()?;
        let v_cols = v_cls.getattr("__pg_columns__")?;
        let mut v_slots = Vec::with_capacity(v_order.len());
        for v_col_name in &v_order {
            let root_idx = col_order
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
            v_slots.push((
                SlotTarget::resolve(py, &v_cls, &slot_str, v_alloc.allow_direct_descr),
                root_idx,
            ));
        }
        variants.push(VariantTarget {
            key: v_key.unbind(),
            alloc: v_alloc,
            slots: v_slots,
        });
    }
    Ok(HydrateKind::PolymorphicSti {
        col_post,
        disc_idx,
        root_slots,
        variants,
    })
}

pub(super) struct RowHydrateCtx<'py> {
    pub(super) cache: &'static PyTypeCache,
    pub(super) obj_new: &'py Bound<'py, PyAny>,
    pub(super) zero_ptr: *mut ffi::PyObject,
    pub(super) none_ptr: *mut ffi::PyObject,
}

impl TableHydrationPlan {
    fn from_table_cls(py: Python<'_>, table_cls: &Bound<'_, PyAny>) -> PyResult<Self> {
        let col_order: Vec<String> = table_cls.getattr("__pg_column_order__")?.extract()?;
        let cols_dict = table_cls.getattr("__pg_columns__")?;
        let variants_obj = table_cls.getattr("__pg_variants__")?;
        let variants_dict = variants_obj.cast::<PyDict>()?;
        let root_alloc = ClassSlotPlan::from_cls(py, table_cls);
        let mut expected_oids = Vec::with_capacity(col_order.len());
        for col_name in &col_order {
            let oid: u32 = cols_dict
                .get_item(col_name)?
                .getattr("rust_pg_type")?
                .getattr("oid")?
                .extract()?;
            expected_oids.push((col_name.clone(), oid));
        }
        let kind = if variants_dict.is_empty() {
            let mut slots = Vec::with_capacity(col_order.len());
            let mut has_any_post_process = false;
            for col_name in &col_order {
                let col_desc = cols_dict.get_item(col_name)?;
                let slot_str: String = col_desc.getattr("slot_name")?.extract()?;
                let post = ColPostProcess::from_col_desc(&col_desc)?;
                has_any_post_process |= post.is_active();
                slots.push((
                    SlotTarget::resolve(py, table_cls, &slot_str, root_alloc.allow_direct_descr),
                    post,
                ));
            }
            HydrateKind::Direct {
                slots,
                has_any_post_process,
            }
        } else {
            build_sti_kind(
                py,
                table_cls,
                root_alloc.allow_direct_descr,
                &col_order,
                &cols_dict,
                variants_dict,
            )?
        };
        Ok(Self {
            col_order_len: col_order.len(),
            variants_len: variants_dict.len(),
            root_alloc,
            expected_oids,
            kind,
        })
    }

    pub(super) fn col_order_len(&self) -> usize {
        self.col_order_len
    }

    pub(super) fn expected_oids(&self) -> &[(String, u32)] {
        &self.expected_oids
    }

    pub(super) fn check_column_oids(
        &self,
        columns: &[pgdorm_wire::ColumnMeta],
        col_offset: usize,
    ) -> PyResult<()> {
        for ((col_name, exp_oid), meta) in self.expected_oids().iter().zip(&columns[col_offset..]) {
            if !oids_compatible(*exp_oid, meta.pg_oid) {
                return Err(PyValueError::new_err(format!(
                    "Schema drift hydrating column {col_name:?} (wire column {:?}): expected PostgreSQL OID {exp_oid}, server returned OID {}",
                    meta.name, meta.pg_oid
                )));
            }
        }
        Ok(())
    }

    #[inline]
    pub(super) fn hydrate_row_at(
        &self,
        py: Python<'_>,
        row: &PgRow,
        col_offset: usize,
        xmin_col: Option<usize>,
        ctx: &RowHydrateCtx<'_>,
    ) -> PyResult<Py<PyAny>> {
        let xmin_holder: Option<Py<PyAny>> = match xmin_col {
            Some(idx) => Some(decode_row_col_to_py(py, row, idx, ctx.cache)?),
            None => None,
        };
        let xmin_ptr = xmin_holder.as_ref().map_or(ctx.none_ptr, Py::as_ptr);
        match &self.kind {
            HydrateKind::Direct {
                slots,
                has_any_post_process,
            } => {
                let inst =
                    self.root_alloc
                        .alloc_initialized(py, ctx.obj_new, ctx.zero_ptr, xmin_ptr)?;
                let inst_ptr = inst.as_ptr();
                if *has_any_post_process {
                    for (i, (slot, post)) in slots.iter().enumerate() {
                        let raw = decode_row_col_to_py(py, row, col_offset + i, ctx.cache)?;
                        let py_val = post.apply(py, raw)?;
                        slot.set_ptr(py, inst_ptr, py_val.as_ptr())?;
                    }
                } else {
                    for (i, (slot, _)) in slots.iter().enumerate() {
                        let py_val = decode_row_col_to_py(py, row, col_offset + i, ctx.cache)?;
                        slot.set_ptr(py, inst_ptr, py_val.as_ptr())?;
                    }
                }
                Ok(inst)
            }
            HydrateKind::PolymorphicSti {
                col_post,
                disc_idx,
                root_slots,
                variants,
            } => {
                let mut decoded = Vec::with_capacity(col_post.len());
                for (i, post) in col_post.iter().enumerate() {
                    let raw = decode_row_col_to_py(py, row, col_offset + i, ctx.cache)?;
                    decoded.push(post.apply(py, raw)?);
                }
                let disc_val = decoded[*disc_idx].bind(py);
                for v in variants {
                    if disc_val.eq(v.key.bind(py))? {
                        let inst =
                            v.alloc
                                .alloc_initialized(py, ctx.obj_new, ctx.zero_ptr, xmin_ptr)?;
                        let inst_ptr = inst.as_ptr();
                        for (slot, root_idx) in &v.slots {
                            slot.set_ptr(py, inst_ptr, decoded[*root_idx].as_ptr())?;
                        }
                        return Ok(inst);
                    }
                }
                let inst =
                    self.root_alloc
                        .alloc_initialized(py, ctx.obj_new, ctx.zero_ptr, xmin_ptr)?;
                let inst_ptr = inst.as_ptr();
                for (slot, py_val) in root_slots.iter().zip(decoded.iter()) {
                    slot.set_ptr(py, inst_ptr, py_val.as_ptr())?;
                }
                Ok(inst)
            }
        }
    }

    pub(super) fn hydrate_from_json_row(
        &self,
        py: Python<'_>,
        arr: &Bound<'_, PyList>,
        kinds: &[JsonColKind],
        ctx: &RowHydrateCtx<'_>,
    ) -> PyResult<Py<PyAny>> {
        let has_xmin = arr.len() == self.col_order_len + 1;
        if arr.len() != self.col_order_len && !has_xmin {
            return Err(PyValueError::new_err(format!(
                "JSONB column count mismatch hydrating table: got {}, expected {}",
                arr.len(),
                self.col_order_len
            )));
        }
        let xmin_holder = if has_xmin {
            decode_json_xmin(py, &arr.get_item(self.col_order_len)?)?
        } else {
            None
        };
        let xmin_ptr = xmin_holder.as_ref().map_or(ctx.none_ptr, Py::as_ptr);
        match &self.kind {
            HydrateKind::Direct {
                slots,
                has_any_post_process,
            } => {
                let inst =
                    self.root_alloc
                        .alloc_initialized(py, ctx.obj_new, ctx.zero_ptr, xmin_ptr)?;
                let inst_ptr = inst.as_ptr();
                for (i, ((slot, post), kind)) in slots.iter().zip(kinds.iter()).enumerate() {
                    let raw = arr.get_item(i)?;
                    let coerced = coerce_json_cell(py, &raw, kind, ctx.cache)?;
                    let py_val = if *has_any_post_process {
                        post.apply(py, coerced)?
                    } else {
                        coerced
                    };
                    slot.set_ptr(py, inst_ptr, py_val.as_ptr())?;
                }
                Ok(inst)
            }
            HydrateKind::PolymorphicSti {
                col_post,
                disc_idx,
                root_slots,
                variants,
            } => {
                let mut decoded = Vec::with_capacity(col_post.len());
                for (i, (post, kind)) in col_post.iter().zip(kinds.iter()).enumerate() {
                    let raw = arr.get_item(i)?;
                    let coerced = coerce_json_cell(py, &raw, kind, ctx.cache)?;
                    decoded.push(post.apply(py, coerced)?);
                }
                let disc_val = decoded[*disc_idx].bind(py);
                for v in variants {
                    if disc_val.eq(v.key.bind(py))? {
                        let inst =
                            v.alloc
                                .alloc_initialized(py, ctx.obj_new, ctx.zero_ptr, xmin_ptr)?;
                        let inst_ptr = inst.as_ptr();
                        for (slot, root_idx) in &v.slots {
                            slot.set_ptr(py, inst_ptr, decoded[*root_idx].as_ptr())?;
                        }
                        return Ok(inst);
                    }
                }
                let inst =
                    self.root_alloc
                        .alloc_initialized(py, ctx.obj_new, ctx.zero_ptr, xmin_ptr)?;
                let inst_ptr = inst.as_ptr();
                for (slot, py_val) in root_slots.iter().zip(decoded.iter()) {
                    slot.set_ptr(py, inst_ptr, py_val.as_ptr())?;
                }
                Ok(inst)
            }
        }
    }

    pub(super) fn hydrate_rows(
        &self,
        py: Python<'_>,
        res: &QueryResult,
    ) -> PyResult<Vec<Py<PyAny>>> {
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
            self.check_column_oids(&res.columns, 0)?;
        }
        let xmin_col = if has_xmin { Some(expected) } else { None };
        let zero_obj = 0u8.into_pyobject(py)?;
        let none_obj = py.None();
        let ctx = RowHydrateCtx {
            cache: py_types(py)?,
            obj_new: object_new_fn(py)?,
            zero_ptr: zero_obj.as_ptr(),
            none_ptr: none_obj.as_ptr(),
        };
        let mut out = Vec::with_capacity(res.rows.len());
        for row in &res.rows {
            out.push(self.hydrate_row_at(py, row, 0, xmin_col, &ctx)?);
        }
        Ok(out)
    }
}

fn decode_json_xmin(py: Python<'_>, raw: &Bound<'_, PyAny>) -> PyResult<Option<Py<PyAny>>> {
    if raw.is_none() {
        return Ok(None);
    }
    if let Ok(v) = raw.extract::<i64>() {
        return Ok(Some(PyInt::new(py, v).into_any().unbind()));
    }
    let s: String = raw.extract()?;
    let v: i64 = s
        .parse()
        .map_err(|_| PyValueError::new_err(format!("invalid xmin JSON value: {s:?}")))?;
    Ok(Some(PyInt::new(py, v).into_any().unbind()))
}

pub(super) fn get_or_build_plan<'py>(
    py: Python<'py>,
    table_cls: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, TableHydrationPlan>> {
    let plan_attr = HYDRATION_PLAN_ATTR
        .get_or_init(py, || {
            PyString::intern(py, "__pg_hydration_plan__").unbind()
        })
        .bind(py);
    let cur_cols_len = table_cls.getattr("__pg_column_order__")?.len()?;
    let cur_variants_len = table_cls.getattr("__pg_variants__")?.len()?;
    if let Ok(existing) = table_cls.getattr(plan_attr) {
        if let Ok(cached) = existing.cast::<TableHydrationPlan>() {
            let plan_ref = cached.borrow();
            if plan_ref.col_order_len == cur_cols_len
                && plan_ref.variants_len == cur_variants_len
                && plan_ref.root_alloc.cls.bind(py).is(table_cls)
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
