//! PyO3 expression AST handle (`RustExpr`).

use pgdorm_compiler::{
    collect_policy_subqueries, compile_ddl_expr, compile_policy_expr, referenced_columns,
    referenced_functions, BinOp, CompileError, Expr, ExprOrigin, ExtractField, FuncExpr, FuncName,
    SelectStmt, SqlKeyword, TableFilterKind,
};
use pgdorm_ir::{PgType, Value};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::convert::{extract_pg_type, py_to_value};
use crate::expr_window::{extract_window_clauses, PyWindowSpec};
use crate::query::PyCompiledQuery;

fn extract_list_values(
    values: &Bound<'_, PyList>,
    elem_type: &Bound<'_, PyAny>,
) -> PyResult<(PgType, Vec<Value>)> {
    let ty = extract_pg_type(elem_type)?;
    let mut vals = Vec::with_capacity(values.len());
    for item in values.iter() {
        vals.push(py_to_value(&item, &ty)?);
    }
    Ok((ty, vals))
}

fn require_select_subquery(subquery: &PyCompiledQuery, msg: &str) -> PyResult<Box<SelectStmt>> {
    match subquery.ast.as_deref() {
        Some(pgdorm_compiler::QueryAst::Select(sel)) => Ok(sel.clone()),
        _ => Err(PyValueError::new_err(msg.to_string())),
    }
}

#[pyclass(name = "RustExpr", frozen, eq, from_py_object)]
#[derive(Clone, PartialEq)]
pub struct PyExpr {
    pub inner: Expr,
}

impl PyExpr {
    fn wrap(inner: Expr) -> Self {
        Self { inner }
    }
}

#[pymethods]
impl PyExpr {
    #[staticmethod]
    #[pyo3(signature = (name, table=None))]
    fn column(name: String, table: Option<String>) -> Self {
        Self::wrap(Expr::Column { table, name })
    }

    #[staticmethod]
    fn excluded(name: String) -> Self {
        Self::wrap(Expr::Excluded(name))
    }

    #[staticmethod]
    fn table_row(qualifier: String) -> Self {
        Self::wrap(Expr::TableRow(qualifier))
    }

    #[staticmethod]
    #[pyo3(signature = (table, column, schema=None))]
    fn currval(table: String, column: String, schema: Option<String>) -> Self {
        Self::wrap(Expr::Currval {
            schema,
            table,
            column,
        })
    }

    #[staticmethod]
    fn sql_keyword(name: &str) -> PyResult<Self> {
        let kw = SqlKeyword::from_key(name).ok_or_else(|| {
            PyValueError::new_err(format!(
                "unknown niladic SQL keyword: {name:?} (expected one of: current_user, session_user, current_role, current_schema, current_catalog)"
            ))
        })?;
        Ok(Self::wrap(Expr::SqlKeyword(kw)))
    }

    #[staticmethod]
    fn param(value: &Bound<'_, PyAny>, pg_type: &Bound<'_, PyAny>) -> PyResult<Self> {
        let ty = extract_pg_type(pg_type)?;
        let val = py_to_value(value, &ty)?;
        Ok(Self::wrap(Expr::Param {
            value: val,
            pg_type: ty,
        }))
    }

    #[staticmethod]
    fn param_slot(name: String, pg_type: &Bound<'_, PyAny>) -> PyResult<Self> {
        Ok(Self::wrap(Expr::ParamSlot {
            name,
            pg_type: extract_pg_type(pg_type)?,
        }))
    }

    #[staticmethod]
    fn eq_any_slot(expr: &PyExpr, name: String, elem_type: &Bound<'_, PyAny>) -> PyResult<Self> {
        Ok(Self::wrap(Expr::EqAnySlot {
            expr: Box::new(expr.inner.clone()),
            name,
            elem_type: extract_pg_type(elem_type)?,
        }))
    }

