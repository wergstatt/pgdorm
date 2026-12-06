//! Flat and nested `.into(Model)` hydration for `QueryResult`.

use std::collections::HashSet;

use pgdorm_wire::QueryResult;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyDict, PyString, PyTuple};

use crate::convert::py_types;
use crate::decode_py::decode_row_col_to_py;

static TUPLE_VALIDATOR_HELPER: PyOnceLock<Py<PyAny>> = PyOnceLock::new();

fn tuple_validator_helper(py: Python<'_>) -> PyResult<&Py<PyAny>> {
    TUPLE_VALIDATOR_HELPER.get_or_try_init(py, || {
        let m = py.import("pgdorm.query._into")?;
        Ok(m.getattr("compile_pydantic_tuple_validator")?.unbind())
    })
}

fn pydantic_tuple_validate_fn(
    py: Python<'_>,
    cls: &Bound<'_, PyAny>,
    field_names: &[Py<PyString>],
) -> PyResult<Option<Py<PyAny>>> {
    if !cls.hasattr("__pydantic_core_schema__")? {
        return Ok(None);
    }
    let helper = tuple_validator_helper(py)?;
    let order = PyTuple::new(py, field_names.iter().map(|s| s.bind(py)))?;
    let validator = helper.bind(py).call1((cls, order))?;
    if validator.is_none() {
        return Ok(None);
    }
    Ok(Some(validator.getattr("validate_python")?.unbind()))
}

enum NestedFieldKind {
    Leaf(usize),
    Child(NestedNode),
}

struct NestedField {
    name: Py<PyString>,
    kind: NestedFieldKind,
}

struct NestedNode {
    cls: Py<PyAny>,
    tuple_validate: Option<Py<PyAny>>,
    model_validate: Option<Py<PyAny>>,
    nullable: bool,
    kw_only: bool,
    leaf_start: usize,
    leaf_end: usize,
    fields: Vec<NestedField>,
}

impl NestedNode {
    fn from_py(py: Python<'_>, obj: &Bound<'_, PyAny>) -> PyResult<Self> {
        let tup = obj.cast::<PyTuple>()?;
        let cls = tup.get_item(0)?;
        let nullable: bool = tup.get_item(1)?.extract()?;
        let kw_only: bool = tup.get_item(2)?.extract()?;
        let leaf_start: usize = tup.get_item(3)?.extract()?;
        let leaf_end: usize = tup.get_item(4)?.extract()?;
        let raw_fields = tup.get_item(5)?;
        let fields_tup = raw_fields.cast::<PyTuple>()?;

        let mut fields = Vec::with_capacity(fields_tup.len());
        let mut field_names = Vec::with_capacity(fields_tup.len());
        for item in fields_tup.iter() {
            let pair = item.cast::<PyTuple>()?;
            let name_str: String = pair.get_item(0)?.extract()?;
            let name = PyString::intern(py, &name_str).unbind();
            field_names.push(name.clone_ref(py));
            let target = pair.get_item(1)?;
            let kind = if let Ok(idx) = target.extract::<usize>() {
                NestedFieldKind::Leaf(idx)
            } else {
                NestedFieldKind::Child(Self::from_py(py, &target)?)
            };
            fields.push(NestedField { name, kind });
        }

        let tuple_validate = pydantic_tuple_validate_fn(py, &cls, &field_names)?;
        let model_validate = if tuple_validate.is_some() {
            None
        } else {
            cls.getattr("model_validate").ok().map(Bound::unbind)
        };

        Ok(Self {
            cls: cls.unbind(),
            tuple_validate,
            model_validate,
            nullable,
            kw_only,
            leaf_start,
            leaf_end,
            fields,
        })
    }

