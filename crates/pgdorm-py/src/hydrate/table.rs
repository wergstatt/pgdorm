//! Direct PyO3 Rust slot hydration for `pg.Table` models (direct + STI polymorphic).

use pgdorm_wire::{PgRow, QueryResult};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyDict, PyString};

use crate::convert::value_to_py;
use crate::errors::wire_err_to_py;

static OBJECT_NEW: PyOnceLock<Py<PyAny>> = PyOnceLock::new();
static OMITTED_MASK_ATTR: PyOnceLock<Py<PyString>> = PyOnceLock::new();
static XMIN_ATTR: PyOnceLock<Py<PyString>> = PyOnceLock::new();
static HYDRATION_PLAN_ATTR: PyOnceLock<Py<PyString>> = PyOnceLock::new();

fn intern_attr<'a, 'py>(
    py: Python<'py>,
    slot: &'a PyOnceLock<Py<PyString>>,
    name: &str,
) -> &'a Bound<'py, PyString> {
    slot.get_or_init(py, || PyString::intern(py, name).unbind())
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
    slots: Vec<(Py<PyString>, usize)>,
}

enum HydrateKind {
    Direct {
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
    expected_oids: Vec<(String, u32)>,
    kind: HydrateKind,
}

fn oids_compatible(expected: u32, actual: u32) -> bool {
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
            v_slots.push((PyString::intern(py, &slot_str).unbind(), root_idx));
        }
        variants.push(VariantTarget {
            key: v_key.unbind(),
            cls: v_cls.unbind(),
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

impl TableHydrationPlan {
    fn from_table_cls(py: Python<'_>, table_cls: &Bound<'_, PyAny>) -> PyResult<Self> {
        let col_order: Vec<String> = table_cls.getattr("__pg_column_order__")?.extract()?;
        let cols_dict = table_cls.getattr("__pg_columns__")?;
        let variants_obj = table_cls.getattr("__pg_variants__")?;
        let variants_dict = variants_obj.cast::<PyDict>()?;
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
            for col_name in &col_order {
                let col_desc = cols_dict.get_item(col_name)?;
                let slot_str: String = col_desc.getattr("slot_name")?.extract()?;
                slots.push((
                    PyString::intern(py, &slot_str).unbind(),
                    ColPostProcess::from_col_desc(&col_desc)?,
                ));
            }
            HydrateKind::Direct { slots }
        } else {
            build_sti_kind(py, table_cls, &col_order, &cols_dict, variants_dict)?
        };
        Ok(Self {
            col_order_len: col_order.len(),
            variants_len: variants_dict.len(),
            table_cls: table_cls.clone().unbind(),
            expected_oids,
            kind,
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
        let omitted_attr = intern_attr(py, &OMITTED_MASK_ATTR, "_pg_omitted_mask");
        let xmin_a = intern_attr(py, &XMIN_ATTR, "_pg_xmin");
        let xmin_val: Py<PyAny> = match xmin_col {
            Some(idx) => value_to_py(py, row.decode_col(idx).map_err(wire_err_to_py)?)?,
            None => py.None(),
        };
        match &self.kind {
            HydrateKind::Direct { slots } => {
                let inst = obj_new.call1((self.table_cls.bind(py),))?;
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
                let mut decoded = Vec::with_capacity(col_post.len());
                for (i, post) in col_post.iter().enumerate() {
                    let val = row.decode_col(col_offset + i).map_err(wire_err_to_py)?;
                    decoded.push(post.apply(py, value_to_py(py, val)?)?);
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
                let inst = obj_new.call1((self.table_cls.bind(py),))?;
                inst.setattr(omitted_attr, 0u8)?;
                inst.setattr(xmin_a, xmin_val.bind(py))?;
                for (slot_name, py_val) in root_slots.iter().zip(decoded.iter()) {
                    inst.setattr(slot_name.bind(py), py_val.bind(py))?;
                }
                Ok(inst.unbind())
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
            for ((col_name, exp_oid), meta) in self.expected_oids.iter().zip(res.columns.iter()) {
                if !oids_compatible(*exp_oid, meta.pg_oid) {
                    return Err(PyValueError::new_err(format!(
                        "Schema drift hydrating column {col_name:?} (wire column {:?}): expected PostgreSQL OID {exp_oid}, server returned OID {}",
                        meta.name, meta.pg_oid
                    )));
                }
            }
        }
        let xmin_col = if has_xmin { Some(expected) } else { None };
        let mut out = Vec::with_capacity(res.rows.len());
        for row in &res.rows {
            out.push(self.hydrate_row_at(py, row, 0, xmin_col)?);
        }
        Ok(out)
    }
}

pub(super) fn get_or_build_plan<'py>(
    py: Python<'py>,
    table_cls: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, TableHydrationPlan>> {
    let plan_attr = intern_attr(py, &HYDRATION_PLAN_ATTR, "__pg_hydration_plan__");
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
