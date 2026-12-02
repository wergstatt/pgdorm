//! Flat and nested `.into(Model)` hydration for `QueryResult`.

use std::collections::HashSet;

use pgdorm_wire::QueryResult;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString, PyTuple};

use crate::convert::value_to_py;
use crate::errors::wire_err_to_py;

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

        let model_validate = cls.getattr("model_validate").ok().map(Bound::unbind);
        let mut fields = Vec::with_capacity(fields_tup.len());
        for item in fields_tup.iter() {
            let pair = item.cast::<PyTuple>()?;
            let name_str: String = pair.get_item(0)?.extract()?;
            let name = PyString::intern(py, &name_str).unbind();
            let target = pair.get_item(1)?;
            let kind = if let Ok(idx) = target.extract::<usize>() {
                NestedFieldKind::Leaf(idx)
            } else {
                NestedFieldKind::Child(Self::from_py(py, &target)?)
            };
            fields.push(NestedField { name, kind });
        }

        Ok(Self {
            cls: cls.unbind(),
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

        if self.model_validate.is_some() || self.kw_only {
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
    let mut out = Vec::with_capacity(res.rows.len());
    let mut decoded: Vec<Py<PyAny>> = Vec::with_capacity(expected);
    for row in &res.rows {
        decoded.clear();
        for i in 0..expected {
            let val = row.decode_col(i).map_err(wire_err_to_py)?;
            decoded.push(value_to_py(py, val)?);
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
    let mut col_names: Vec<Bound<'_, PyString>> = Vec::with_capacity(ncols);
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
        col_names.push(PyString::intern(py, &col.name));
    }
    let model_validate = model_cls.getattr("model_validate").ok();
    let mut out = Vec::with_capacity(res.rows.len());
    for row in &res.rows {
        let kwargs = PyDict::new(py);
        for (i, name) in col_names.iter().enumerate() {
            let val = row.decode_col(i).map_err(wire_err_to_py)?;
            kwargs.set_item(name, value_to_py(py, val)?)?;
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
