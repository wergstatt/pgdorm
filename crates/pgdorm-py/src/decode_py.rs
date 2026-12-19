//! Single-pass PostgreSQL binary wire slice -> Python object decoders (`abi3`-compatible).

use std::ffi::{c_char, c_long, c_void};

use pgdorm_ir::types::oid;
use pgdorm_ir::{civil_from_pg_days, civil_from_pg_micros};
use pgdorm_wire::{write_pg_numeric_ascii, write_pg_numeric_buf, PgRow};
use pyo3::exceptions::PyValueError;
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBytes, PyString, PyTuple};

use crate::convert::{value_to_py, PyTypeCache};
use crate::errors::wire_err_to_py;

#[inline]
pub(crate) unsafe fn owned_from_ptr(
    py: Python<'_>,
    ptr: *mut ffi::PyObject,
) -> PyResult<Py<PyAny>> {
    // SAFETY: Caller guarantees `ptr` is a newly owned Python reference (or null with error set).
    unsafe { Bound::from_owned_ptr_or_err(py, ptr).map(Bound::unbind) }
}

#[inline]
fn vectorcall_one(
    py: Python<'_>,
    callable: *mut ffi::PyObject,
    arg: *mut ffi::PyObject,
) -> PyResult<Py<PyAny>> {
    let args = [arg];
    // SAFETY: `callable` and `arg` are valid Python pointers under `Python<'_>`; `res` is owned or null.
    unsafe {
        let res = ffi::PyObject_Vectorcall(callable, args.as_ptr(), 1, std::ptr::null_mut());
        owned_from_ptr(py, res)
    }
}

#[inline]
fn py_str_from_bytes(py: Python<'_>, slice: &[u8]) -> PyResult<Py<PyAny>> {
    // SAFETY: `slice` is valid for `slice.len()` bytes; CPython returns an owned ref or null.
    unsafe {
        let ptr = ffi::PyUnicode_FromStringAndSize(
            slice.as_ptr() as *const c_char,
            slice.len() as ffi::Py_ssize_t,
        );
        owned_from_ptr(py, ptr)
    }
}

#[inline]
fn py_bool(py: Python<'_>, val: bool) -> PyResult<Py<PyAny>> {
    // SAFETY: `PyBool_FromLong` returns a new owned reference under `Python<'_>`.
    unsafe { owned_from_ptr(py, ffi::PyBool_FromLong(c_long::from(val))) }
}

#[inline]
fn py_int(py: Python<'_>, val: i64) -> PyResult<Py<PyAny>> {
    // SAFETY: `PyLong_FromLongLong` returns a new owned reference or null under `Python<'_>`.
    unsafe { owned_from_ptr(py, ffi::PyLong_FromLongLong(val)) }
}

#[inline]
fn py_uint(py: Python<'_>, val: u64) -> PyResult<Py<PyAny>> {
    // SAFETY: `PyLong_FromUnsignedLongLong` returns a new owned reference or null under `Python<'_>`.
    unsafe { owned_from_ptr(py, ffi::PyLong_FromUnsignedLongLong(val)) }
}

#[inline]
fn py_float(py: Python<'_>, val: f64) -> PyResult<Py<PyAny>> {
    // SAFETY: `PyFloat_FromDouble` returns a new owned reference or null under `Python<'_>`.
    unsafe { owned_from_ptr(py, ffi::PyFloat_FromDouble(val)) }
}

#[inline]
fn py_bytes(py: Python<'_>, slice: &[u8]) -> PyResult<Py<PyAny>> {
    // SAFETY: `slice` is valid for `slice.len()` bytes; `PyBytes_FromStringAndSize` returns an owned ref or null.
    unsafe {
        owned_from_ptr(
            py,
            ffi::PyBytes_FromStringAndSize(
                slice.as_ptr() as *const c_char,
                slice.len() as ffi::Py_ssize_t,
            ),
        )
    }
}

#[inline]
fn fixed_bytes<const N: usize>(slice: &[u8], label: &str) -> PyResult<[u8; N]> {
    slice
        .try_into()
        .map_err(|_| PyValueError::new_err(format!("invalid {label} length")))
}

fn decode_numeric_to_py(py: Python<'_>, slice: &[u8], cache: &PyTypeCache) -> PyResult<Py<PyAny>> {
    let mut stack = [0u8; 128];
    let py_str =
        if let Some(len) = write_pg_numeric_buf(slice, &mut stack).map_err(wire_err_to_py)? {
            py_str_from_bytes(py, &stack[..len])?
        } else {
            let mut heap = Vec::with_capacity(256);
            write_pg_numeric_ascii(slice, &mut heap).map_err(wire_err_to_py)?;
            py_str_from_bytes(py, &heap)?
        };
    vectorcall_one(py, cache.decimal_cls.as_ptr(), py_str.as_ptr())
}