    #[staticmethod]
    fn binary(left: &PyExpr, op: &str, right: &PyExpr) -> PyResult<Self> {
        let bin_op = BinOp::from_key(op)
            .ok_or_else(|| PyValueError::new_err(format!("unknown BinOp: {op}")))?;
        Ok(Self::wrap(Expr::Binary {
            left: Box::new(left.inner.clone()),
            op: bin_op,
            right: Box::new(right.inner.clone()),
        }))
    }

    #[staticmethod]
    fn custom_op(left: &PyExpr, symbol: &str, right: &PyExpr) -> PyResult<Self> {
        let bin_op = BinOp::custom(symbol).map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Self::wrap(Expr::Binary {
            left: Box::new(left.inner.clone()),
            op: bin_op,
            right: Box::new(right.inner.clone()),
        }))
    }

    #[staticmethod]
    fn eq_any(
        expr: &PyExpr,
        values: &Bound<'_, PyList>,
        elem_type: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let (elem_type, values) = extract_list_values(values, elem_type)?;
        Ok(Self::wrap(Expr::EqAny {
            expr: Box::new(expr.inner.clone()),
            elem_type,
            values,
        }))
    }

    #[staticmethod]
    fn ne_all(
        expr: &PyExpr,
        values: &Bound<'_, PyList>,
        elem_type: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let (elem_type, values) = extract_list_values(values, elem_type)?;
        Ok(Self::wrap(Expr::NeAll {
            expr: Box::new(expr.inner.clone()),
            elem_type,
            values,
        }))
    }

    #[staticmethod]
    #[pyo3(signature = (expr, low, high, negated=false))]
    fn between(expr: &PyExpr, low: &PyExpr, high: &PyExpr, negated: bool) -> Self {
        Self::wrap(Expr::Between {
            expr: Box::new(expr.inner.clone()),
            low: Box::new(low.inner.clone()),
            high: Box::new(high.inner.clone()),
            negated,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (expr, expected, negated=false))]
    fn is_bool(expr: &PyExpr, expected: bool, negated: bool) -> Self {
        Self::wrap(Expr::IsBool {
            expr: Box::new(expr.inner.clone()),
            expected,
            negated,
        })
    }

    #[staticmethod]
    #[pyo3(signature = (whens, else_expr=None))]
    fn case(whens: Vec<(PyExpr, PyExpr)>, else_expr: Option<PyExpr>) -> PyResult<Self> {
        if whens.is_empty() {
            return Err(PyValueError::new_err(
                "CASE requires at least one WHEN branch",
            ));
        }
        Ok(Self::wrap(Expr::Case {
            whens: whens.into_iter().map(|(c, r)| (c.inner, r.inner)).collect(),
            else_expr: else_expr.map(|e| Box::new(e.inner)),
        }))
    }

    #[staticmethod]
    #[pyo3(signature = (subquery, negated=false))]
    fn exists(subquery: &PyCompiledQuery, negated: bool) -> PyResult<Self> {
        Ok(Self::wrap(Expr::Exists {
            subquery: require_select_subquery(subquery, "EXISTS requires a SELECT subquery")?,
            negated,
        }))
    }

    #[staticmethod]
    #[pyo3(signature = (expr, subquery, negated=false))]
    fn in_subquery(expr: &PyExpr, subquery: &PyCompiledQuery, negated: bool) -> PyResult<Self> {
        Ok(Self::wrap(Expr::InSubquery {
            expr: Box::new(expr.inner.clone()),
            subquery: require_select_subquery(subquery, "IN subquery requires a SELECT")?,
            negated,
        }))
    }

    #[staticmethod]
    fn eq_any_array_subquery(expr: &PyExpr, subquery: &PyCompiledQuery) -> PyResult<Self> {
        Ok(Self::wrap(Expr::EqAnyArraySubquery {
            expr: Box::new(expr.inner.clone()),
            subquery: require_select_subquery(subquery, "ANY(ARRAY(...)) requires a SELECT")?,
        }))
    }

    #[staticmethod]
    fn scalar_subquery(subquery: &PyCompiledQuery) -> PyResult<Self> {
        Ok(Self::wrap(Expr::ScalarSubquery(require_select_subquery(
            subquery,
            "Scalar subquery requires a SELECT",
        )?)))
    }

    #[staticmethod]
    fn collate(expr: &PyExpr, collation: String) -> PyResult<Self> {
        if collation.is_empty() || collation.contains('\0') {
            return Err(PyValueError::new_err("Invalid collation name"));
        }
        Ok(Self::wrap(Expr::Collate {
            expr: Box::new(expr.inner.clone()),
            collation,
        }))
    }

    #[staticmethod]
    fn at_time_zone(expr: &PyExpr, tz: &PyExpr) -> Self {
        Self::wrap(Expr::AtTimeZone {
            expr: Box::new(expr.inner.clone()),
            tz: Box::new(tz.inner.clone()),
        })
    }

    #[staticmethod]
    fn is_null(inner: &PyExpr) -> Self {
        Self::wrap(Expr::IsNull(Box::new(inner.inner.clone())))
    }
    #[staticmethod]
    fn is_not_null(inner: &PyExpr) -> Self {
        Self::wrap(Expr::IsNotNull(Box::new(inner.inner.clone())))
    }
    #[staticmethod]
    fn not_(inner: &PyExpr) -> Self {
        Self::wrap(Expr::Not(Box::new(inner.inner.clone())))
    }
    #[staticmethod]
    fn neg(inner: &PyExpr) -> Self {
        Self::wrap(Expr::UnaryMinus(Box::new(inner.inner.clone())))
    }
    #[staticmethod]
    fn star() -> Self {
        Self::wrap(Expr::Star)
    }
    #[staticmethod]
    fn null() -> Self {
        Self::wrap(Expr::Null)
    }
    #[staticmethod]
    fn tuple_(items: Vec<PyExpr>) -> Self {
        Self::wrap(Expr::Tuple(items.into_iter().map(|e| e.inner).collect()))
    }

    #[staticmethod]
    fn cast(inner: &PyExpr, pg_type: &Bound<'_, PyAny>) -> PyResult<Self> {
        let ty = extract_pg_type(pg_type)
            .map_err(|e| PyValueError::new_err(e.value(pg_type.py()).to_string()))?;
        Ok(Self::wrap(Expr::Cast {
            expr: Box::new(inner.inner.clone()),
            pg_type: ty,
        }))
    }

    #[staticmethod]
    fn extract(field: &str, source: &PyExpr) -> PyResult<Self> {
        let field: ExtractField = field
            .parse()
            .map_err(|e: CompileError| PyValueError::new_err(e.to_string()))?;
        Ok(Self::wrap(Expr::Extract {
            field,
            source: Box::new(source.inner.clone()),
        }))
    }

    #[staticmethod]
    #[pyo3(signature = (name, args, distinct=false, filter=None, window=None))]
    fn func<'py>(
        name: String,
        args: Vec<PyExpr>,
        distinct: bool,
        filter: Option<PyExpr>,
        window: Option<PyWindowSpec<'py>>,
    ) -> PyResult<Self> {
        let name = FuncName::parse(name).map_err(|e| PyValueError::new_err(e.to_string()))?;
        let (over, order_by, within_group) = extract_window_clauses(window)?;
        Ok(Self::wrap(Expr::Func(Box::new(FuncExpr {
            name,
            args: args.into_iter().map(|e| e.inner).collect(),
            distinct,
            order_by,
            within_group,
            filter: filter.map(|f| Box::new(f.inner)),
            over,
        }))))
    }

    #[staticmethod]
    #[pyo3(signature = (expr, pattern, escape, negated=false, case_insensitive=false))]
    fn like_escape(
        expr: PyExpr,
        pattern: PyExpr,
        escape: PyExpr,
        negated: bool,
        case_insensitive: bool,
    ) -> Self {
        Self::wrap(Expr::LikeEscape {
            expr: Box::new(expr.inner),
            pattern: Box::new(pattern.inner),
            escape: Box::new(escape.inner),
            negated,
            case_insensitive,
        })
    }

    fn debug_sql(&self) -> String {
        let sel = SelectStmt {
            schema: None,
            table: String::new(),
            table_alias: None,
            is_cte_ref: false,
            unnest_from: None,
            from_source: None,
            items: vec![pgdorm_compiler::SelectItem::Expr {
                expr: self.inner.clone(),
                alias: None,
            }],
            joins: Vec::new(),
            filter: None,
            group_by: Vec::new(),
            having: None,
            order_by: Vec::new(),
            limit: None,
            offset: None,
            for_lock: None,
            tag: None,
        };
        let compiled = pgdorm_compiler::compile_select(&sel);
        compiled
            .sql
            .strip_prefix("SELECT ")
            .unwrap_or(&compiled.sql)
            .to_owned()
    }

    fn to_ddl_sql(&self) -> PyResult<String> {
        compile_ddl_expr(&self.inner).map_err(|e| PyValueError::new_err(e.to_string()))
    }

    fn to_policy_sql(&self) -> PyResult<String> {
        compile_policy_expr(&self.inner).map_err(|e| PyValueError::new_err(e.to_string()))
    }

    fn policy_subqueries(&self) -> Vec<(Option<String>, String, Vec<String>, bool)> {
        collect_policy_subqueries(&self.inner)
            .into_iter()
            .map(|sub| (sub.schema, sub.table, sub.filtered_cols, sub.is_correlated))
            .collect()
    }

    fn referenced_tables(&self) -> Vec<String> {
        self.inner.referenced_tables()
    }

    fn referenced_functions(&self) -> Vec<String> {
        referenced_functions(&self.inner)
    }

    fn referenced_columns(&self) -> Vec<String> {
        referenced_columns(&self.inner)
    }

    fn contains_aggregate(&self) -> bool {
        pgdorm_compiler::coverage::extract::expr_contains_aggregate(&self.inner)
    }

    fn contains_window(&self) -> bool {
        pgdorm_compiler::coverage::extract::expr_contains_window(&self.inner)
    }

    fn is_non_null_const(&self) -> bool {
        fn check(e: &Expr) -> bool {
            match e {
                Expr::Param { value, .. } => !matches!(value, pgdorm_ir::Value::Null),
                Expr::SqlKeyword(kw) => !kw.can_be_null(),
                Expr::Cast { expr, .. } | Expr::Annotated { expr, .. } => check(expr),
                _ => false,
            }
        }
        check(&self.inner)
    }

    fn equality_bound_columns(&self, table: &str) -> Vec<String> {
        pgdorm_compiler::refs::expr_equality_bound_columns(&self.inner, table)
    }

    #[pyo3(signature = (kind, target=None))]
    fn with_origin(&self, kind: &str, target: Option<String>) -> PyResult<Self> {
        let err = |msg: String| PyValueError::new_err(msg);
        let origin = match kind {
            "default_filter" | "sti_discriminator" => {
                let table_key = target
                    .ok_or_else(|| err(format!("origin {kind:?} requires a target table_key")))?;
                let filter_kind = TableFilterKind::from_key(kind)
                    .ok_or_else(|| err(format!("unknown table filter kind: {kind}")))?;
                ExprOrigin::TableFilter {
                    table_key,
                    kind: filter_kind,
                }
            }
            "seek_cursor" => ExprOrigin::SeekCursor,
            "semi_join_correlation" => ExprOrigin::SemiJoinCorrelation,
            "optimistic_lock" => ExprOrigin::OptimisticLock,
            "shortcut_pk_match" => ExprOrigin::ShortcutPkMatch,
            other => return Err(err(format!("unknown expression origin: {other}"))),
        };
        Ok(Self::wrap(Expr::Annotated {
            expr: Box::new(self.inner.clone()),
            origin,
        }))
    }
}
