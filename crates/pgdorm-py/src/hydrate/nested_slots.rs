//! Nested `.into(Model)` plan parsing, collection decoding, and model constructor dispatch.

use pgdorm_wire::{write_json_str, PgRow};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};

use crate::convert::ReloadableModuleCache;
use crate::decode_py::decode_row_col_to_py;
use crate::hydrate::columnar::{
    hydrate_dto_columnar, hydrate_table_columnar, hydrate_type_table_columnar,
};
use crate::hydrate::json_coerce::{coerce_json_cell, JsonColKind};
use crate::hydrate::table::{get_or_build_plan, TableHydrationPlan};
use crate::hydrate::{ColPostProcess, RowHydrateCtx};

static DICT_VALIDATOR_HELPER: ReloadableModuleCache<Py<PyAny>> = ReloadableModuleCache::new();

fn dict_validator_helper(py: Python<'_>) -> PyResult<Py<PyAny>> {
    DICT_VALIDATOR_HELPER.get_or_refresh(
        py,
        "pgdorm.query._clauses._into_targets",
        |py| py.import("pgdorm.query._clauses._into_targets"),
        |m| Ok(m.getattr("compile_pydantic_dict_validator")?.unbind()),
        |v| v.clone_ref(py),
    )
}

pub(super) fn pydantic_dict_validate_fn(
    py: Python<'_>,
    cls: &Bound<'_, PyAny>,
) -> PyResult<Option<Py<PyAny>>> {
    if !cls.hasattr("model_validate")? || !cls.hasattr("model_fields")? {
        return Ok(None);
    }
    let helper = dict_validator_helper(py)?;
    let validator = helper.bind(py).call1((cls,))?;
    if !validator.is_none() {
        return Ok(Some(validator.unbind()));
    }
    Ok(cls.getattr("model_validate").ok().map(Bound::unbind))
}

pub(super) fn make_json_key(name: &str) -> Vec<u8> {
    let mut out = Vec::with_capacity(name.len() + 3);
    write_json_str(name, &mut out);
    out.push(b':');
    out
}

pub(super) struct DtoCollectionField {
    pub(super) name: Py<PyString>,
    pub(super) json_key: Vec<u8>,
    pub(super) kind: JsonColKind,
    pub(super) post: ColPostProcess,
}

pub(super) struct DtoCollectionSpec {
    pub(super) cls: Py<PyAny>,
    pub(super) dict_validate: Option<Py<PyAny>>,
    pub(super) kw_only: bool,
    pub(super) fields: Vec<DtoCollectionField>,
    pub(super) as_tuple: bool,
    pub(super) col_idx: usize,
}

pub(super) enum NestedFieldKind {
    Leaf {
        idx: usize,
        post: Option<ColPostProcess>,
    },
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
    TableCollection {
        plan: Py<TableHydrationPlan>,
        kinds: Vec<JsonColKind>,
        as_tuple: bool,
        col_idx: usize,
    },
    TableCollectionColumnar {
        plan: Py<TableHydrationPlan>,
        col_offset: usize,
        col_count: usize,
        as_tuple: bool,
    },
    TypeTableCollection {
        cls: Py<PyAny>,
        as_tuple: bool,
        col_idx: usize,
    },
    TypeTableCollectionColumnar {
        cls: Py<PyAny>,
        col_offset: usize,
        as_tuple: bool,
    },
    DtoCollection(DtoCollectionSpec),
    DtoCollectionColumnar(DtoCollectionSpec),
    Child(NestedNode),
}

pub(super) struct NestedField {
    pub(super) name: Py<PyString>,
    pub(super) json_key: Vec<u8>,
    pub(super) kind: NestedFieldKind,
}

pub(super) struct NestedNode {
    pub(super) cls: Py<PyAny>,
    pub(super) dict_validate: Option<Py<PyAny>>,
    pub(super) nullable: bool,
    pub(super) kw_only: bool,
    pub(super) leaf_start: usize,
    pub(super) leaf_end: usize,
    pub(super) fields: Vec<NestedField>,
}

pub(super) fn all_cells_null(row: &PgRow, start: usize, end: usize) -> PyResult<bool> {
    for idx in start..end {
        let raw = row
            .raw_col_with_format(idx)
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        if raw.is_some() {
            return Ok(false);
        }
    }
    Ok(true)
}