fn vectorcall_datetime_like(
    py: Python<'_>,
    cls_ptr: *mut ffi::PyObject,
    int_args: &[i64],
    extra: Option<*mut ffi::PyObject>,
) -> PyResult<Py<PyAny>> {
    let mut owned: [Option<Py<PyAny>>; 7] = [None, None, None, None, None, None, None];
    let mut raw_ptrs: [*mut ffi::PyObject; 8] = [std::ptr::null_mut(); 8];
    for (i, &val) in int_args.iter().enumerate() {
        let obj = py_int(py, val)?;
        raw_ptrs[i] = obj.as_ptr();
        owned[i] = Some(obj);
    }
    let mut nargs = int_args.len();
    if let Some(tz_ptr) = extra {
        raw_ptrs[nargs] = tz_ptr;
        nargs += 1;
    }
    // SAFETY: `cls_ptr` and `raw_ptrs[..nargs]` are valid Python pointers kept alive by `owned`/`cache`.
    let res = unsafe {
        ffi::PyObject_Vectorcall(cls_ptr, raw_ptrs.as_ptr(), nargs, std::ptr::null_mut())
    };
    drop(owned);
    // SAFETY: `res` is a newly owned Python reference (or null with Python error set).
    unsafe { owned_from_ptr(py, res) }
}

fn decode_temporal_to_py(
    py: Python<'_>,
    slice: &[u8],
    pg_oid: u32,
    cache: &PyTypeCache,
) -> PyResult<Py<PyAny>> {
    match pg_oid {
        oid::DATE => {
            let days = i32::from_be_bytes(fixed_bytes(slice, "date")?);
            if days == i32::MAX {
                return Ok(cache.pg_inf_pos.clone_ref(py));
            }
            if days == i32::MIN {
                return Ok(cache.pg_inf_neg.clone_ref(py));
            }
            let (y, m, d) = civil_from_pg_days(days);
            if !(1..=9999).contains(&y) {
                return Err(PyValueError::new_err(
                    "PostgreSQL DATE out of Python date range",
                ));
            }
            vectorcall_datetime_like(
                py,
                cache.date_cls.as_ptr(),
                &[i64::from(y), i64::from(m), i64::from(d)],
                None,
            )
        }
        oid::TIME => {
            let us = i64::from_be_bytes(fixed_bytes(slice, "time")?);
            if !(0..86_400_000_000).contains(&us) {
                return Err(PyValueError::new_err(
                    "PostgreSQL TIME out of Python time range (00:00:00..24:00:00)",
                ));
            }
            let secs = us / 1_000_000;
            let rem = us % 1_000_000;
            vectorcall_datetime_like(
                py,
                cache.time_cls.as_ptr(),
                &[secs / 3_600, (secs % 3_600) / 60, secs % 60, rem],
                None,
            )
        }
        oid::TIMESTAMP | oid::TIMESTAMPTZ => {
            let pg_us = i64::from_be_bytes(fixed_bytes(slice, "timestamp")?);
            if pg_us == i64::MAX {
                return Ok(cache.pg_inf_pos.clone_ref(py));
            }
            if pg_us == i64::MIN {
                return Ok(cache.pg_inf_neg.clone_ref(py));
            }
            let (y, mo, d, h, mi, s, us) = civil_from_pg_micros(pg_us).ok_or_else(|| {
                PyValueError::new_err(
                    "PostgreSQL TIMESTAMP/TIMESTAMPTZ out-of-range value \
                     cannot be represented as Python datetime",
                )
            })?;
            let tz = (pg_oid == oid::TIMESTAMPTZ).then(|| cache.utc_tz.as_ptr());
            vectorcall_datetime_like(
                py,
                cache.datetime_cls.as_ptr(),
                &[
                    i64::from(y),
                    i64::from(mo),
                    i64::from(d),
                    i64::from(h),
                    i64::from(mi),
                    i64::from(s),
                    i64::from(us),
                ],
                tz,
            )
        }
        _ => unreachable!("non-temporal OID passed to decode_temporal_to_py"),
    }
}

const OID_NAME: u32 = 19;
const OID_VOID: u32 = 2278;

