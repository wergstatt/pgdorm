//! Single-pass PostgreSQL binary wire slice -> Python object decoders (`abi3`-compatible).

use std::ffi::{c_char, c_long};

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
use crate::hydrate::{extract_tp_alloc, resolve_descr_set};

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
fn vectorcall_two(
    py: Python<'_>,
    callable: *mut ffi::PyObject,
    arg0: *mut ffi::PyObject,
    arg1: *mut ffi::PyObject,
) -> PyResult<Py<PyAny>> {
    let args = [arg0, arg1];
    // SAFETY: `callable`, `arg0`, and `arg1` are valid Python pointers under `Python<'_>`; `res` is owned or null.
    unsafe {
        let res = ffi::PyObject_Vectorcall(callable, args.as_ptr(), 2, std::ptr::null_mut());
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
                return cache.pg_inf_pos(py);
            }
            if days == i32::MIN {
                return cache.pg_inf_neg(py);
            }
            let (y, m, d) = civil_from_pg_days(days);
            if !(1..=9999).contains(&y) {
                return Err(PyValueError::new_err(
                    "PostgreSQL DATE out of Python date range",
                ));
            }
            let y16 = y as u16;
            let raw = [(y16 >> 8) as u8, (y16 & 0xff) as u8, m, d];
            let b = py_bytes(py, &raw)?;
            vectorcall_one(py, cache.date_cls.as_ptr(), b.as_ptr())
        }
        oid::TIME => {
            let us = i64::from_be_bytes(fixed_bytes(slice, "time")?);
            if !(0..86_400_000_000).contains(&us) {
                return Err(PyValueError::new_err(
                    "PostgreSQL TIME out of Python time range (00:00:00..24:00:00)",
                ));
            }
            let secs = us / 1_000_000;
            let rem = (us % 1_000_000) as u32;
            let raw = [
                (secs / 3_600) as u8,
                ((secs % 3_600) / 60) as u8,
                (secs % 60) as u8,
                ((rem >> 16) & 0xff) as u8,
                ((rem >> 8) & 0xff) as u8,
                (rem & 0xff) as u8,
            ];
            let b = py_bytes(py, &raw)?;
            vectorcall_one(py, cache.time_cls.as_ptr(), b.as_ptr())
        }
        oid::TIMESTAMP | oid::TIMESTAMPTZ => {
            let pg_us = i64::from_be_bytes(fixed_bytes(slice, "timestamp")?);
            if pg_us == i64::MAX {
                return cache.pg_inf_pos(py);
            }
            if pg_us == i64::MIN {
                return cache.pg_inf_neg(py);
            }
            let (y, mo, d, h, mi, s, us) = civil_from_pg_micros(pg_us)
                .filter(|(y, ..)| (1..=9999).contains(y))
                .ok_or_else(|| {
                    PyValueError::new_err(
                        "PostgreSQL TIMESTAMP/TIMESTAMPTZ out-of-range value \
                         cannot be represented as Python datetime",
                    )
                })?;
            let y16 = y as u16;
            let raw = [
                (y16 >> 8) as u8,
                (y16 & 0xff) as u8,
                mo,
                d,
                h,
                mi,
                s,
                ((us >> 16) & 0xff) as u8,
                ((us >> 8) & 0xff) as u8,
                (us & 0xff) as u8,
            ];
            let b = py_bytes(py, &raw)?;
            if pg_oid == oid::TIMESTAMPTZ {
                vectorcall_two(
                    py,
                    cache.datetime_cls.as_ptr(),
                    b.as_ptr(),
                    cache.utc_tz.as_ptr(),
                )
            } else {
                vectorcall_one(py, cache.datetime_cls.as_ptr(), b.as_ptr())
            }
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
        oid::INT2 => Some(
            fixed_bytes::<2>(slice, "int2")
                .and_then(|a| py_int(py, i64::from(i16::from_be_bytes(a)))),
        ),
        oid::INT4 => Some(
            fixed_bytes::<4>(slice, "int4")
                .and_then(|a| py_int(py, i64::from(i32::from_be_bytes(a)))),
        ),
        oid::OID | oid::XID | oid::CID => Some(
            fixed_bytes::<4>(slice, "oid/xid")
                .and_then(|a| py_int(py, i64::from(u32::from_be_bytes(a)))),
        ),
        oid::OID8 | oid::XID8 => Some(
            fixed_bytes::<8>(slice, "oid8/xid8").and_then(|a| py_uint(py, u64::from_be_bytes(a))),
        ),
        oid::PG_LSN => Some(fixed_bytes::<8>(slice, "pg_lsn").and_then(|a| {
            let s = pgdorm_ir::value::format_pg_lsn(u64::from_be_bytes(a));
            py_str_from_bytes(py, s.as_bytes())
        })),
        oid::TID => Some(fixed_bytes::<6>(slice, "tid").and_then(|a| {
            let b = py_int(py, i64::from(u32::from_be_bytes([a[0], a[1], a[2], a[3]])))?;
            let o = py_int(py, i64::from(u16::from_be_bytes([a[4], a[5]])))?;
            Ok(PyTuple::new(py, [b, o])?.into_any().unbind())
        })),
        oid::INT8 => {
            Some(fixed_bytes::<8>(slice, "int8").and_then(|a| py_int(py, i64::from_be_bytes(a))))
        }
        oid::FLOAT4 => Some(
            fixed_bytes::<4>(slice, "float4")
                .and_then(|a| py_float(py, f64::from(f32::from_be_bytes(a)))),
        ),
        oid::FLOAT8 => Some(
            fixed_bytes::<8>(slice, "float8").and_then(|a| py_float(py, f64::from_be_bytes(a))),
        ),
        oid::TEXT | OID_NAME | oid::BPCHAR | oid::VARCHAR => Some(py_str_from_bytes(py, slice)),
        oid::BYTEA => Some(py_bytes(py, slice)),
        oid::UUID => {
            Some(fixed_bytes::<16>(slice, "uuid").and_then(|a| uuid_bytes_to_py(py, &a, cache)))
        }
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

/// Decode a raw PostgreSQL binary cell slice directly into a Python object.
#[inline]
pub(crate) fn decode_binary_slice_to_py(
    py: Python<'_>,
    slice: &[u8],
    pg_oid: u32,
    cache: &PyTypeCache,
) -> PyResult<Py<PyAny>> {
    if let Some(res) = decode_scalar_to_py(py, slice, pg_oid, cache) {
        return res;
    }
    let val = pgdorm_wire::codec::decode_value(slice, pg_oid).map_err(wire_err_to_py)?;
    value_to_py(py, val)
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
    py: Python<'_>,
    cls: &Bound<'_, PyAny>,
    attr: &str,
) -> Option<(Py<PyAny>, ffi::descrsetfunc)> {
    let name = PyString::intern(py, attr);
    let (descr, setter) = resolve_descr_set(cls, &name);
    Some((descr?, setter?))
}

fn uuid_fast_ctor(py: Python<'_>, cache: &PyTypeCache) -> Option<&'static UuidFastCtor> {
    UUID_FAST_CTOR
        .get_or_init(py, || {
            let cls = cache.uuid_cls.bind(py);
            let tp_alloc = extract_tp_alloc(cls)?;
            let (int_descr, int_set) = resolve_uuid_descr(py, cls, "int")?;
            let (is_safe_descr, is_safe_set) = resolve_uuid_descr(py, cls, "is_safe")?;
            let safe_unknown = py
                .import("uuid")
                .ok()?
                .getattr("SafeUUID")
                .ok()?
                .getattr("unknown")
                .ok()?
                .unbind();
            Some(UuidFastCtor {
                uuid_cls: cls.as_ptr() as *mut ffi::PyTypeObject,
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
