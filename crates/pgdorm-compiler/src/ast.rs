//! Concrete, cloneable PostgreSQL expression and statement AST.

use pgdorm_ir::{PgType, Value};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum BinOp {
    Eq,
    Ne,
    Lt,
    Le,
    Gt,
    Ge,
    And,
    Or,
}

impl BinOp {
    pub const fn as_sql(self) -> &'static str {
        match self {
            BinOp::Eq => "=",
            BinOp::Ne => "<>",
            BinOp::Lt => "<",
            BinOp::Le => "<=",
            BinOp::Gt => ">",
            BinOp::Ge => ">=",
            BinOp::And => "AND",
            BinOp::Or => "OR",
        }
    }

    pub const fn precedence(self) -> u8 {
        match self {
            BinOp::Or => 1,
            BinOp::And => 2,
            BinOp::Eq | BinOp::Ne | BinOp::Lt | BinOp::Le | BinOp::Gt | BinOp::Ge => 3,
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub enum Expr {
    Column {
        name: String,
    },
    Param {
        value: Value,
        pg_type: PgType,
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
    IsNull(Box<Expr>),
    IsNotNull(Box<Expr>),
    Not(Box<Expr>),
}

#[derive(Debug, Clone, PartialEq)]
pub struct OrderBy {
    pub column: String,
    pub descending: bool,
    pub nulls_last: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub struct SelectStmt {
    pub schema: Option<String>,
    pub table: String,
    pub columns: Vec<String>,
    pub filter: Option<Expr>,
    pub order_by: Vec<OrderBy>,
    pub limit: Option<i64>,
    pub tag: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct InsertStmt {
    pub schema: Option<String>,
    pub table: String,
    pub columns: Vec<String>,
    pub values: Vec<(Value, PgType)>,
    pub returning: Vec<String>,
    pub tag: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct InsertManyStmt {
    pub schema: Option<String>,
    pub table: String,
    pub columns: Vec<String>,
    pub column_types: Vec<PgType>,
    /// Columnar arrays: `column_arrays[col_idx][row_idx]`.
    pub column_arrays: Vec<Vec<Value>>,
    pub returning: Vec<String>,
    pub tag: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct UpdateStmt {
    pub schema: Option<String>,
    pub table: String,
    pub sets: Vec<(String, Value, PgType)>,
    pub filter: Option<Expr>,
    pub returning: Vec<String>,
    pub tag: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct DeleteStmt {
    pub schema: Option<String>,
    pub table: String,
    pub filter: Option<Expr>,
    pub returning: Vec<String>,
    pub tag: Option<String>,
}
