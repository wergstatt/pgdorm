//! PyO3 Rust hydration entrypoints (`QueryResult` -> `pg.Table`, flat/nested `.into()`, or tuples).

mod json_coerce;
mod nested;
mod nested_slots;
mod table;

use std::ffi::c_void;

use pgdorm_wire::QueryResult;
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyList, PyString, PyTuple};

use crate::convert::{py_types, PyTypeCache};
use crate::decode_py::decode_row_col_to_py;

static OBJECT_SETATTRO: PyOnceLock<usize> = PyOnceLock::new();

pub(super) struct RowHydrateCtx<'py> {
    pub(super) cache: &'static PyTypeCache,
    pub(super) obj_new: &'py Bound<'py, PyAny>,
    pub(super) zero_ptr: *mut ffi::PyObject,
    pub(super) none_ptr: *mut ffi::PyObject,
}

pub(super) fn with_hydrate_ctx<R>(
    py: Python<'_>,
    f: impl FnOnce(&RowHydrateCtx<'_>) -> PyResult<R>,
) -> PyResult<R> {
    let zero_obj = 0u8.into_pyobject(py)?;
    let none_obj = py.None();
    let ctx = RowHydrateCtx {
        cache: py_types(py)?,
        obj_new: table::object_new_fn(py)?,
        zero_ptr: zero_obj.as_ptr(),
        none_ptr: none_obj.as_ptr(),
    };
    f(&ctx)
}

fn hydrate_rows_list<'py>(
    py: Python<'py>,
    res: &QueryResult,
    hydrate_cls: Option<&Py<PyAny>>,
) -> PyResult<Bound<'py, PyList>> {
    let py_rows = if let Some(cls_obj) = hydrate_cls {
        let bound = cls_obj.bind(py);
        if bound.hasattr("__pg_nested_plan__")? {
            nested::hydrate_nested_model(py, bound, res)?
        } else if bound.hasattr("__pg_tuple_post__")? {
            hydrate_tuple_rows_with_post(py, bound, res)?
        } else if bound.hasattr("__pg_into_plan__")? {
            nested::hydrate_into_plan(py, bound, res)?
        } else if bound.hasattr("__pg_is_type_table__")?
            && bound.getattr("__pg_is_type_table__")?.is_truthy()?
        {
            let cache = py_types(py)?;
            let mut rows = Vec::with_capacity(res.rows.len());
            for row in &res.rows {
                let pk_val = decode_row_col_to_py(py, row, 0, cache)?;
                rows.push(bound.call1((pk_val,))?.unbind());
            }
            rows
        } else if bound.hasattr("__pg_column_order__")? {
            table::get_or_build_plan(py, bound)?
                .borrow()
                .hydrate_rows(py, res)?
        } else {
            nested::hydrate_into_model(py, bound, res)?
        }
    } else {
        let cache = py_types(py)?;
        let mut rows = Vec::with_capacity(res.rows.len());
        let ncols = res.columns.len();
        for row in &res.rows {
            let mut cols = Vec::with_capacity(ncols);
            for i in 0..ncols {
                cols.push(decode_row_col_to_py(py, row, i, cache)?);
            }
            rows.push(PyTuple::new(py, cols)?.into_any().unbind());
        }
        rows
    };
    PyList::new(py, py_rows)
}

