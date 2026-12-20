//! Expression, window-frame, function-call, and provenance AST nodes.

use pgdorm_ir::{PgType, Value};

use super::{sql_enum, BinOp, ExtractField, FuncName, OrderBy, SelectStmt};

sql_enum! {
    /// Window frame unit (`ROWS` | `RANGE` | `GROUPS`).
    pub enum FrameUnits {
        Rows => ("rows", "ROWS"),
        Range => ("range", "RANGE"),
        Groups => ("groups", "GROUPS"),
    }
}

/// Typed window frame boundary (`UNBOUNDED PRECEDING`, `n PRECEDING`, `$1 PRECEDING`, `CURRENT ROW`, ...).
#[derive(Debug, Clone, PartialEq)]
pub enum FrameBound {
    UnboundedPreceding,
    Preceding(u64),
    PrecedingValue(Value, PgType),
    CurrentRow,
    Following(u64),
    FollowingValue(Value, PgType),
    UnboundedFollowing,
}

/// Typed PostgreSQL window frame specification (replaces raw SQL frame strings).
#[derive(Debug, Clone, PartialEq)]
pub struct WindowFrame {
    pub units: FrameUnits,
    pub start: FrameBound,
    pub end: Option<FrameBound>,
}

/// Window specification for `OVER (PARTITION BY ... ORDER BY ... <frame>)`.
#[derive(Debug, Clone, PartialEq)]
pub struct WindowSpec {
    pub partition_by: Vec<Expr>,
    pub order_by: Vec<OrderBy>,
    pub frame: Option<WindowFrame>,
}

/// PostgreSQL function / aggregate / window function call expression.
#[derive(Debug, Clone, PartialEq)]
pub struct FuncExpr {
    pub name: FuncName,
    pub args: Vec<Expr>,
    pub distinct: bool,
    pub order_by: Vec<OrderBy>,
    pub within_group: Vec<OrderBy>,
    pub filter: Option<Box<Expr>>,
    pub over: Option<WindowSpec>,
}

/// Sub-kind for table-scoped syntactic filters (`default_filter` vs STI discriminator).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum TableFilterKind {
    DefaultFilter,
    StiDiscriminator,
}

impl TableFilterKind {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::DefaultFilter => "default_filter",
            Self::StiDiscriminator => "sti_discriminator",
        }
    }

    pub fn from_key(key: &str) -> Option<Self> {
        match key {
            "default_filter" => Some(Self::DefaultFilter),
            "sti_discriminator" => Some(Self::StiDiscriminator),
            _ => None,
        }
    }
}

/// Transparent provenance metadata for ORM-synthesized expressions (invisible to SQL/ShapeHash).
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum ExprOrigin {
    TableFilter {
        table_key: String,
        kind: TableFilterKind,
    },
    SeekCursor,
    SemiJoinCorrelation,
    OptimisticLock,
    ShortcutPkMatch,
}

impl ExprOrigin {
    pub const fn as_str(&self) -> &'static str {
        match self {
            Self::TableFilter { kind, .. } => kind.as_str(),
            Self::SeekCursor => "seek_cursor",
            Self::SemiJoinCorrelation => "semi_join_correlation",
            Self::OptimisticLock => "optimistic_lock",
            Self::ShortcutPkMatch => "shortcut_pk_match",
        }
    }

    pub fn rollup_key(&self) -> Option<String> {
        match self {
            Self::TableFilter { table_key, kind } => {
                Some(format!("table_filter:{table_key}:{}", kind.as_str()))
            }
            _ => None,
        }
    }
}

/// Transparent provenance metadata for ORM-synthesized joins.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum JoinOrigin {
    Include,
    AsofJoin,
    KnnJoin,
}

impl JoinOrigin {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Include => "include",
            Self::AsofJoin => "asof_join",
            Self::KnnJoin => "knn_join",
        }
    }

    pub fn from_key(key: &str) -> Option<Self> {
        match key {
            "include" => Some(Self::Include),
            "asof_join" => Some(Self::AsofJoin),
            "knn_join" => Some(Self::KnnJoin),
            _ => None,
        }
    }
}

/// Transparent provenance metadata for ORM-synthesized DML statements.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum DmlOrigin {
    ShortcutUpdateByPk,
    OptimisticLockUpdate,
}

