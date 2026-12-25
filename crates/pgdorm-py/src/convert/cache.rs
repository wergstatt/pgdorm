//! Process-lifetime stdlib type cache plus `sys.modules`-validated caches for reloadable `pgdorm.*` modules.

use parking_lot::Mutex;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyModule, PyString};

struct ModuleSlot<T> {
    module: Py<PyAny>,
    value: T,
}

/// Cache for Python objects imported from a reloadable `pgdorm.*` module.
///
/// Validates cached objects against the live module pointer in `sys.modules` on every access so
/// workflows that unload/reload `pgdorm.*` (such as `coverage.py --cov=pgdorm.<submod>`) never
/// observe stale class or singleton references. Keeps a strong ref to the cached module so its
/// address cannot be reused by a reloaded module (no ABA), and drops replaced entries outside the
/// mutex to avoid re-entrant Python decref/finalizer deadlocks.
pub(crate) struct ReloadableModuleCache<T> {
    slot: Mutex<Option<ModuleSlot<T>>>,
}

impl<T> ReloadableModuleCache<T> {
    pub(crate) const fn new() -> Self {
        Self {
            slot: Mutex::new(None),
        }
    }

    pub(crate) fn get_or_refresh<R>(
        &self,
        py: Python<'_>,
        mod_name: &str,
        import_fn: impl FnOnce(Python<'_>) -> PyResult<Bound<'_, PyModule>>,
        extract: impl FnOnce(&Bound<'_, PyModule>) -> PyResult<T>,
        use_val: impl FnOnce(&T) -> R,
    ) -> PyResult<R> {
        let live_mod = match py_types(py)?.live_module(py, mod_name)? {
            Some(m) => m,
            None => import_fn(py)?,
        };
        self.get_or_refresh_live(live_mod, extract, use_val)
    }

    pub(crate) fn get_if_loaded<R>(
        &self,
        py: Python<'_>,
        mod_name: &str,
        extract: impl FnOnce(&Bound<'_, PyModule>) -> PyResult<T>,
        use_val: impl FnOnce(&T) -> R,
    ) -> PyResult<Option<R>> {
        let Some(live_mod) = py_types(py)?.live_module(py, mod_name)? else {
            return Ok(None);
        };
        self.get_or_refresh_live(live_mod, extract, use_val)
            .map(Some)
    }

    pub(crate) fn get_or_refresh_live<R>(
        &self,
        live_mod: Bound<'_, PyModule>,
        extract: impl FnOnce(&Bound<'_, PyModule>) -> PyResult<T>,
        use_val: impl FnOnce(&T) -> R,
    ) -> PyResult<R> {
        let live_ptr = live_mod.as_ptr();
        {
            let guard = self.slot.lock();
            if let Some(entry) = guard.as_ref() {
                if entry.module.as_ptr() == live_ptr {
                    return Ok(use_val(&entry.value));
                }
            }
        }
        // Cache miss or module reloaded: resolve outside the lock to prevent re-entrancy deadlocks.
        let value = extract(&live_mod)?;
        let result = use_val(&value);
        let old = self.slot.lock().replace(ModuleSlot {
            module: live_mod.into_any().unbind(),
            value,
        });
        drop(old);
        Ok(result)
    }
}

struct PgdormEnumsCache {
    pg_inf_pos: Py<PyAny>,
    pg_inf_neg: Py<PyAny>,
}

impl PgdormEnumsCache {
    fn match_obj(&self, obj: &Bound<'_, PyAny>) -> Option<bool> {
        let ptr = obj.as_ptr();
        if ptr == self.pg_inf_pos.as_ptr() {
            Some(true)
        } else if ptr == self.pg_inf_neg.as_ptr() {
            Some(false)
        } else {
            None
        }
    }
}

struct PgdormModelCache {
    range_cls: Py<PyAny>,
    interval_cls: Py<PyAny>,
    dump_json: Py<PyAny>,
    expr_base_cls: Py<PyAny>,
    query_build_error_cls: Py<PyAny>,
}

static PGDORM_ENUMS_CACHE: ReloadableModuleCache<PgdormEnumsCache> = ReloadableModuleCache::new();
static PGDORM_MODEL_CACHE: ReloadableModuleCache<PgdormModelCache> = ReloadableModuleCache::new();

fn extract_pgdorm_enums(module: &Bound<'_, PyModule>) -> PyResult<PgdormEnumsCache> {
    let pg_inf_cls = module.getattr("PgInfinity")?;
    Ok(PgdormEnumsCache {
        pg_inf_pos: pg_inf_cls.getattr("POSITIVE")?.unbind(),
        pg_inf_neg: pg_inf_cls.getattr("NEGATIVE")?.unbind(),
    })
}

fn extract_pgdorm_model(module: &Bound<'_, PyModule>) -> PyResult<PgdormModelCache> {
    Ok(PgdormModelCache {
        range_cls: module.getattr("Range")?.unbind(),
        interval_cls: module.getattr("Interval")?.unbind(),
        dump_json: module.getattr("dump_json")?.unbind(),
        expr_base_cls: module.getattr("ExprBase")?.unbind(),
        query_build_error_cls: module.getattr("QueryBuildError")?.unbind(),
    })
}

pub(crate) struct PyTypeCache {
    pub(crate) sys_mod: Py<PyModule>,
    pub(crate) str_cls: Py<PyAny>,
    pub(crate) int_cls: Py<PyAny>,
    pub(crate) bool_cls: Py<PyAny>,
    pub(crate) float_cls: Py<PyAny>,
    pub(crate) bytes_cls: Py<PyAny>,
    pub(crate) enum_cls: Py<PyAny>,
    pub(crate) uuid_cls: Py<PyAny>,
    pub(crate) decimal_cls: Py<PyAny>,
    pub(crate) datetime_cls: Py<PyAny>,
    pub(crate) date_cls: Py<PyAny>,
    pub(crate) time_cls: Py<PyAny>,
    pub(crate) timedelta_cls: Py<PyAny>,
    pub(crate) utc_tz: Py<PyAny>,
    pub(crate) pg_epoch_dt: Py<PyAny>,
    pub(crate) pg_epoch_naive_dt: Py<PyAny>,
    pub(crate) pg_epoch_date: Py<PyAny>,
    pub(crate) ip_address_fn: Py<PyAny>,
    pub(crate) ip_interface_fn: Py<PyAny>,
    pub(crate) ip_network_fn: Py<PyAny>,
    pub(crate) json_loads: Py<PyAny>,
    pub(crate) str_tzinfo: Py<PyString>,
    pub(crate) str_days: Py<PyString>,
    pub(crate) str_seconds: Py<PyString>,
    pub(crate) str_microseconds: Py<PyString>,
    pub(crate) str_astimezone: Py<PyString>,
    pub(crate) str_value: Py<PyString>,
    pub(crate) str_bytes: Py<PyString>,
}

impl PyTypeCache {
    pub(crate) fn live_module<'py>(
        &self,
        py: Python<'py>,
        mod_name: &str,
    ) -> PyResult<Option<Bound<'py, PyModule>>> {
        let modules = self
            .sys_mod
            .bind(py)
            .getattr("modules")?
            .cast_into::<PyDict>()?;
        Ok(modules
            .get_item(mod_name)?
            .and_then(|obj| obj.cast_into::<PyModule>().ok()))
    }

    pub(crate) fn pg_inf_pos(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        PGDORM_ENUMS_CACHE.get_or_refresh(
            py,
            "pgdorm.enums",
            |py| py.import("pgdorm.enums"),
            extract_pgdorm_enums,
            |v| v.pg_inf_pos.clone_ref(py),
        )
    }

    pub(crate) fn pg_inf_neg(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        PGDORM_ENUMS_CACHE.get_or_refresh(
            py,
            "pgdorm.enums",
            |py| py.import("pgdorm.enums"),
            extract_pgdorm_enums,
            |v| v.pg_inf_neg.clone_ref(py),
        )
    }

    pub(crate) fn match_pg_infinity(
        &self,
        py: Python<'_>,
        obj: &Bound<'_, PyAny>,
    ) -> PyResult<Option<bool>> {
        let live_opt = self.live_module(py, "pgdorm.enums")?;
        let Some(live_mod) = live_opt else {
            let guard = PGDORM_ENUMS_CACHE.slot.lock();
            return Ok(guard.as_ref().and_then(|e| e.value.match_obj(obj)));
        };
        PGDORM_ENUMS_CACHE.get_or_refresh_live(live_mod, extract_pgdorm_enums, |v| v.match_obj(obj))
    }

    pub(crate) fn range_cls(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        PGDORM_MODEL_CACHE.get_or_refresh(
            py,
            "pgdorm.model",
            |py| py.import("pgdorm.model"),
            extract_pgdorm_model,
            |v| v.range_cls.clone_ref(py),
        )
    }

    pub(crate) fn interval_cls(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        PGDORM_MODEL_CACHE.get_or_refresh(
            py,
            "pgdorm.model",
            |py| py.import("pgdorm.model"),
            extract_pgdorm_model,
            |v| v.interval_cls.clone_ref(py),
        )
    }

    pub(crate) fn make_pg_interval(
        &self,
        py: Python<'_>,
        months: i32,
        days: i32,
        microseconds: i64,
    ) -> PyResult<Py<PyAny>> {
        let kwargs = PyDict::new(py);
        kwargs.set_item("months", months)?;
        kwargs.set_item("days", days)?;
        kwargs.set_item("microseconds", microseconds)?;
        let iv_cls = self.interval_cls(py)?;
        Ok(iv_cls.bind(py).call((), Some(&kwargs))?.unbind())
    }

    pub(crate) fn dump_json(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        PGDORM_MODEL_CACHE.get_or_refresh(
            py,
            "pgdorm.model",
            |py| py.import("pgdorm.model"),
            extract_pgdorm_model,
            |v| v.dump_json.clone_ref(py),
        )
    }

    pub(crate) fn is_expr_base(&self, py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<bool> {
        let Some(cls) =
            PGDORM_MODEL_CACHE.get_if_loaded(py, "pgdorm.model", extract_pgdorm_model, |v| {
                v.expr_base_cls.clone_ref(py)
            })?
        else {
            return Ok(false);
        };
        obj.is_instance(cls.bind(py))
    }

    pub(crate) fn insert_many_expr_error(
        &self,
        py: Python<'_>,
        table: &str,
        col_name: &str,
    ) -> PyErr {
        let msg = format!(
            "insert_many({table}) cannot bind SQL Expr in column {col_name:?}: \
             insert_many binds parameter arrays via UNNEST; use pg.insert(...).values(...) \
             for single-row expressions or pipe.stage(...) + pg.merge(...) for bulk expressions"
        );
        match PGDORM_MODEL_CACHE.get_or_refresh(
            py,
            "pgdorm.model",
            |py| py.import("pgdorm.model"),
            extract_pgdorm_model,
            |v| v.query_build_error_cls.clone_ref(py),
        ) {
            Ok(cls) => match cls.bind(py).call1((msg.as_str(),)) {
                Ok(v) => PyErr::from_value(v),
                Err(e) => e,
            },
            Err(e) => e,
        }
    }
}

static PY_TYPE_CACHE: PyOnceLock<PyTypeCache> = PyOnceLock::new();

pub(crate) fn py_types(py: Python<'_>) -> PyResult<&'static PyTypeCache> {
    PY_TYPE_CACHE.get_or_try_init(py, || {
        let sys_mod = py.import("sys")?;
        let dt_mod = py.import("datetime")?;
        let datetime_cls_bound = dt_mod.getattr("datetime")?;
        let date_cls_bound = dt_mod.getattr("date")?;
        let utc_tz_bound = dt_mod.getattr("timezone")?.getattr("utc")?;
        let ip_mod = py.import("ipaddress")?;
        Ok(PyTypeCache {
            sys_mod: sys_mod.unbind(),
            str_cls: py.get_type::<PyString>().into_any().unbind(),
            int_cls: py.get_type::<PyInt>().into_any().unbind(),
            bool_cls: py.get_type::<PyBool>().into_any().unbind(),
            float_cls: py.get_type::<PyFloat>().into_any().unbind(),
            bytes_cls: py.get_type::<PyBytes>().into_any().unbind(),
            enum_cls: py.import("enum")?.getattr("Enum")?.unbind(),
            uuid_cls: py.import("uuid")?.getattr("UUID")?.unbind(),
            decimal_cls: py.import("decimal")?.getattr("Decimal")?.unbind(),
            pg_epoch_dt: datetime_cls_bound
                .call1((2000, 1, 1, 0, 0, 0, 0, &utc_tz_bound))?
                .unbind(),
            pg_epoch_naive_dt: datetime_cls_bound.call1((2000, 1, 1, 0, 0, 0, 0))?.unbind(),
            pg_epoch_date: date_cls_bound.call1((2000, 1, 1))?.unbind(),
            datetime_cls: datetime_cls_bound.unbind(),
            date_cls: date_cls_bound.unbind(),
            time_cls: dt_mod.getattr("time")?.unbind(),
            timedelta_cls: dt_mod.getattr("timedelta")?.unbind(),
            utc_tz: utc_tz_bound.unbind(),
            ip_address_fn: ip_mod.getattr("ip_address")?.unbind(),
            ip_interface_fn: ip_mod.getattr("ip_interface")?.unbind(),
            ip_network_fn: ip_mod.getattr("ip_network")?.unbind(),
            json_loads: py.import("json")?.getattr("loads")?.unbind(),
            str_tzinfo: PyString::intern(py, "tzinfo").unbind(),
            str_days: PyString::intern(py, "days").unbind(),
            str_seconds: PyString::intern(py, "seconds").unbind(),
            str_microseconds: PyString::intern(py, "microseconds").unbind(),
            str_astimezone: PyString::intern(py, "astimezone").unbind(),
            str_value: PyString::intern(py, "value").unbind(),
            str_bytes: PyString::intern(py, "bytes").unbind(),
        })
    })
}