pub(super) fn parse_table_field(
    py: Python<'_>,
    tup: &Bound<'_, PyTuple>,
) -> PyResult<NestedFieldKind> {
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

pub(super) fn parse_collection_field(
    py: Python<'_>,
    tup: &Bound<'_, PyTuple>,
) -> PyResult<NestedFieldKind> {
    let tag: String = tup.get_item(0)?.extract()?;
    let col_idx: usize = tup.get_item(1)?.extract()?;
    let elem_cls = tup.get_item(2)?;
    let as_tuple: bool = tup.get_item(3)?.extract()?;
    let spec_item = tup.get_item(4)?;
    if tag == "table" || tag == "table_col" {
        let is_type_table = elem_cls.hasattr("__pg_is_type_table__")?
            && elem_cls.getattr("__pg_is_type_table__")?.is_truthy()?;
        if tag == "table_col" {
            if is_type_table {
                return Ok(NestedFieldKind::TypeTableCollectionColumnar {
                    cls: elem_cls.unbind(),
                    col_offset: col_idx,
                    as_tuple,
                });
            }
            let col_count: usize = spec_item.extract()?;
            let plan = get_or_build_plan(py, &elem_cls)?.unbind();
            return Ok(NestedFieldKind::TableCollectionColumnar {
                plan,
                col_offset: col_idx,
                col_count,
                as_tuple,
            });
        }
        if is_type_table {
            return Ok(NestedFieldKind::TypeTableCollection {
                cls: elem_cls.unbind(),
                as_tuple,
                col_idx,
            });
        }
        let pg_types: Vec<String> = spec_item.extract()?;
        let kinds = pg_types
            .iter()
            .map(|t| JsonColKind::from_pg_type(t))
            .collect();
        let plan = get_or_build_plan(py, &elem_cls)?.unbind();
        return Ok(NestedFieldKind::TableCollection {
            plan,
            kinds,
            as_tuple,
            col_idx,
        });
    }
    let dto_spec = spec_item.cast::<PyTuple>()?;
    let kw_only: bool = dto_spec.get_item(0)?.extract()?;
    let raw_fields = dto_spec.get_item(1)?;
    let fields_tup = raw_fields.cast::<PyTuple>()?;
    let mut fields = Vec::with_capacity(fields_tup.len());
    for item in fields_tup.iter() {
        let f_tup = item.cast::<PyTuple>()?;
        let fname_str: String = f_tup.get_item(0)?.extract()?;
        let pg_ty: String = f_tup.get_item(1)?.extract()?;
        let post = if f_tup.len() == 8 {
            ColPostProcess::from_extended_tuple(f_tup, 2)?
        } else if f_tup.len() == 4 {
            ColPostProcess::from_pair(&f_tup.get_item(2)?, &f_tup.get_item(3)?)
        } else {
            ColPostProcess::from_col_desc(&f_tup.get_item(2)?)?
        };
        let name = PyString::intern(py, &fname_str).unbind();
        fields.push(DtoCollectionField {
            name,
            json_key: make_json_key(&fname_str),
            kind: JsonColKind::from_pg_type(&pg_ty),
            post,
        });
    }
    let dict_validate = pydantic_dict_validate_fn(py, &elem_cls)?;
    let spec = DtoCollectionSpec {
        cls: elem_cls.unbind(),
        dict_validate,
        kw_only,
        fields,
        as_tuple,
        col_idx,
    };
    if tag == "dto_col" {
        Ok(NestedFieldKind::DtoCollectionColumnar(spec))
    } else {
        Ok(NestedFieldKind::DtoCollection(spec))
    }
}

pub(super) fn wrap_collection(
    py: Python<'_>,
    items: Vec<Py<PyAny>>,
    as_tuple: bool,
) -> PyResult<Py<PyAny>> {
    if as_tuple {
        Ok(PyTuple::new(py, items)?.into_any().unbind())
    } else {
        Ok(PyList::new(py, items)?.into_any().unbind())
    }
}

pub(super) struct ModelCtor<'a> {
    pub(super) cls: &'a Py<PyAny>,
    pub(super) dict_validate: Option<&'a Py<PyAny>>,
    pub(super) kw_only: bool,
}

pub(super) fn call_model_ctor<'a>(
    py: Python<'_>,
    ctor: &ModelCtor<'_>,
    count: usize,
    name_at: impl Fn(usize) -> &'a Py<PyString>,
    val_at: impl Fn(usize) -> PyResult<Py<PyAny>>,
) -> PyResult<Py<PyAny>> {
    if ctor.dict_validate.is_some() || ctor.kw_only {
        let kwargs = PyDict::new(py);
        for i in 0..count {
            kwargs.set_item(name_at(i).bind(py), val_at(i)?)?;
        }
        let inst = match ctor.dict_validate {
            Some(validate_fn) => validate_fn.bind(py).call1((&kwargs,))?,
            None => ctor.cls.bind(py).call((), Some(&kwargs))?,
        };
        return Ok(inst.unbind());
    }
    let mut vals = Vec::with_capacity(count);
    for i in 0..count {
        vals.push(val_at(i)?);
    }
    let tup = PyTuple::new(py, vals)?;
    Ok(ctor.cls.bind(py).call1(tup)?.unbind())
}

