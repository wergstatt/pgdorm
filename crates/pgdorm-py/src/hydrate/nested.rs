//! Flat and nested `.into(Model)` hydration for `QueryResult`.

use std::collections::HashSet;

use pgdorm_wire::{ColumnMeta, PgRow, QueryResult};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyDict, PyString, PyTuple};

use crate::convert::py_types;
use crate::decode_py::decode_row_col_to_py;
use crate::hydrate::table::{
    get_or_build_plan, object_new_fn, oids_compatible, RowHydrateCtx, TableHydrationPlan,
};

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
    if !cls.hasattr("model_validate")? || !cls.hasattr("model_fields")? {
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
    Table {
        plan: Py<TableHydrationPlan>,
        cls_name: String,
        nullable: bool,
        col_offset: usize,
        col_end: usize,
    },
    TypeTable {
        cls: Py<PyAny>,
        cls_name: String,
        nullable: bool,
        col_offset: usize,
        col_end: usize,
    },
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

fn all_cells_null(row: &PgRow, start: usize, end: usize) -> PyResult<bool> {
    for idx in start..end {
        let raw = row
            .raw_col(idx)
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        if raw.is_some() {
            return Ok(false);
        }
    }
    Ok(true)
}

fn parse_table_field(py: Python<'_>, tup: &Bound<'_, PyTuple>) -> PyResult<NestedFieldKind> {
    let table_cls = tup.get_item(0)?;
    let nullable: bool = tup.get_item(1)?.extract()?;
    let col_offset: usize = tup.get_item(2)?.extract()?;
    let col_end: usize = tup.get_item(3)?.extract()?;
    let cls_name: String = table_cls.getattr("__name__")?.extract()?;
    let is_type_table = table_cls.hasattr("__pg_is_type_table__")?
        && table_cls.getattr("__pg_is_type_table__")?.is_truthy()?;
    if is_type_table {
        Ok(NestedFieldKind::TypeTable {
            cls: table_cls.unbind(),
            cls_name,
            nullable,
            col_offset,
            col_end,
        })
    } else {
        let plan = get_or_build_plan(py, &table_cls)?.unbind();
        Ok(NestedFieldKind::Table {
            plan,
            cls_name,
            nullable,
            col_offset,
            col_end,
        })
    }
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
                let sub_tup = target.cast::<PyTuple>()?;
                if sub_tup.len() == 4 {
                    parse_table_field(py, sub_tup)?
                } else {
                    NestedFieldKind::Child(Self::from_py(py, &target)?)
                }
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

    fn check_oids(&self, py: Python<'_>, columns: &[ColumnMeta]) -> PyResult<()> {
        for field in &self.fields {
            match &field.kind {
                NestedFieldKind::Leaf(_) => {}
                NestedFieldKind::Table {
                    plan, col_offset, ..
                } => {
                    plan.bind(py)
                        .borrow()
                        .check_column_oids(columns, *col_offset)?;
                }
                NestedFieldKind::TypeTable {
                    cls_name,
                    col_offset,
                    ..
                } => {
                    let meta = &columns[*col_offset];
                    if !oids_compatible(23, meta.pg_oid) {
                        return Err(PyValueError::new_err(format!(
                            "Schema drift hydrating TypeTable {cls_name} (wire column {:?}): expected PostgreSQL OID 23, server returned OID {}",
                            meta.name, meta.pg_oid
                        )));
                    }
                }
                NestedFieldKind::Child(child) => child.check_oids(py, columns)?,
            }
        }
        Ok(())
    }

    fn hydrate_field(
        py: Python<'_>,
        field: &NestedField,
        row: &PgRow,
        ctx: &RowHydrateCtx<'_>,
    ) -> PyResult<Py<PyAny>> {
        match &field.kind {
            NestedFieldKind::Leaf(idx) => decode_row_col_to_py(py, row, *idx, ctx.cache),
            NestedFieldKind::Table {
                plan,
                cls_name,
                nullable,
                col_offset,
                col_end,
            } => {
                if *col_offset < *col_end && all_cells_null(row, *col_offset, *col_end)? {
                    if *nullable {
                        return Ok(py.None());
                    }
                    return Err(PyValueError::new_err(format!(
                        "Non-optional nested table field {cls_name} received all-NULL columns; annotate as {cls_name} | None for outer joins"
                    )));
                }
                plan.bind(py)
                    .borrow()
                    .hydrate_row_at(py, row, *col_offset, None, ctx)
            }
            NestedFieldKind::TypeTable {
                cls,
                cls_name,
                nullable,
                col_offset,
                col_end,
            } => {
                if *col_offset < *col_end && all_cells_null(row, *col_offset, *col_end)? {
                    if *nullable {
                        return Ok(py.None());
                    }
                    return Err(PyValueError::new_err(format!(
                        "Non-optional nested TypeTable field {cls_name} received all-NULL columns; annotate as {cls_name} | None for outer joins"
                    )));
                }
                let pk_val = decode_row_col_to_py(py, row, *col_offset, ctx.cache)?;
                Ok(cls.bind(py).call1((pk_val,))?.unbind())
            }
            NestedFieldKind::Child(child) => child.hydrate(py, row, ctx),
        }
    }

    fn hydrate(&self, py: Python<'_>, row: &PgRow, ctx: &RowHydrateCtx<'_>) -> PyResult<Py<PyAny>> {
        if self.nullable
            && self.leaf_start < self.leaf_end
            && all_cells_null(row, self.leaf_start, self.leaf_end)?
        {
            return Ok(py.None());
        }

        if self.tuple_validate.is_none() && (self.model_validate.is_some() || self.kw_only) {
            let kwargs = PyDict::new(py);
            for field in &self.fields {
                kwargs.set_item(
                    field.name.bind(py),
                    Self::hydrate_field(py, field, row, ctx)?,
                )?;
            }
            let inst = match &self.model_validate {
                Some(validate_fn) => validate_fn.bind(py).call1((&kwargs,))?,
                None => self.cls.bind(py).call((), Some(&kwargs))?,
            };
            return Ok(inst.unbind());
        }

        let args = self
            .fields
            .iter()
            .map(|f| Self::hydrate_field(py, f, row, ctx))
            .collect::<PyResult<Vec<_>>>()?;
        let args_tup = PyTuple::new(py, args)?;
        let inst = match &self.tuple_validate {
            Some(validate_fn) => validate_fn.bind(py).call1((args_tup,))?,
            None => self.cls.bind(py).call1(args_tup)?,
        };
        Ok(inst.unbind())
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
    if !res.columns.is_empty() && res.columns.len() >= expected {
        root.check_oids(py, &res.columns)?;
    }
    let zero_obj = 0u8.into_pyobject(py)?;
    let none_obj = py.None();
    let ctx = RowHydrateCtx {
        cache: py_types(py)?,
        obj_new: object_new_fn(py)?,
        zero_ptr: zero_obj.as_ptr(),
        none_ptr: none_obj.as_ptr(),
    };
    let mut out = Vec::with_capacity(res.rows.len());
    for row in &res.rows {
        out.push(root.hydrate(py, row, &ctx)?);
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
