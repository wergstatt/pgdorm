//! PyO3 bindings for structural SQL AST branch coverage (`RustBranchSpec`, `RustCoverageProbe`).

use std::collections::HashMap;
use std::sync::Arc;

use parking_lot::Mutex;
use pgdorm_compiler::{
    compile_coverage_probe_with_slots, finalize_probe_hits, CompiledQuery, CoverageProbe,
    ProbeSkipReason, QueryAst, SchemaNullability, SqlBranchSpec,
};
use pgdorm_ir::Value;
use pgdorm_wire::{ProbeSpec, WireProbeOutcome};
use pyo3::prelude::*;

#[derive(FromPyObject)]
pub struct PyCoverageSchemaSpec {
    pub not_null_cols: Vec<(String, Vec<String>)>,
    pub safe_funcs: Vec<String>,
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

    pub(crate) fn record_outcome(&self, wire: WireProbeOutcome, rows_affected: u64) {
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
                let hits = if self.probe.result_derived.is_empty() {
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
    attached: Option<Arc<AttachedProbe>>,
}

impl PyCoverageProbe {
    pub(crate) fn unprobeable(reason: String) -> Self {
        Self {
            branches: Vec::new(),
            unprobeable_reason: Some(reason),
            attached: None,
        }
    }

    pub(crate) fn from_compiled(
        ast: Option<&QueryAst>,
        compiled: &CompiledQuery,
        schema: PyCoverageSchemaSpec,
    ) -> (Option<Arc<AttachedProbe>>, Self) {
        let Some(ast) = ast else {
            return (
                None,
                Self::unprobeable(ProbeSkipReason::NoAst.reason_string()),
            );
        };
        let schema_nn = SchemaNullability::from_pairs(schema.not_null_cols, schema.safe_funcs);
        let mut slots: HashMap<String, Value> = HashMap::new();
        for (slot_opt, val) in compiled.param_slots.iter().zip(compiled.params.iter()) {
            if let Some(name) = slot_opt {
                slots.insert(name.clone(), val.clone());
            }
        }
        match compile_coverage_probe_with_slots(ast, &schema_nn, &slots) {
            Err(reason) => (None, Self::unprobeable(reason.reason_string())),
            Ok(probe) => {
                let branches: Vec<PyBranchSpec> =
                    probe.branches.iter().map(PyBranchSpec::from).collect();
                if branches.is_empty() {
                    return (
                        None,
                        Self {
                            branches,
                            unprobeable_reason: None,
                            attached: None,
                        },
                    );
                }
                let attached = Arc::new(AttachedProbe::new(probe));
                let handle = Self {
                    branches,
                    unprobeable_reason: None,
                    attached: Some(Arc::clone(&attached)),
                };
                (Some(attached), handle)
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
        self.attached
            .as_ref()
            .and_then(|a| a.probe.probe_query.as_ref().map(|q| q.sql.as_str()))
    }

    #[getter]
    fn probe_timing(&self) -> Option<&str> {
        self.attached.as_ref().map(|a| a.probe.timing.as_str())
    }

    fn take_result(&self) -> (Option<Vec<bool>>, Option<String>) {
        self.attached
            .as_ref()
            .and_then(|a| a.outcome.lock().take())
            .unwrap_or((None, None))
    }
}
