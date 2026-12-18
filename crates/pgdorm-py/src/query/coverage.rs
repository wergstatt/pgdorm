//! PyO3 bindings for structural SQL AST branch coverage (`RustBranchSpec`, `RustCoverageProbe`).

use std::collections::HashMap;
use std::sync::Arc;

use parking_lot::Mutex;
use pgdorm_compiler::{
    compile_coverage_probe_with_slots, finalize_probe_hits, BuiltinKind, CompiledQuery,
    CoverageProbe, ProbeSkipReason, QueryAst, SchemaNullability, SqlBranchSpec,
};
use pgdorm_ir::Value;
use pgdorm_wire::{ProbeSpec, WireProbeOutcome};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::query::PyCompiledQuery;

#[derive(FromPyObject)]
pub struct PyCoverageSchemaSpec {
    pub not_null_cols: Vec<(String, Vec<String>)>,
    #[pyo3(default)]
    pub range_cols: Vec<(String, Vec<String>)>,
    #[pyo3(default)]
    pub safe_functions: Vec<(String, String)>,
    #[pyo3(default)]
    pub strict: bool,
}

impl PyCoverageSchemaSpec {
    pub(crate) fn into_schema_nullability(self) -> PyResult<SchemaNullability> {
        let mut parsed_funcs = Vec::with_capacity(self.safe_functions.len());
        for (name, kind_str) in self.safe_functions {
            let kind = BuiltinKind::from_key(&kind_str).ok_or_else(|| {
                PyValueError::new_err(format!("unknown safe_functions kind: {kind_str}"))
            })?;
            parsed_funcs.push((name, kind));
        }
        Ok(SchemaNullability::from_not_null(self.not_null_cols)
            .with_range_cols(self.range_cols)
            .with_safe_functions(parsed_funcs)
            .with_strict(self.strict))
    }
}

#[pyclass(name = "RustBranchSpec", frozen, get_all)]
#[derive(Clone)]
pub struct PyBranchSpec {
    pub index: usize,
    pub decision_id: u32,
    pub branch_id: String,
    pub kind: String,
    pub outcome: String,
    pub sql_fragment: String,
    pub description: String,
    pub origin: Option<String>,
    pub rollup_key: Option<String>,
}

impl From<&SqlBranchSpec> for PyBranchSpec {
    fn from(spec: &SqlBranchSpec) -> Self {
        Self {
            index: spec.index,
            decision_id: spec.decision_id,
            branch_id: spec.branch_id.clone(),
            kind: spec.kind.as_str().to_owned(),
            outcome: spec.outcome.clone(),
            sql_fragment: spec.sql_fragment.clone(),
            description: spec.description.clone(),
            origin: spec.origin.clone(),
            rollup_key: spec.rollup_key.clone(),
        }
    }
}

type ProbeResultCell = Option<(Option<Vec<bool>>, Option<String>)>;

/// Shared runtime handle bridging `PyCompiledQuery` execution and `PyCoverageProbe::take_result`.
pub struct AttachedProbe {
    pub probe: CoverageProbe,
    outcome: Mutex<ProbeResultCell>,
}

impl AttachedProbe {
    pub(crate) fn new(probe: CoverageProbe) -> Self {
        Self {
            probe,
            outcome: Mutex::new(None),
        }
    }

    pub(crate) fn to_wire_probe(&self) -> Option<ProbeSpec> {
        self.probe.probe_query.as_ref().map(|pq| ProbeSpec {
            probe_query: pq.clone(),
            timing: self.probe.timing,
            needs_attempted_count: self.probe.needs_attempted_count,
            has_row_lock: self.probe.has_row_lock,
        })
    }

    pub(crate) fn record_outcome(
        &self,
        wire: WireProbeOutcome,
        rows_affected: impl Into<Option<u64>>,
    ) {
        let rows_affected = rows_affected.into();
        let cell = match wire {
            WireProbeOutcome::Hits {
                sql_hits,
                attempted_rows,
            } => {
                let hits =
                    finalize_probe_hits(&self.probe, &sql_hits, rows_affected, attempted_rows);
                (Some(hits), None)
            }
            WireProbeOutcome::Error(msg) => {
                let hits = if self.probe.result_derived.is_empty() || rows_affected.is_none() {
                    None
                } else {
                    Some(finalize_probe_hits(&self.probe, &[], rows_affected, None))
                };
                (hits, Some(msg))
            }
            WireProbeOutcome::Skipped => {
                let hits = finalize_probe_hits(&self.probe, &[], rows_affected, None);
                (Some(hits), None)
            }
        };
        *self.outcome.lock() = Some(cell);
    }
}