fn hydrate_dto_collection_item(
    py: Python<'_>,
    spec: &DtoCollectionSpec,
    arr: &Bound<'_, PyList>,
    ctx: &RowHydrateCtx<'_>,
) -> PyResult<Py<PyAny>> {
    if arr.len() != spec.fields.len() {
        return Err(PyValueError::new_err(format!(
            "JSONB column count mismatch hydrating collection DTO: got {}, expected {}",
            arr.len(),
            spec.fields.len()
        )));
    }
    let ctor = ModelCtor {
        cls: &spec.cls,
        dict_validate: spec.dict_validate.as_ref(),
        kw_only: spec.kw_only,
    };
    call_model_ctor(
        py,
        &ctor,
        spec.fields.len(),
        |i| &spec.fields[i].name,
        |i| {
            let f = &spec.fields[i];
            let coerced = coerce_json_cell(py, &arr.get_item(i)?, &f.kind, ctx.cache)?;
            f.post.apply(py, coerced)
        },
    )
}

fn decode_json_collection(
    py: Python<'_>,
    row: &PgRow,
    col_idx: usize,
    as_tuple: bool,
    ctx: &RowHydrateCtx<'_>,
    map_item: impl Fn(&Bound<'_, PyList>) -> PyResult<Py<PyAny>>,
) -> PyResult<Py<PyAny>> {
    let raw_list = decode_row_col_to_py(py, row, col_idx, ctx.cache)?;
    if raw_list.is_none(py) {
        return wrap_collection(py, Vec::new(), as_tuple);
    }
    let seq = raw_list.bind(py).cast::<PyList>()?;
    let mut out = Vec::with_capacity(seq.len());
    for item in seq.iter() {
        out.push(map_item(item.cast::<PyList>()?)?);
    }
    wrap_collection(py, out, as_tuple)
}

pub(super) fn check_non_null_field(
    row: &PgRow,
    col_offset: usize,
    col_end: usize,
    nullable: bool,
    cls_name: &str,
    label: &str,
) -> PyResult<bool> {
    if col_offset < col_end && all_cells_null(row, col_offset, col_end)? {
        if nullable {
            return Ok(true);
        }
        return Err(PyValueError::new_err(format!(
            "Non-optional nested {label} field {cls_name} received all-NULL columns; annotate as {cls_name} | None for outer joins"
        )));
    }
    Ok(false)
}

pub(super) fn hydrate_collection_field(
    py: Python<'_>,
    kind: &NestedFieldKind,
    row: &PgRow,
    ctx: &RowHydrateCtx<'_>,
) -> PyResult<Py<PyAny>> {
    match kind {
        NestedFieldKind::TableCollection {
            plan,
            kinds,
            as_tuple,
            col_idx,
        } => {
            let plan_ref = plan.bind(py).borrow();
            decode_json_collection(py, row, *col_idx, *as_tuple, ctx, |arr| {
                plan_ref.hydrate_from_json_row(py, arr, kinds, ctx)
            })
        }
        NestedFieldKind::TypeTableCollection {
            cls,
            as_tuple,
            col_idx,
        } => {
            let cls_bound = cls.bind(py);
            decode_json_collection(py, row, *col_idx, *as_tuple, ctx, |arr| {
                Ok(cls_bound.call1((arr.get_item(0)?,))?.unbind())
            })
        }
        NestedFieldKind::TableCollectionColumnar {
            plan,
            col_offset,
            col_count,
            as_tuple,
        } => hydrate_table_columnar(py, plan, *col_offset, *col_count, *as_tuple, row, ctx),
        NestedFieldKind::TypeTableCollectionColumnar {
            cls,
            col_offset,
            as_tuple,
        } => hydrate_type_table_columnar(py, cls, *col_offset, *as_tuple, row, ctx),
        NestedFieldKind::DtoCollectionColumnar(spec) => hydrate_dto_columnar(py, spec, row, ctx),
        NestedFieldKind::DtoCollection(spec) => {
            decode_json_collection(py, row, spec.col_idx, spec.as_tuple, ctx, |arr| {
                hydrate_dto_collection_item(py, spec, arr, ctx)
            })
        }
        _ => unreachable!("non-collection kind in hydrate_collection_field"),
    }
}
