//! Direct CPython `abi3` slot-descriptor cache and fast instance allocator for `pg.Table`.

use std::ffi::c_void;

use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::types::PyString;

/// Check whether `cls` is a heap/builtin `type` using `object`'s default `tp_setattro`
/// (i.e., does not override `__setattr__`).
pub(super) fn cls_uses_default_setattr(py: Python<'_>, cls: &Bound<'_, PyAny>) -> bool {
    unsafe {
        let cls_ptr = cls.as_ptr();
        if ffi::PyType_Check(cls_ptr) == 0 {
            return false;
        }
        let Ok(builtins) = py.import("builtins") else {
            return false;
        };
        let Ok(obj_cls) = builtins.getattr("object") else {
            return false;
        };
        let cls_setattro =
            ffi::PyType_GetSlot(cls_ptr as *mut ffi::PyTypeObject, ffi::Py_tp_setattro);
        let obj_setattro = ffi::PyType_GetSlot(
            obj_cls.as_ptr() as *mut ffi::PyTypeObject,
            ffi::Py_tp_setattro,
        );
        !cls_setattro.is_null() && cls_setattro == obj_setattro
    }
}

/// Extract `tp_alloc` from a Python `type` object via `PyType_GetSlot` (`abi3`-safe).
pub(super) fn extract_tp_alloc(cls: &Bound<'_, PyAny>) -> Option<ffi::allocfunc> {
    unsafe {
        let cls_ptr = cls.as_ptr();
        if ffi::PyType_Check(cls_ptr) == 0 {
            return None;
        }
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

// `Py<PyAny>` and function pointers are safe to share across threads when accessed with `Python<'_>`.
unsafe impl Send for SlotTarget {}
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
            unsafe { setter(descr.as_ptr(), inst_ptr, val_ptr) }
        } else {
            unsafe { ffi::PyObject_SetAttr(inst_ptr, self.name.as_ptr(), val_ptr) }
        };
        if rc < 0 {
            return Err(PyErr::fetch(py));
        }
        Ok(())
    }
}

pub(super) fn resolve_descr_set(
    cls: &Bound<'_, PyAny>,
    attr_name: &Bound<'_, PyString>,
) -> (Option<Py<PyAny>>, Option<ffi::descrsetfunc>) {
    let Ok(descr) = cls.getattr(attr_name) else {
        return (None, None);
    };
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

unsafe impl Send for ClassSlotPlan {}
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
            let ptr = unsafe { alloc_fn(self.cls.as_ptr() as *mut ffi::PyTypeObject, 0) };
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
    json_adapter: Option<Py<PyAny>>,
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
            json_adapter: opt("json_adapter")?,
        })
    }

    #[inline]
    pub(super) const fn is_active(&self) -> bool {
        self.enum_cls.is_some() || self.type_decorator.is_some() || self.json_adapter.is_some()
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
        if let Some(adapter) = &self.json_adapter {
            py_val = adapter
                .bind(py)
                .call_method1("validate_python", (py_val,))?
                .unbind();
        }
        Ok(py_val)
    }
}
