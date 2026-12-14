//! PyO3 bindings for the loopback PostgreSQL v3 SQL coverage proxy (`pgdorm-wirecov`).

use std::sync::Arc;

use pgdorm_wire::PgConfig;
use pgdorm_wirecov::{ProxyConfig, ProxyQuerySnapshot, ProxyStats, WireCoverageProxy};
use pyo3::prelude::*;

use crate::errors::wire_err_to_py;
use crate::query::coverage::{PyBranchSpec, PyCoverageSchemaSpec};
use crate::spawn_py_future;

#[derive(FromPyObject)]
pub struct PyProxyConfigSpec {
    pub upstream_dsn: String,
    #[pyo3(default = "127.0.0.1".to_owned())]
    pub listen_host: String,
    #[pyo3(default = 0)]
    pub listen_port: u16,
    #[pyo3(default = false)]
    pub include_pg_catalog: bool,
    #[pyo3(default = false)]
    pub capture_probe_sql: bool,
    #[pyo3(default)]
    pub schema_override: Option<PyCoverageSchemaSpec>,
}

#[pyclass(name = "RustProxyStats", frozen, get_all)]
pub struct PyProxyStats {
    pub connections_accepted: u64,
    pub connections_active: u64,
    pub queries_observed: u64,
    pub queries_probed: u64,
    pub queries_skipped: u64,
    pub ddl_statements_seen: u64,
    pub ddl_refreshes: u64,
    pub copy_out_unwrapped: u64,
    pub copy_in_passthrough: u64,
    pub excluded_catalog_queries: u64,
    pub probe_errors: u64,
}

impl From<ProxyStats> for PyProxyStats {
    fn from(s: ProxyStats) -> Self {
        Self {
            connections_accepted: s.connections_accepted,
            connections_active: s.connections_active,
            queries_observed: s.queries_observed,
            queries_probed: s.queries_probed,
            queries_skipped: s.queries_skipped,
            ddl_statements_seen: s.ddl_statements_seen,
            ddl_refreshes: s.ddl_refreshes,
            copy_out_unwrapped: s.copy_out_unwrapped,
            copy_in_passthrough: s.copy_in_passthrough,
            excluded_catalog_queries: s.excluded_catalog_queries,
            probe_errors: s.probe_errors,
        }
    }
}

#[pyclass(name = "RustProxyQuery", frozen, get_all)]
pub struct PyProxyQuery {
    pub shape_hash: u64,
    pub sql: String,
    pub op_tag: Option<String>,
    pub branches: Vec<PyBranchSpec>,
    pub hit_counts: Vec<u64>,
    pub executions: u64,
    pub unprobeable_reason: Option<String>,
    pub probe_errors: Vec<String>,
    pub probe_sql: Option<String>,
    pub probe_timing: Option<String>,
    pub sample_raw_sql: Option<String>,
}

impl From<ProxyQuerySnapshot> for PyProxyQuery {
    fn from(q: ProxyQuerySnapshot) -> Self {
        Self {
            shape_hash: q.shape_hash,
            sql: q.sql,
            op_tag: q.op_tag,
            branches: q.branches.iter().map(PyBranchSpec::from).collect(),
            hit_counts: q.hit_counts,
            executions: q.executions,
            unprobeable_reason: q.unprobeable_reason,
            probe_errors: q.probe_errors,
            probe_sql: q.probe_sql,
            probe_timing: q.probe_timing.map(|t| t.as_str().to_owned()),
            sample_raw_sql: q.sample_raw_sql,
        }
    }
}

#[pyclass(name = "RustWireCoverageProxy")]
pub struct PyWireCoverageProxy {
    listen_host: String,
    listen_port: u16,
    dsn: String,
    inner: Arc<WireCoverageProxy>,
}

#[pymethods]
impl PyWireCoverageProxy {
    #[staticmethod]
    fn start<'py>(py: Python<'py>, spec: PyProxyConfigSpec) -> PyResult<Bound<'py, PyAny>> {
        let upstream = PgConfig::from_dsn(&spec.upstream_dsn, None).map_err(wire_err_to_py)?;
        let config = ProxyConfig {
            upstream,
            upstream_dsn: spec.upstream_dsn,
            listen_host: spec.listen_host,
            listen_port: spec.listen_port,
            include_pg_catalog: spec.include_pg_catalog,
            capture_probe_sql: spec.capture_probe_sql,
            schema_override: spec
                .schema_override
                .map(PyCoverageSchemaSpec::into_schema_nullability),
        };
        spawn_py_future(py, async move {
            let proxy = WireCoverageProxy::start(config)
                .await
                .map_err(wire_err_to_py)?;
            let addr = proxy.listen_addr();
            let dsn = proxy.proxy_dsn().to_owned();
            Ok(PyWireCoverageProxy {
                listen_host: addr.ip().to_string(),
                listen_port: addr.port(),
                dsn,
                inner: Arc::new(proxy),
            })
        })
    }

    #[getter]
    fn listen_host(&self) -> &str {
        &self.listen_host
    }

    #[getter]
    const fn listen_port(&self) -> u16 {
        self.listen_port
    }

    #[getter]
    fn dsn(&self) -> &str {
        &self.dsn
    }

    fn snapshot(&self) -> Vec<PyProxyQuery> {
        self.inner
            .snapshot()
            .into_iter()
            .map(PyProxyQuery::from)
            .collect()
    }

    fn stats(&self) -> PyProxyStats {
        PyProxyStats::from(self.inner.stats())
    }

    fn reset(&self) {
        self.inner.reset();
    }

    fn refresh_catalog<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let inner = Arc::clone(&self.inner);
        spawn_py_future(py, async move {
            inner.refresh_catalog().await.map_err(wire_err_to_py)
        })
    }

    fn close<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let inner = Arc::clone(&self.inner);
        spawn_py_future(
            py,
            async move { inner.stop().await.map_err(wire_err_to_py) },
        )
    }
}