fn decode_scalar_to_py(
    py: Python<'_>,
    slice: &[u8],
    pg_oid: u32,
    cache: &PyTypeCache,
) -> Option<PyResult<Py<PyAny>>> {
    match pg_oid {
        oid::BOOL => Some(fixed_bytes::<1>(slice, "bool").and_then(|[b]| py_bool(py, b != 0))),
        OID_VOID => Some(Ok(py.None())),
        oid::INT2 => {
            Some(fixed_bytes::<2>(slice, "int2").and_then(|a| py_int(py, i64::from(i16::from_be_bytes(a)))))
        }
        oid::INT4 => {
            Some(fixed_bytes::<4>(slice, "int4").and_then(|a| py_int(py, i64::from(i32::from_be_bytes(a)))))
        }
        oid::OID | oid::XID | oid::CID => {
            Some(fixed_bytes::<4>(slice, "oid/xid").and_then(|a| py_int(py, i64::from(u32::from_be_bytes(a)))))
        }
        oid::OID8 | oid::XID8 => {
            Some(fixed_bytes::<8>(slice, "oid8/xid8").and_then(|a| py_uint(py, u64::from_be_bytes(a))))
        }
        oid::PG_LSN => Some(fixed_bytes::<8>(slice, "pg_lsn").and_then(|a| {
            let s = pgdorm_ir::value::format_pg_lsn(u64::from_be_bytes(a));
            py_str_from_bytes(py, s.as_bytes())
        })),
        oid::TID => Some(fixed_bytes::<6>(slice, "tid").and_then(|a| {
            let b = py_int(py, i64::from(u32::from_be_bytes([a[0], a[1], a[2], a[3]])))?;
            let o = py_int(py, i64::from(u16::from_be_bytes([a[4], a[5]])))?;
            Ok(PyTuple::new(py, [b, o])?.into_any().unbind())
        })),
        oid::INT8 => Some(fixed_bytes::<8>(slice, "int8").and_then(|a| py_int(py, i64::from_be_bytes(a)))),
        oid::FLOAT4 => {
            Some(fixed_bytes::<4>(slice, "float4").and_then(|a| py_float(py, f64::from(f32::from_be_bytes(a)))))
        }
        oid::FLOAT8 => {
            Some(fixed_bytes::<8>(slice, "float8").and_then(|a| py_float(py, f64::from_be_bytes(a))))
        }
        oid::TEXT | OID_NAME | oid::BPCHAR | oid::VARCHAR => {
            Some(py_str_from_bytes(py, slice))
        }
        oid::BYTEA => Some(py_bytes(py, slice)),
        oid::UUID => Some(
            fixed_bytes::<16>(slice, "uuid").and_then(|a| uuid_bytes_to_py(py, &a, cache)),
        ),
        oid::NUMERIC => Some(decode_numeric_to_py(py, slice, cache)),
        oid::DATE | oid::TIME | oid::TIMESTAMP | oid::TIMESTAMPTZ => {
            Some(decode_temporal_to_py(py, slice, pg_oid, cache))
        }
        oid::JSON => Some(
            py_str_from_bytes(py, slice)
                .and_then(|s| vectorcall_one(py, cache.json_loads.as_ptr(), s.as_ptr())),
        ),
        oid::JSONB => {
            if slice.is_empty() || slice[0] != 1 {
                return Some(Err(PyValueError::new_err(
                    "unsupported JSONB binary version",
                )));
            }
            Some(
                py_str_from_bytes(py, &slice[1..])
                    .and_then(|s| vectorcall_one(py, cache.json_loads.as_ptr(), s.as_ptr())),
            )
        }
        _ => None,
    }
}

/// Decode column `idx` of `row` directly from raw PostgreSQL wire bytes into a Python object.
#[inline]
pub fn decode_row_col_to_py(
    py: Python<'_>,
    row: &PgRow,
    idx: usize,
    cache: &PyTypeCache,
) -> PyResult<Py<PyAny>> {
    match row.raw_col_with_format(idx).map_err(wire_err_to_py)? {
        None => Ok(py.None()),
        Some(col) => {
            if col.format == 0 {
                let s = std::str::from_utf8(col.bytes)
                    .map_err(|e| PyValueError::new_err(format!("invalid UTF-8 text col: {e}")))?;
                return Ok(PyString::new(py, s).into_any().unbind());
            }
            if let Some(res) = decode_scalar_to_py(py, col.bytes, col.pg_oid, cache) {
                return res;
            }
            let val = row.decode_col(idx).map_err(wire_err_to_py)?;
            value_to_py(py, val)
        }
    }
}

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