pub fn hydrate_query_result_with_py(
    py: Python<'_>,
    res: QueryResult,
    hydrate_cls: Option<&Py<PyAny>>,
) -> PyResult<Py<PyAny>> {
    let rows_list = hydrate_rows_list(py, &res, hydrate_cls)?;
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

pub fn hydrate_query_rows(res: QueryResult, hydrate_cls: Option<Py<PyAny>>) -> PyResult<Py<PyAny>> {
    Python::attach(|py| {
        Ok(hydrate_rows_list(py, &res, hydrate_cls.as_ref())?
            .into_any()
            .unbind())
    })
}

pub fn hydrate_query_result(
    res: QueryResult,
    hydrate_cls: Option<Py<PyAny>>,
) -> PyResult<Py<PyAny>> {
    Python::attach(|py| hydrate_query_result_with_py(py, res, hydrate_cls.as_ref()))
}

fn hydrate_tuple_rows_with_post(
    py: Python<'_>,
    carrier: &Bound<'_, PyAny>,
    res: &QueryResult,
) -> PyResult<Vec<Py<PyAny>>> {
    let raw_posts = carrier.getattr("__pg_tuple_post__")?;
    let posts_tup = raw_posts.cast::<PyTuple>()?;
    let mut posts = Vec::with_capacity(posts_tup.len());
    for item in posts_tup.iter() {
        posts.push(ColPostProcess::from_opt_tuple(&item)?);
    }
    let cache = py_types(py)?;
    let ncols = res.columns.len();
    let mut rows = Vec::with_capacity(res.rows.len());
    for row in &res.rows {
        let mut cols = Vec::with_capacity(ncols);
        for i in 0..ncols {
            let raw = decode_row_col_to_py(py, row, i, cache)?;
            let val = match posts.get(i).and_then(Option::as_ref) {
                Some(post) => post.apply(py, raw)?,
                None => raw,
            };
            cols.push(val);
        }
        rows.push(PyTuple::new(py, cols)?.into_any().unbind());
    }
    Ok(rows)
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

/// Check whether `cls` is a heap/builtin `type` using `object`'s default `tp_setattro`
/// (i.e., does not override `__setattr__`).
pub(super) fn cls_uses_default_setattr(py: Python<'_>, cls: &Bound<'_, PyAny>) -> bool {
    let cls_ptr = cls.as_ptr();
    // SAFETY: `cls_ptr` is a valid borrowed Python object pointer held under `Python<'_>`.
    if unsafe { ffi::PyType_Check(cls_ptr) } == 0 {
        return false;
    }
    let obj_setattro = *OBJECT_SETATTRO.get_or_init(py, || {
        let Some(obj_cls) = py
            .import("builtins")
            .ok()
            .and_then(|m| m.getattr("object").ok())
        else {
            return 0;
        };
        // SAFETY: `builtins.object` is a CPython `type`.
        unsafe {
            ffi::PyType_GetSlot(
                obj_cls.as_ptr() as *mut ffi::PyTypeObject,
                ffi::Py_tp_setattro,
            ) as usize
        }
    });
    if obj_setattro == 0 {
        return false;
    }
    // SAFETY: `cls_ptr` passed `PyType_Check`.
    let cls_setattro = unsafe {
        ffi::PyType_GetSlot(cls_ptr as *mut ffi::PyTypeObject, ffi::Py_tp_setattro) as usize
    };
    cls_setattro == obj_setattro
}

/// Extract `tp_alloc` from a Python `type` object via `PyType_GetSlot` (`abi3`-safe).
pub(crate) fn extract_tp_alloc(cls: &Bound<'_, PyAny>) -> Option<ffi::allocfunc> {
    let cls_ptr = cls.as_ptr();
    // SAFETY: `cls_ptr` is a valid borrowed Python object pointer held under `Python<'_>`.
    if unsafe { ffi::PyType_Check(cls_ptr) } == 0 {
        return None;
    }
    // SAFETY: `cls_ptr` passed `PyType_Check`; `Py_tp_alloc` slot returns an `allocfunc` pointer.
    unsafe {
        let raw: *mut c_void =
            ffi::PyType_GetSlot(cls_ptr as *mut ffi::PyTypeObject, ffi::Py_tp_alloc);
        if raw.is_null() {
            None
        } else {
            Some(std::mem::transmute::<*mut c_void, ffi::allocfunc>(raw))
        }
    }
}

/// Cached C slot descriptor (`member_descriptor` + `tp_descr_set`) with interned-name fallback.
pub(super) struct SlotTarget {
    name: Py<PyString>,
    descr: Option<Py<PyAny>>,
    descr_set: Option<ffi::descrsetfunc>,
}

// SAFETY: `Py<PyAny>` and CPython `descrsetfunc` pointers are only accessed under `Python<'_>`.
unsafe impl Send for SlotTarget {}
// SAFETY: `SlotTarget` is immutable after construction and only dereferenced under `Python<'_>`.
unsafe impl Sync for SlotTarget {}

impl SlotTarget {
    pub(super) fn resolve(
        py: Python<'_>,
        cls: &Bound<'_, PyAny>,
        attr_name: &str,
        allow_direct_descr: bool,
    ) -> Self {
        let name = PyString::intern(py, attr_name);
        let (descr, descr_set) = if allow_direct_descr {
            resolve_descr_set(cls, &name)
        } else {
            (None, None)
        };
        Self {
            name: name.unbind(),
            descr,
            descr_set,
        }
    }

    /// Write `val_ptr` into the target slot on `inst_ptr` (borrows `val_ptr`; does not steal).
    #[inline]
    pub(super) fn set_ptr(
        &self,
        py: Python<'_>,
        inst_ptr: *mut ffi::PyObject,
        val_ptr: *mut ffi::PyObject,
    ) -> PyResult<()> {
        let rc = if let (Some(descr), Some(setter)) = (&self.descr, self.descr_set) {
            // SAFETY: `setter` is `descr`'s `tp_descr_set`; `inst_ptr` and `val_ptr` are valid under `Python<'_>`.
            unsafe { setter(descr.as_ptr(), inst_ptr, val_ptr) }
        } else {
            // SAFETY: `inst_ptr`, `self.name`, and `val_ptr` are valid Python object pointers under `Python<'_>`.
            unsafe { ffi::PyObject_SetAttr(inst_ptr, self.name.as_ptr(), val_ptr) }
        };
        if rc < 0 {
            return Err(PyErr::fetch(py));
        }
        Ok(())
    }
}

pub(crate) fn resolve_descr_set(
    cls: &Bound<'_, PyAny>,
    attr_name: &Bound<'_, PyString>,
) -> (Option<Py<PyAny>>, Option<ffi::descrsetfunc>) {
    let Ok(descr) = cls.getattr(attr_name) else {
        return (None, None);
    };
    // SAFETY: `descr` is a live Python object under `Python<'_>`; `Py_tp_descr_set` yields a `descrsetfunc`.
    unsafe {
        let descr_type = ffi::Py_TYPE(descr.as_ptr());
        if descr_type.is_null() {
            return (None, None);
        }
        let raw: *mut c_void = ffi::PyType_GetSlot(descr_type, ffi::Py_tp_descr_set);
        if raw.is_null() {
            return (None, None);
        }
        let setter = std::mem::transmute::<*mut c_void, ffi::descrsetfunc>(raw);
        (Some(descr.unbind()), Some(setter))
    }
}

/// Pre-resolved allocator and metadata slot descriptors for a concrete `pg.Table` class.
pub(super) struct ClassSlotPlan {
    pub(super) cls: Py<PyAny>,
    tp_alloc: Option<ffi::allocfunc>,
    omitted_slot: SlotTarget,
    xmin_slot: SlotTarget,
    pub(super) allow_direct_descr: bool,
}

// SAFETY: `ClassSlotPlan` holds `Py<PyAny>` and CPython `allocfunc` pointers used only under `Python<'_>`.
unsafe impl Send for ClassSlotPlan {}
// SAFETY: `ClassSlotPlan` is immutable after construction and only accessed under `Python<'_>`.
unsafe impl Sync for ClassSlotPlan {}

impl ClassSlotPlan {
    pub(super) fn from_cls(py: Python<'_>, cls: &Bound<'_, PyAny>) -> Self {
        let allow_direct_descr = cls_uses_default_setattr(py, cls);
        let tp_alloc = extract_tp_alloc(cls);
        let omitted_slot = SlotTarget::resolve(py, cls, "_pg_omitted_mask", allow_direct_descr);
        let xmin_slot = SlotTarget::resolve(py, cls, "_pg_xmin", allow_direct_descr);
        Self {
            cls: cls.clone().unbind(),
            tp_alloc,
            omitted_slot,
            xmin_slot,
            allow_direct_descr,
        }
    }

    /// Allocate a bare instance of `self.cls` and initialize `_pg_omitted_mask` and `_pg_xmin`.
    #[inline]
    pub(super) fn alloc_initialized(
        &self,
        py: Python<'_>,
        obj_new: &Bound<'_, PyAny>,
        zero_ptr: *mut ffi::PyObject,
        xmin_ptr: *mut ffi::PyObject,
    ) -> PyResult<Py<PyAny>> {
        let inst: Py<PyAny> = if let Some(alloc_fn) = self.tp_alloc {
            // SAFETY: `self.cls` is a verified `PyTypeObject` whose `tp_alloc` returns a new owned ref or null.
            let ptr = unsafe { alloc_fn(self.cls.as_ptr() as *mut ffi::PyTypeObject, 0) };
            // SAFETY: `ptr` is a newly allocated owned reference (or null with Python error set).
            unsafe { Bound::from_owned_ptr_or_err(py, ptr)? }.unbind()
        } else {
            obj_new.call1((self.cls.bind(py),))?.unbind()
        };
        let inst_ptr = inst.as_ptr();
        self.omitted_slot.set_ptr(py, inst_ptr, zero_ptr)?;
        self.xmin_slot.set_ptr(py, inst_ptr, xmin_ptr)?;
        Ok(inst)
    }
}

pub(super) struct ColPostProcess {
    enum_cls: Option<Py<PyAny>>,
    type_decorator: Option<Py<PyAny>>,
}

impl ColPostProcess {
    pub(super) fn from_col_desc(col_desc: &Bound<'_, PyAny>) -> PyResult<Self> {
        let opt = |attr: &str| -> PyResult<Option<Py<PyAny>>> {
            let v = col_desc.getattr(attr)?;
            Ok(if v.is_none() { None } else { Some(v.unbind()) })
        };
        Ok(Self {
            enum_cls: opt("enum_type")?,
            type_decorator: opt("type_decorator")?,
        })
    }

    pub(super) fn from_pair(enum_obj: &Bound<'_, PyAny>, dec_obj: &Bound<'_, PyAny>) -> Self {
        Self {
            enum_cls: (!enum_obj.is_none()).then(|| enum_obj.clone().unbind()),
            type_decorator: (!dec_obj.is_none()).then(|| dec_obj.clone().unbind()),
        }
    }

    pub(super) fn from_opt_tuple(obj: &Bound<'_, PyAny>) -> PyResult<Option<Self>> {
        if obj.is_none() {
            return Ok(None);
        }
        let tup = obj.cast::<PyTuple>()?;
        let post = Self::from_pair(&tup.get_item(0)?, &tup.get_item(1)?);
        Ok(post.is_active().then_some(post))
    }

    #[inline]
    pub(super) const fn is_active(&self) -> bool {
        self.enum_cls.is_some() || self.type_decorator.is_some()
    }

    #[inline]
    pub(super) fn apply(&self, py: Python<'_>, mut py_val: Py<PyAny>) -> PyResult<Py<PyAny>> {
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
        Ok(py_val)
    }
}