impl DmlOrigin {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::ShortcutUpdateByPk => "shortcut_update_by_pk",
            Self::OptimisticLockUpdate => "optimistic_lock_update",
        }
    }

    pub fn from_key(key: &str) -> Option<Self> {
        match key {
            "shortcut_update_by_pk" => Some(Self::ShortcutUpdateByPk),
            "optimistic_lock_update" => Some(Self::OptimisticLockUpdate),
            _ => None,
        }
    }
}

/// Parentheseless SQL-standard niladic session, role, and catalog value keywords.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum SqlKeyword {
    CurrentUser,
    SessionUser,
    CurrentRole,
    CurrentSchema,
    CurrentCatalog,
}

impl SqlKeyword {
    pub const fn as_sql(self) -> &'static str {
        match self {
            Self::CurrentUser => "CURRENT_USER",
            Self::SessionUser => "SESSION_USER",
            Self::CurrentRole => "CURRENT_ROLE",
            Self::CurrentSchema => "CURRENT_SCHEMA",
            Self::CurrentCatalog => "CURRENT_CATALOG",
        }
    }

    pub const fn as_key(self) -> &'static str {
        match self {
            Self::CurrentUser => "current_user",
            Self::SessionUser => "session_user",
            Self::CurrentRole => "current_role",
            Self::CurrentSchema => "current_schema",
            Self::CurrentCatalog => "current_catalog",
        }
    }

    pub fn from_key(key: &str) -> Option<Self> {
        if key.eq_ignore_ascii_case("current_user") {
            Some(Self::CurrentUser)
        } else if key.eq_ignore_ascii_case("session_user") {
            Some(Self::SessionUser)
        } else if key.eq_ignore_ascii_case("current_role") {
            Some(Self::CurrentRole)
        } else if key.eq_ignore_ascii_case("current_schema") {
            Some(Self::CurrentSchema)
        } else if key.eq_ignore_ascii_case("current_catalog") {
            Some(Self::CurrentCatalog)
        } else {
            None
        }
    }

    /// `CURRENT_SCHEMA` returns `NULL` when `search_path` is empty; the other four never return `NULL`.
    pub const fn can_be_null(self) -> bool {
        matches!(self, Self::CurrentSchema)
    }
}

#[derive(Debug, Clone, PartialEq)]
pub enum Expr {
    Column {
        table: Option<String>,
        name: String,
    },
    Param {
        value: Value,
        pg_type: PgType,
    },
    /// Named placeholder for compile-once / bind-many prepared queries (E7).
    ParamSlot {
        name: String,
        pg_type: PgType,
    },
    /// Bare SQL `NULL` literal (emits `NULL`, zero params, always nullable).
    Null,
    /// Niladic SQL-standard value keyword (`CURRENT_USER`, `SESSION_USER`, etc., zero parens).
    SqlKeyword(SqlKeyword),
    /// Table-qualified wildcard (`tbl.*`).
    QualifiedStar(String),
    /// Non-literal unary numeric negation (`-expr`).
    UnaryMinus(Box<Expr>),
    /// Non-literal or NULL-containing `expr [NOT] IN (e1, e2, ...)` predicate.
    InList {
        expr: Box<Expr>,
        list: Vec<Expr>,
        negated: bool,
    },
    Binary {
        left: Box<Expr>,
        op: BinOp,
        right: Box<Expr>,
    },
    /// PostgreSQL-native `expr = ANY($N::T[])` (O(1) `pg_stat_statements` cardinality!).
    EqAny {
        expr: Box<Expr>,
        elem_type: PgType,
        values: Vec<Value>,
    },
    /// Named placeholder variant of `EqAny` for prepared queries (`expr = ANY($N::T[])`).
    EqAnySlot {
        expr: Box<Expr>,
        name: String,
        elem_type: PgType,
    },
    /// PostgreSQL-native `expr <> ALL($N::T[])` (O(1) `pg_stat_statements` cardinality!).
    NeAll {
        expr: Box<Expr>,
        elem_type: PgType,
        values: Vec<Value>,
    },
    Between {
        expr: Box<Expr>,
        low: Box<Expr>,
        high: Box<Expr>,
        negated: bool,
    },
    LikeEscape {
        expr: Box<Expr>,
        pattern: Box<Expr>,
        escape: Box<Expr>,
        negated: bool,
        case_insensitive: bool,
    },
    IsBool {
        expr: Box<Expr>,
        expected: bool,
        negated: bool,
    },
    Case {
        whens: Vec<(Expr, Expr)>,
        else_expr: Option<Box<Expr>>,
    },
    Exists {
        subquery: Box<SelectStmt>,
        negated: bool,
    },
    InSubquery {
        expr: Box<Expr>,
        subquery: Box<SelectStmt>,
        negated: bool,
    },
    ScalarSubquery(Box<SelectStmt>),
    Collate {
        expr: Box<Expr>,
        collation: String,
    },
    AtTimeZone {
        expr: Box<Expr>,
        tz: Box<Expr>,
    },
    IsNull(Box<Expr>),
    IsNotNull(Box<Expr>),
    Not(Box<Expr>),
    Star,
    Tuple(Vec<Expr>),
    Cast {
        expr: Box<Expr>,
        pg_type: PgType,
    },
    Extract {
        field: ExtractField,
        source: Box<Expr>,
    },
    Excluded(String),
    TableRow(String),
    Currval {
        schema: Option<String>,
        table: String,
        column: String,
    },
    Func(Box<FuncExpr>),
    /// Transparent provenance wrapper carrying ORM sugar metadata (invisible to SQL/ShapeHash).
    Annotated {
        expr: Box<Expr>,
        origin: ExprOrigin,
    },
}