    fn hydrate(&self, py: Python<'_>, decoded: &[Py<PyAny>]) -> PyResult<Py<PyAny>> {
        if self.nullable
            && self.leaf_start < self.leaf_end
            && decoded[self.leaf_start..self.leaf_end]
                .iter()
                .all(|v| v.is_none(py))
        {
            return Ok(py.None());
        }

        if self.tuple_validate.is_none() && (self.model_validate.is_some() || self.kw_only) {
            let kwargs = PyDict::new(py);
            for field in &self.fields {
                let val = match &field.kind {
                    NestedFieldKind::Leaf(idx) => decoded[*idx].clone_ref(py),
                    NestedFieldKind::Child(child) => child.hydrate(py, decoded)?,
                };
                kwargs.set_item(field.name.bind(py), val)?;
            }
            let inst = if let Some(ref validate_fn) = self.model_validate {
                validate_fn.bind(py).call1((&kwargs,))?
            } else {
                self.cls.bind(py).call((), Some(&kwargs))?
            };
            return Ok(inst.unbind());
        }

        let mut args = Vec::with_capacity(self.fields.len());
        for field in &self.fields {
            let val = match &field.kind {
                NestedFieldKind::Leaf(idx) => decoded[*idx].clone_ref(py),
                NestedFieldKind::Child(child) => child.hydrate(py, decoded)?,
            };
            args.push(val);
        }
        let args_tup = PyTuple::new(py, args)?;
        if let Some(ref validate_fn) = self.tuple_validate {
            return Ok(validate_fn.bind(py).call1((args_tup,))?.unbind());
        }
        Ok(self.cls.bind(py).call1(args_tup)?.unbind())
    }
}

pub(super) fn hydrate_nested_model(
    py: Python<'_>,
    carrier: &Bound<'_, PyAny>,
    res: &QueryResult,
) -> PyResult<Vec<Py<PyAny>>> {
    let plan_obj = carrier.getattr("__pg_nested_plan__")?;
    let root = NestedNode::from_py(py, &plan_obj)?;
    let expected = root.leaf_end;
    if !res.rows.is_empty() && res.columns.len() != expected {
        return Err(PyValueError::new_err(format!(
            "Column count mismatch hydrating nested model: query returned {}, expected {}",
            res.columns.len(),
            expected
        )));
    }
    let cache = py_types(py)?;
    let mut out = Vec::with_capacity(res.rows.len());
    let mut decoded: Vec<Py<PyAny>> = Vec::with_capacity(expected);
    for row in &res.rows {
        decoded.clear();
        for i in 0..expected {
            decoded.push(decode_row_col_to_py(py, row, i, cache)?);
        }
        out.push(root.hydrate(py, &decoded)?);
    }
    Ok(out)
}

pub(super) fn hydrate_into_model(
    py: Python<'_>,
    model_cls: &Bound<'_, PyAny>,
    res: &QueryResult,
) -> PyResult<Vec<Py<PyAny>>> {
    let ncols = res.columns.len();
    let mut col_names: Vec<Py<PyString>> = Vec::with_capacity(ncols);
    let mut seen = HashSet::with_capacity(ncols);
    for col in res.columns.iter() {
        if !seen.insert(col.name.as_str()) {
            let cls_name = model_cls
                .getattr("__name__")
                .and_then(|n| n.extract::<String>())
                .unwrap_or_else(|_| "model".to_string());
            return Err(PyValueError::new_err(format!(
                "Duplicate column name {:?} when hydrating into {}; use .alias(...) to disambiguate",
                col.name, cls_name
            )));
        }
        col_names.push(PyString::intern(py, &col.name).unbind());
    }
    let cache = py_types(py)?;
    if let Some(validate_fn) = pydantic_tuple_validate_fn(py, model_cls, &col_names)? {
        let validate_bound = validate_fn.bind(py);
        let mut out = Vec::with_capacity(res.rows.len());
        for row in &res.rows {
            let mut vals = Vec::with_capacity(ncols);
            for i in 0..ncols {
                vals.push(decode_row_col_to_py(py, row, i, cache)?);
            }
            let tup = PyTuple::new(py, vals)?;
            out.push(validate_bound.call1((tup,))?.unbind());
        }
        return Ok(out);
    }
    let model_validate = model_cls.getattr("model_validate").ok();
    let mut out = Vec::with_capacity(res.rows.len());
    for row in &res.rows {
        let kwargs = PyDict::new(py);
        for (i, name) in col_names.iter().enumerate() {
            kwargs.set_item(name.bind(py), decode_row_col_to_py(py, row, i, cache)?)?;
        }
        let inst = if let Some(ref validate_fn) = model_validate {
            validate_fn.call1((&kwargs,))?
        } else {
            model_cls.call((), Some(&kwargs))?
        };
        out.push(inst.unbind());
    }
    Ok(out)
}