#[pyclass(name = "RustCoverageProbe", frozen)]
pub struct PyCoverageProbe {
    branches: Vec<PyBranchSpec>,
    unprobeable_reason: Option<String>,
    probe_sql: Option<String>,
    probe_timing: Option<String>,
    probe_compiled: Option<CompiledQuery>,
    attached: Option<Arc<AttachedProbe>>,
}

impl PyCoverageProbe {
    pub(crate) fn unprobeable(reason: String) -> Self {
        Self {
            branches: Vec::new(),
            unprobeable_reason: Some(reason),
            probe_sql: None,
            probe_timing: None,
            probe_compiled: None,
            attached: None,
        }
    }

    fn compile_probe(
        ast: Option<&QueryAst>,
        compiled: &CompiledQuery,
        schema: PyCoverageSchemaSpec,
    ) -> PyResult<Result<CoverageProbe, ProbeSkipReason>> {
        let schema_nn = schema.into_schema_nullability()?;
        let Some(ast) = ast else {
            return Ok(Err(ProbeSkipReason::NoAst));
        };
        let mut slots: HashMap<String, Value> = HashMap::new();
        for (slot_opt, val) in compiled.param_slots.iter().zip(compiled.params.iter()) {
            if let Some(name) = slot_opt {
                slots.insert(name.clone(), val.clone());
            }
        }
        Ok(compile_coverage_probe_with_slots(ast, &schema_nn, &slots))
    }

    pub(crate) fn from_compiled(
        ast: Option<&QueryAst>,
        compiled: &CompiledQuery,
        schema: PyCoverageSchemaSpec,
    ) -> PyResult<(Option<Arc<AttachedProbe>>, Self)> {
        match Self::compile_probe(ast, compiled, schema)? {
            Err(reason) => Ok((None, Self::unprobeable(reason.reason_string()))),
            Ok(probe) => {
                let branches: Vec<PyBranchSpec> =
                    probe.branches.iter().map(PyBranchSpec::from).collect();
                if branches.is_empty() {
                    return Ok((
                        None,
                        Self {
                            branches,
                            unprobeable_reason: None,
                            probe_sql: None,
                            probe_timing: None,
                            probe_compiled: None,
                            attached: None,
                        },
                    ));
                }
                let probe_sql = probe.probe_query.as_ref().map(|q| q.sql.clone());
                let probe_timing = Some(probe.timing.as_str().to_owned());
                let attached = Arc::new(AttachedProbe::new(probe));
                let handle = Self {
                    branches,
                    unprobeable_reason: None,
                    probe_sql,
                    probe_timing,
                    probe_compiled: None,
                    attached: Some(Arc::clone(&attached)),
                };
                Ok((Some(attached), handle))
            }
        }
    }

    pub(crate) fn inspect_compiled(
        ast: Option<&QueryAst>,
        compiled: &CompiledQuery,
        schema: PyCoverageSchemaSpec,
    ) -> PyResult<Self> {
        match Self::compile_probe(ast, compiled, schema)? {
            Err(reason) => Ok(Self::unprobeable(reason.reason_string())),
            Ok(probe) => {
                let branches: Vec<PyBranchSpec> =
                    probe.branches.iter().map(PyBranchSpec::from).collect();
                if branches.is_empty() {
                    return Ok(Self {
                        branches,
                        unprobeable_reason: None,
                        probe_sql: None,
                        probe_timing: None,
                        probe_compiled: None,
                        attached: None,
                    });
                }
                let probe_sql = probe.probe_query.as_ref().map(|q| q.sql.clone());
                let probe_timing = Some(probe.timing.as_str().to_owned());
                let probe_compiled = probe.probe_query;
                Ok(Self {
                    branches,
                    unprobeable_reason: None,
                    probe_sql,
                    probe_timing,
                    probe_compiled,
                    attached: None,
                })
            }
        }
    }
}

#[pymethods]
impl PyCoverageProbe {
    #[getter]
    fn branches(&self) -> Vec<PyBranchSpec> {
        self.branches.clone()
    }

    #[getter]
    fn unprobeable_reason(&self) -> Option<&str> {
        self.unprobeable_reason.as_deref()
    }

    #[getter]
    fn probe_sql(&self) -> Option<&str> {
        self.probe_sql.as_deref()
    }

    #[getter]
    fn probe_timing(&self) -> Option<&str> {
        self.probe_timing.as_deref()
    }

    fn probe_compiled(&self) -> Option<PyCompiledQuery> {
        self.probe_compiled
            .as_ref()
            .map(|q| PyCompiledQuery::from_compiled(q.clone()))
    }

    fn take_result(&self) -> (Option<Vec<bool>>, Option<String>) {
        self.attached
            .as_ref()
            .and_then(|a| a.outcome.lock().take())
            .unwrap_or((None, None))
    }
}
