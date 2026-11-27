//! PyO3 Arrow C Stream Interface (`__arrow_c_stream__` PyCapsule) zero-copy bridge.

use std::sync::{Arc, Mutex};

use arrow_array::ffi_stream::{FFI_ArrowArrayStream, RecordBatchStreamReader};
use arrow_array::{RecordBatch, RecordBatchIterator};
use arrow_schema::Schema;
use pyo3::exceptions::{PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyCapsule;

const ARROW_STREAM_CAPSULE_NAME: &std::ffi::CStr = c"arrow_array_stream";

#[pyclass(name = "ArrowStream")]
pub struct PyArrowStream {
    schema: Arc<Schema>,
    batches: Mutex<Option<Vec<RecordBatch>>>,
    num_rows: usize,
    num_batches: usize,
}

impl PyArrowStream {
    pub fn from_batches(schema: Arc<Schema>, batches: Vec<RecordBatch>) -> Self {
        let num_rows = batches.iter().map(RecordBatch::num_rows).sum();
        let num_batches = batches.len();
        Self {
            schema,
            batches: Mutex::new(Some(batches)),
            num_rows,
            num_batches,
        }
    }

    pub fn from_single_batch(batch: RecordBatch) -> Self {
        let schema = batch.schema();
        let batches = if batch.num_rows() == 0 {
            Vec::new()
        } else {
            vec![batch]
        };
        Self::from_batches(schema, batches)
    }
}

#[pymethods]
impl PyArrowStream {
    #[getter]
    fn num_rows(&self) -> usize {
        self.num_rows
    }

    #[getter]
    fn num_batches(&self) -> usize {
        self.num_batches
    }

    #[getter]
    fn column_names(&self) -> Vec<String> {
        self.schema
            .fields()
            .iter()
            .map(|f| f.name().clone())
            .collect()
    }

    #[pyo3(signature = (requested_schema=None))]
    fn __arrow_c_stream__<'py>(
        &self,
        py: Python<'py>,
        requested_schema: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<Bound<'py, PyCapsule>> {
        let _ = requested_schema;
        let batches = self
            .batches
            .lock()
            .map_err(|_| PyRuntimeError::new_err("ArrowStream lock poisoned"))?
            .take()
            .ok_or_else(|| PyValueError::new_err("ArrowStream has already been consumed"))?;

        let iter = RecordBatchIterator::new(batches.into_iter().map(Ok), Arc::clone(&self.schema));
        let ffi_stream = FFI_ArrowArrayStream::new(Box::new(iter));
        PyCapsule::new_with_value(py, ffi_stream, ARROW_STREAM_CAPSULE_NAME)
    }
}

/// Consume any Python object implementing `__arrow_c_stream__` (Polars, PyArrow, DuckDB, ArrowStream).
pub fn extract_arrow_batches(source: &Bound<'_, PyAny>) -> PyResult<Vec<RecordBatch>> {
    if !source.hasattr("__arrow_c_stream__")? {
        return Err(PyTypeError::new_err(
            "expected an Arrow-compatible object implementing `__arrow_c_stream__` (e.g. Polars DataFrame, PyArrow Table, or pgdorm.ArrowStream)",
        ));
    }
    let cap_obj = source.call_method0("__arrow_c_stream__")?;
    let capsule = cap_obj
        .cast::<PyCapsule>()
        .map_err(|_| PyTypeError::new_err("`__arrow_c_stream__()` did not return a PyCapsule"))?;

    let ptr = capsule
        .pointer_checked(Some(ARROW_STREAM_CAPSULE_NAME))
        .map_err(|e| PyValueError::new_err(format!("invalid arrow_array_stream PyCapsule: {e}")))?
        .as_ptr() as *mut FFI_ArrowArrayStream;

    // Move ownership of the FFI stream out of the capsule and leave an empty sentinel so the
    // capsule destructor never double-releases the underlying C stream.
    // SAFETY: `pointer_checked` verified the capsule name `"arrow_array_stream"`, which per the
    // Arrow C Stream Interface spec points to an initialized `FFI_ArrowArrayStream`.
    let ffi_stream = unsafe { std::ptr::replace(ptr, FFI_ArrowArrayStream::empty()) };

    let reader = RecordBatchStreamReader::try_new(ffi_stream)
        .map_err(|e| PyValueError::new_err(format!("failed to open Arrow C stream: {e}")))?;

    let mut batches = Vec::new();
    for batch_res in reader {
        let batch = batch_res
            .map_err(|e| PyValueError::new_err(format!("failed reading Arrow batch: {e}")))?;
        if batch.num_rows() > 0 {
            batches.push(batch);
        }
    }
    Ok(batches)
}
