//! Fast `abi3` constructor for Python `uuid.UUID` instances bypassing `UUID.__init__`.

use std::ffi::c_void;

use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::PyBytes;

use crate::convert::PyTypeCache;
use crate::decode_py::owned_from_ptr;

struct UuidFastCtor {
    uuid_cls: *mut ffi::PyTypeObject,
    tp_alloc: ffi::allocfunc,
    int_descr: Py<PyAny>,
    int_set: ffi::descrsetfunc,
    is_safe_descr: Py<PyAny>,
    is_safe_set: ffi::descrsetfunc,
    safe_unknown: Py<PyAny>,
}

// SAFETY: `Py<PyAny>` and CPython slot pointers are only dereferenced under `Python<'_>`.
unsafe impl Send for UuidFastCtor {}
// SAFETY: `UuidFastCtor` is immutable after `PyOnceLock` initialization and only used under `Python<'_>`.
unsafe impl Sync for UuidFastCtor {}

static UUID_FAST_CTOR: PyOnceLock<Option<UuidFastCtor>> = PyOnceLock::new();

fn resolve_uuid_descr(
    cls: &Bound<'_, PyAny>,
    attr: &str,
) -> Option<(Py<PyAny>, ffi::descrsetfunc)> {
    let descr = cls.getattr(attr).ok()?;
    // SAFETY: `descr` is a live Python object under `Python<'_>`; `Py_tp_descr_set` yields a `descrsetfunc`.
    unsafe {
        let dtype = ffi::Py_TYPE(descr.as_ptr());
        if dtype.is_null() {
            return None;
        }
        let raw: *mut c_void = ffi::PyType_GetSlot(dtype, ffi::Py_tp_descr_set);
        if raw.is_null() {
            return None;
        }
        Some((
            descr.unbind(),
            std::mem::transmute::<*mut c_void, ffi::descrsetfunc>(raw),
        ))
    }
}

fn uuid_fast_ctor(py: Python<'_>, cache: &PyTypeCache) -> Option<&'static UuidFastCtor> {
    UUID_FAST_CTOR
        .get_or_init(py, || {
            let cls = cache.uuid_cls.bind(py);
            let cls_ptr = cls.as_ptr();
            // SAFETY: `cls_ptr` is a valid borrowed Python object pointer under `Python<'_>`.
            if unsafe { ffi::PyType_Check(cls_ptr) } == 0 {
                return None;
            }
            // SAFETY: `cls_ptr` passed `PyType_Check`; `Py_tp_alloc` yields an `allocfunc` pointer.
            let raw_alloc: *mut c_void =
                unsafe { ffi::PyType_GetSlot(cls_ptr as *mut ffi::PyTypeObject, ffi::Py_tp_alloc) };
            if raw_alloc.is_null() {
                return None;
            }
            // SAFETY: `raw_alloc` is a non-null `Py_tp_alloc` slot function pointer.
            let tp_alloc = unsafe { std::mem::transmute::<*mut c_void, ffi::allocfunc>(raw_alloc) };
            let (int_descr, int_set) = resolve_uuid_descr(cls, "int")?;
            let (is_safe_descr, is_safe_set) = resolve_uuid_descr(cls, "is_safe")?;
            let safe_unknown = py
                .import("uuid")
                .ok()?
                .getattr("SafeUUID")
                .ok()?
                .getattr("unknown")
                .ok()?
                .unbind();
            Some(UuidFastCtor {
                uuid_cls: cls_ptr as *mut ffi::PyTypeObject,
                tp_alloc,
                int_descr,
                int_set,
                is_safe_descr,
                is_safe_set,
                safe_unknown,
            })
        })
        .as_ref()
}

/// Construct a `uuid.UUID` directly from 16 big-endian bytes without calling Python `UUID.__init__`.
pub fn uuid_bytes_to_py(
    py: Python<'_>,
    bytes: &[u8; 16],
    cache: &PyTypeCache,
) -> PyResult<Py<PyAny>> {
    if let Some(ctor) = uuid_fast_ctor(py, cache) {
        let int_obj = u128::from_be_bytes(*bytes).into_pyobject(py)?;
        // SAFETY: `ctor` caches verified `uuid.UUID` `tp_alloc` and slot setters valid for interpreter lifetime.
        unsafe {
            let inst = owned_from_ptr(py, (ctor.tp_alloc)(ctor.uuid_cls, 0))?;
            let inst_ptr = inst.as_ptr();
            if (ctor.int_set)(ctor.int_descr.as_ptr(), inst_ptr, int_obj.as_ptr()) < 0
                || (ctor.is_safe_set)(
                    ctor.is_safe_descr.as_ptr(),
                    inst_ptr,
                    ctor.safe_unknown.as_ptr(),
                ) < 0
            {
                return Err(PyErr::fetch(py));
            }
            return Ok(inst);
        }
    }
    Ok(cache
        .uuid_cls
        .bind(py)
        .call1((py.None(), PyBytes::new(py, bytes)))?
        .unbind())
}