impl Expr {
    /// Unwrap any outer `Expr::Annotated` provenance layers.
    pub fn peel(&self) -> &Self {
        let mut cur = self;
        while let Self::Annotated { expr, .. } = cur {
            cur = expr;
        }
        cur
    }

    /// Collect every distinct table qualifier referenced by `Column` or `TableRow` leaves.
    pub fn referenced_tables(&self) -> Vec<String> {
        let mut out = Vec::new();
        self.collect_tables(&mut out);
        out
    }

    fn collect_tables(&self, out: &mut Vec<String>) {
        struct TableCollector<'a>(&'a mut Vec<String>);
        impl crate::visit::AstVisitor for TableCollector<'_> {
            type Break = ();
            fn visit_expr(&mut self, expr: &Expr) -> crate::visit::WalkAction {
                if let Expr::Column { table: Some(t), .. }
                | Expr::TableRow(t)
                | Expr::QualifiedStar(t) = expr
                {
                    if !self.0.iter().any(|existing| existing == t) {
                        self.0.push(t.clone());
                    }
                }
                crate::visit::WalkAction::Continue
            }
        }
        let _ = crate::visit::walk_expr(self, &mut TableCollector(out));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::error::CompileError;

    fn col(table: &str, name: &str) -> Expr {
        Expr::Column {
            table: Some(table.to_owned()),
            name: name.to_owned(),
        }
    }

    #[test]
    fn expr_referenced_tables_collects_distinct_qualifiers() -> Result<(), CompileError> {
        let complex = Expr::Tuple(vec![
            Expr::Binary {
                left: Box::new(col("room_assignment", "room_id")),
                op: BinOp::Eq,
                right: Box::new(col("room", "room_id")),
            },
            Expr::Not(Box::new(Expr::IsNull(Box::new(Expr::TableRow(
                "room_assignment".to_owned(),
            ))))),
            Expr::Between {
                expr: Box::new(col("booking", "stay")),
                low: Box::new(Expr::Param {
                    value: Value::Int4(1),
                    pg_type: PgType::Int4,
                }),
                high: Box::new(col("dormitory", "dormitory_id")),
                negated: false,
            },
            Expr::Case {
                whens: vec![(
                    Expr::Column {
                        table: None,
                        name: "flag".to_owned(),
                    },
                    col("guest", "guest_id"),
                )],
                else_expr: Some(Box::new(Expr::Func(Box::new(FuncExpr {
                    name: FuncName::parse("coalesce")?,
                    args: vec![col("region", "region_id")],
                    distinct: false,
                    order_by: Vec::new(),
                    within_group: Vec::new(),
                    filter: Some(Box::new(col("payment", "payment_id"))),
                    over: None,
                })))),
            },
            Expr::UnaryMinus(Box::new(Expr::QualifiedStar("charge".to_owned()))),
            Expr::InList {
                expr: Box::new(col("invoice", "invoice_id")),
                list: vec![Expr::Null, col("stay", "stay_id")],
                negated: false,
            },
        ]);
        assert_eq!(
            complex.referenced_tables(),
            vec![
                "room_assignment",
                "room",
                "booking",
                "dormitory",
                "guest",
                "region",
                "payment",
                "charge",
                "invoice",
                "stay",
            ]
        );
        Ok(())
    }
}
