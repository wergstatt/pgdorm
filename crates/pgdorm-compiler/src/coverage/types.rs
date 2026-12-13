//! Core types for structural SQL AST branch coverage.

use std::collections::HashMap;
use std::fmt;

use crate::writer::CompiledQuery;

/// 19 structural SQL branch kinds (1-to-1 with `pgdorm.enums.SqlBranchKind`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum SqlBranchKind {
    WhereClause,
    WherePredicate,
    HavingClause,
    HavingPredicate,
    QualifyClause,
    QualifyPredicate,
    AggFilterClause,
    AggFilterPredicate,
    CaseArm,
    CasePredicate,
    CoalesceArg,
    NullifOutcome,
    JoinMatch,
    JoinPredicate,
    SetOpBranch,
    RecursiveCte,
    DmlMatch,
    OnConflictOutcome,
    MergeArm,
}

impl SqlBranchKind {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::WhereClause => "where_clause",
            Self::WherePredicate => "where_predicate",
            Self::HavingClause => "having_clause",
            Self::HavingPredicate => "having_predicate",
            Self::QualifyClause => "qualify_clause",
            Self::QualifyPredicate => "qualify_predicate",
            Self::AggFilterClause => "agg_filter_clause",
            Self::AggFilterPredicate => "agg_filter_predicate",
            Self::CaseArm => "case_arm",
            Self::CasePredicate => "case_predicate",
            Self::CoalesceArg => "coalesce_arg",
            Self::NullifOutcome => "nullif_outcome",
            Self::JoinMatch => "join_match",
            Self::JoinPredicate => "join_predicate",
            Self::SetOpBranch => "set_op_branch",
            Self::RecursiveCte => "recursive_cte",
            Self::DmlMatch => "dml_match",
            Self::OnConflictOutcome => "on_conflict_outcome",
            Self::MergeArm => "merge_arm",
        }
    }
}

/// Static catalog entry for one structural SQL branch outcome.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SqlBranchSpec {
    pub index: usize,
    pub decision_id: u32,
    pub branch_id: String,
    pub kind: SqlBranchKind,
    pub outcome: String,
    pub sql_fragment: String,
    pub description: String,
}

/// When the probe executes relative to the main user query in a pipeline.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ProbeTiming {
    /// Runs after the main statement inside the same snapshot (`SELECT`, `SetOp`, read `With`, `LateralJsonb`).
    ReadOnly,
    /// Runs before the main statement on the pre-mutation snapshot (`UPDATE`, `DELETE`, `INSERT`, `MERGE`).
    BeforeMain,
}

impl ProbeTiming {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::ReadOnly => "read_only",
            Self::BeforeMain => "before_main",
        }
    }
}

/// Branch outcomes derived from `CommandComplete` `rows_affected` (zero extra wire SQL when sole rules).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ResultDerivedRule {
    DmlNonZero {
        branch_index: usize,
    },
    DmlZero {
        branch_index: usize,
    },
    OnConflictInserted {
        branch_index: usize,
    },
    OnConflictSkipped {
        branch_index: usize,
    },
    /// Clears a pre-computed SQL probe hit when `rows_affected == 0` (e.g. targetless `ON CONFLICT DO NOTHING RETURNING`).
    GateOnRowsAffected {
        branch_index: usize,
    },
}

/// Reason a query cannot be safely shadow-probed without side effects or divergence.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ProbeSkipReason {
    WritableCte,
    VolatileFunction(String),
    SetReturningExpr(String),
    SkipLocked,
    NoAst,
    /// SQL parser failed to parse a query/DML statement.
    ParseError(String),
    /// Statement parsed cleanly but uses a PostgreSQL construct not faithfully representable in `QueryAst`.
    UnsupportedSql(String),
}

fn sanitize_single_line(raw: &str, max_chars: usize) -> String {
    let mut out = String::with_capacity(raw.len().min(max_chars));
    let mut prev_ws = false;
    for ch in raw.chars() {
        let mapped = if ch.is_control() || ch.is_whitespace() {
            ' '
        } else {
            ch
        };
        if mapped == ' ' {
            if prev_ws || out.is_empty() {
                continue;
            }
            prev_ws = true;
        } else {
            prev_ws = false;
        }
        if out.chars().count() >= max_chars {
            break;
        }
        out.push(mapped);
    }
    out.trim_end().to_owned()
}

impl ProbeSkipReason {
    pub fn reason_string(&self) -> String {
        match self {
            Self::WritableCte => "writable_cte".to_owned(),
            Self::VolatileFunction(name) => format!("volatile_function:{name}"),
            Self::SetReturningExpr(name) => format!("set_returning_expr:{name}"),
            Self::SkipLocked => "skip_locked".to_owned(),
            Self::NoAst => "no_ast".to_owned(),
            Self::ParseError(msg) => format!("parse_error:{}", sanitize_single_line(msg, 120)),
            Self::UnsupportedSql(kind) => format!("unsupported_sql:{kind}"),
        }
    }
}

impl fmt::Display for ProbeSkipReason {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.reason_string())
    }
}

/// Declared nullability metadata for a probe-safe (`IMMUTABLE` / `STABLE`) user `@pg.function`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct UserFuncMeta {
    pub strict: bool,
    pub returns_nullable: bool,
}

/// Schema-level nullability and declared safe-function metadata supplied by Python.
#[derive(Debug, Clone, Default)]
pub struct SchemaNullability {
    /// Table name (or `schema.table`) -> ordered non-null column names (PK listed first).
    pub not_null_cols: HashMap<String, Vec<String>>,
    /// Lowercased declared `IMMUTABLE` / `STABLE` user `@pg.function` metadata.
    pub safe_funcs: HashMap<String, UserFuncMeta>,
    /// Table name (or `schema.table`) -> range-typed column names (`*range`).
    pub range_cols: HashMap<String, Vec<String>>,
}

impl SchemaNullability {
    pub fn from_pairs(
        not_null_cols: impl IntoIterator<Item = (String, Vec<String>)>,
        safe_funcs: impl IntoIterator<Item = String>,
    ) -> Self {
        Self::from_specs(
            not_null_cols,
            safe_funcs.into_iter().map(|f| {
                (
                    f,
                    UserFuncMeta {
                        strict: true,
                        returns_nullable: false,
                    },
                )
            }),
        )
    }

    pub fn from_specs(
        not_null_cols: impl IntoIterator<Item = (String, Vec<String>)>,
        user_funcs: impl IntoIterator<Item = (String, UserFuncMeta)>,
    ) -> Self {
        let mut map = HashMap::new();
        for (tbl, cols) in not_null_cols {
            map.insert(tbl, cols);
        }
        let funcs = user_funcs
            .into_iter()
            .map(|(f, meta)| (f.to_ascii_lowercase(), meta))
            .collect();
        Self {
            not_null_cols: map,
            safe_funcs: funcs,
            range_cols: HashMap::new(),
        }
    }

    pub fn with_range_cols(
        mut self,
        range_cols: impl IntoIterator<Item = (String, Vec<String>)>,
    ) -> Self {
        for (tbl, cols) in range_cols {
            self.range_cols.insert(tbl, cols);
        }
        self
    }

    pub fn is_col_range(&self, schema: Option<&str>, table: &str, col: &str) -> bool {
        if let Some(s) = schema {
            let qualified = format!("{s}.{table}");
            if let Some(cols) = self.range_cols.get(&qualified) {
                return cols.iter().any(|c| c == col);
            }
        }
        self.range_cols
            .get(table)
            .is_some_and(|cols| cols.iter().any(|c| c == col))
    }

    pub fn lookup_not_null(&self, schema: Option<&str>, table: &str) -> Option<&[String]> {
        if let Some(s) = schema {
            let qualified = format!("{s}.{table}");
            if let Some(cols) = self.not_null_cols.get(&qualified) {
                return Some(cols.as_slice());
            }
        }
        self.not_null_cols.get(table).map(Vec::as_slice)
    }

    pub fn is_col_not_null(&self, schema: Option<&str>, table: &str, col: &str) -> bool {
        self.lookup_not_null(schema, table)
            .is_some_and(|cols| cols.iter().any(|c| c == col))
    }

    pub fn first_not_null_col(&self, schema: Option<&str>, table: &str) -> Option<&str> {
        self.lookup_not_null(schema, table)
            .and_then(|cols| cols.first())
            .map(String::as_str)
    }

    pub fn lookup_user_safe_func(&self, name: &str) -> Option<UserFuncMeta> {
        let lower = name.to_ascii_lowercase();
        if lower.contains('.') {
            return self.safe_funcs.get(&lower).copied();
        }
        self.safe_funcs
            .get(&lower)
            .or_else(|| self.safe_funcs.get(&format!("public.{lower}")))
            .copied()
    }

    pub fn is_user_safe_func(&self, name: &str) -> bool {
        self.lookup_user_safe_func(name).is_some()
    }
}

/// Compiled structural SQL branch probe paired with its static branch catalog.
#[derive(Debug, Clone)]
pub struct CoverageProbe {
    pub branches: Vec<SqlBranchSpec>,
    /// `None` when branchless or when all branches are purely `ResultDerivedRule`.
    pub probe_query: Option<CompiledQuery>,
    pub timing: ProbeTiming,
    /// Maps `probe_bool_array[k]` -> `branch_index` in `branches`.
    pub sql_branch_indices: Vec<usize>,
    pub result_derived: Vec<ResultDerivedRule>,
    /// When `true`, `probe_query` returns 2 columns `(bool[], int8)` for targetless `INSERT ... SELECT ON CONFLICT`.
    pub needs_attempted_count: bool,
    /// Static attempted row count (`Some(1)` for `Insert`, `Some(len)` for `InsertMany`).
    pub static_attempted_rows: Option<u64>,
    /// True if the query carries a `FOR UPDATE` / `FOR SHARE` row lock (standalone pool uses `READ COMMITTED`).
    pub has_row_lock: bool,
}
