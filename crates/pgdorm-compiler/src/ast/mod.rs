//! Concrete, cloneable PostgreSQL expression and statement AST.

use crate::error::CompileError;

mod dml;
mod expr;
mod select;

pub use dml::{
    DeleteStmt, FromTable, InsertFromSelectStmt, InsertManyStmt, InsertStmt, InsertValue, LockMode,
    MergeAction, MergeClause, MergeMatchKind, MergeReturningItem, MergeSource, MergeStmt,
    MergeValue, OnConflict, OnConflictAction, ReturningItem, TruncateStmt, UpdateStmt, UpdateValue,
};
pub use expr::{
    DmlOrigin, Expr, ExprOrigin, FrameBound, FrameUnits, FuncExpr, JoinOrigin, SqlKeyword,
    TableFilterKind, WindowFrame, WindowSpec,
};
pub use select::{
    FromSource, GroupByItem, JoinClause, JoinCondition, JoinKind, OrderBy, RowLock, RowLockWait,
    SelectColumn, SelectItem, SelectStmt, UnnestTable,
};

macro_rules! sql_enum {
    (
        $(#[$meta:meta])*
        pub enum $name:ident {
            $($variant:ident => $sql:literal),* $(,)?
        }
    ) => {
        $(#[$meta])*
        #[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
        pub enum $name {
            $($variant,)*
        }

        impl $name {
            pub const fn as_sql(self) -> &'static str {
                match self {
                    $($name::$variant => $sql,)*
                }
            }
        }
    };
    (
        $(#[$meta:meta])*
        pub enum $name:ident {
            $($variant:ident => ($key:literal, $sql:literal)),* $(,)?
        }
    ) => {
        $(#[$meta])*
        #[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
        pub enum $name {
            $($variant,)*
        }

        impl $name {
            pub const fn as_sql(self) -> &'static str {
                match self {
                    $($name::$variant => $sql,)*
                }
            }

            pub fn from_key(key: &str) -> Option<Self> {
                match key {
                    $($key => Some($name::$variant),)*
                    _ => None,
                }
            }
        }
    };
}
pub(crate) use sql_enum;

sql_enum! {
    /// Closed set of PostgreSQL `EXTRACT(<field> FROM ...)` keywords.
    pub enum ExtractField {
        Century => ("CENTURY", "CENTURY"),
        Day => ("DAY", "DAY"),
        Decade => ("DECADE", "DECADE"),
        Dow => ("DOW", "DOW"),
        Doy => ("DOY", "DOY"),
        Epoch => ("EPOCH", "EPOCH"),
        Hour => ("HOUR", "HOUR"),
        Isodow => ("ISODOW", "ISODOW"),
        Isoyear => ("ISOYEAR", "ISOYEAR"),
        Julian => ("JULIAN", "JULIAN"),
        Microseconds => ("MICROSECONDS", "MICROSECONDS"),
        Millennium => ("MILLENNIUM", "MILLENNIUM"),
        Milliseconds => ("MILLISECONDS", "MILLISECONDS"),
        Minute => ("MINUTE", "MINUTE"),
        Month => ("MONTH", "MONTH"),
        Quarter => ("QUARTER", "QUARTER"),
        Second => ("SECOND", "SECOND"),
        Timezone => ("TIMEZONE", "TIMEZONE"),
        TimezoneHour => ("TIMEZONE_HOUR", "TIMEZONE_HOUR"),
        TimezoneMinute => ("TIMEZONE_MINUTE", "TIMEZONE_MINUTE"),
        Week => ("WEEK", "WEEK"),
        Year => ("YEAR", "YEAR"),
    }
}

impl std::str::FromStr for ExtractField {
    type Err = CompileError;

    fn from_str(raw: &str) -> Result<Self, Self::Err> {
        Self::from_key(raw.trim().to_ascii_uppercase().as_str()).ok_or_else(|| {
            CompileError::InvalidExtractField {
                raw: raw.to_owned(),
            }
        })
    }
}

/// Validated PostgreSQL function name (`func` or `schema.func`).
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct FuncName(String);

impl FuncName {
    pub fn parse(name: impl Into<String>) -> Result<Self, CompileError> {
        let name = name.into();
        validate_func_name(&name)?;
        Ok(Self(name))
    }

    pub fn now() -> Self {
        Self("now".to_owned())
    }

    pub(crate) fn known_builtin(name: &'static str) -> Self {
        Self(name.to_owned())
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl std::str::FromStr for FuncName {
    type Err = CompileError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        Self::parse(s)
    }
}

impl std::fmt::Display for FuncName {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum BinOp {
    Eq,
    Ne,
    IsDistinctFrom,
    IsNotDistinctFrom,
    Lt,
    Le,
    Gt,
    Ge,
    Like,
    NotLike,
    ILike,
    NotILike,
    Regex,
    IRegex,
    NotRegex,
    NotIRegex,
    And,
    Or,
    Overlaps,
    Contains,
    ContainedBy,
    JsonGet,
    JsonGetText,
    JsonHasKey,
    JsonHasAnyKey,
    JsonHasAllKeys,
    InetContainedBy,
    InetContainedByOrEq,
    InetContains,
    InetContainsOrEq,
    Concat,
    TsMatch,
    Add,
    Sub,
    Mul,
    Div,
    Mod,
    Custom(String),
}

impl BinOp {
    pub fn as_sql(&self) -> &str {
        match self {
            BinOp::Eq => "=",
            BinOp::Ne => "<>",
            BinOp::IsDistinctFrom => "IS DISTINCT FROM",
            BinOp::IsNotDistinctFrom => "IS NOT DISTINCT FROM",
            BinOp::Lt => "<",
            BinOp::Le => "<=",
            BinOp::Gt => ">",
            BinOp::Ge => ">=",
            BinOp::Like => "LIKE",
            BinOp::NotLike => "NOT LIKE",
            BinOp::ILike => "ILIKE",
            BinOp::NotILike => "NOT ILIKE",
            BinOp::Regex => "~",
            BinOp::IRegex => "~*",
            BinOp::NotRegex => "!~",
            BinOp::NotIRegex => "!~*",
            BinOp::And => "AND",
            BinOp::Or => "OR",
            BinOp::Overlaps => "&&",
            BinOp::Contains => "@>",
            BinOp::ContainedBy => "<@",
            BinOp::JsonGet => "->",
            BinOp::JsonGetText => "->>",
            BinOp::JsonHasKey => "?",
            BinOp::JsonHasAnyKey => "?|",
            BinOp::JsonHasAllKeys => "?&",
            BinOp::InetContainedBy => "<<",
            BinOp::InetContainedByOrEq => "<<=",
            BinOp::InetContains => ">>",
            BinOp::InetContainsOrEq => ">>=",
            BinOp::Concat => "||",
            BinOp::TsMatch => "@@",
            BinOp::Add => "+",
            BinOp::Sub => "-",
            BinOp::Mul => "*",
            BinOp::Div => "/",
            BinOp::Mod => "%",
            BinOp::Custom(sym) => sym.as_str(),
        }
    }

    pub fn from_key(key: &str) -> Option<Self> {
        match key {
            "=" => Some(BinOp::Eq),
            "<>" => Some(BinOp::Ne),
            "IS DISTINCT FROM" => Some(BinOp::IsDistinctFrom),
            "IS NOT DISTINCT FROM" => Some(BinOp::IsNotDistinctFrom),
            "<" => Some(BinOp::Lt),
            "<=" => Some(BinOp::Le),
            ">" => Some(BinOp::Gt),
            ">=" => Some(BinOp::Ge),
            "LIKE" => Some(BinOp::Like),
            "NOT LIKE" => Some(BinOp::NotLike),
            "ILIKE" => Some(BinOp::ILike),
            "NOT ILIKE" => Some(BinOp::NotILike),
            "~" => Some(BinOp::Regex),
            "~*" => Some(BinOp::IRegex),
            "!~" => Some(BinOp::NotRegex),
            "!~*" => Some(BinOp::NotIRegex),
            "AND" => Some(BinOp::And),
            "OR" => Some(BinOp::Or),
            "&&" => Some(BinOp::Overlaps),
            "@>" => Some(BinOp::Contains),
            "<@" => Some(BinOp::ContainedBy),
            "->" => Some(BinOp::JsonGet),
            "->>" => Some(BinOp::JsonGetText),
            "?" => Some(BinOp::JsonHasKey),
            "?|" => Some(BinOp::JsonHasAnyKey),
            "?&" => Some(BinOp::JsonHasAllKeys),
            "<<" => Some(BinOp::InetContainedBy),
            "<<=" => Some(BinOp::InetContainedByOrEq),
            ">>" => Some(BinOp::InetContains),
            ">>=" => Some(BinOp::InetContainsOrEq),
            "||" => Some(BinOp::Concat),
            "@@" => Some(BinOp::TsMatch),
            "+" => Some(BinOp::Add),
            "-" => Some(BinOp::Sub),
            "*" => Some(BinOp::Mul),
            "/" => Some(BinOp::Div),
            "%" => Some(BinOp::Mod),
            _ => None,
        }
    }

    /// Construct a validated custom PostgreSQL operator (`BinOp::Custom`).
    pub fn custom(symbol: impl Into<String>) -> Result<Self, CompileError> {
        let symbol = symbol.into();
        pgdorm_ir::validate_pg_operator(&symbol).map_err(|_| CompileError::InvalidOperator {
            raw: symbol.clone(),
        })?;
        Ok(BinOp::Custom(symbol))
    }

    pub fn precedence(&self) -> u8 {
        match self {
            BinOp::Or => 1,
            BinOp::And => 2,
            BinOp::IsDistinctFrom | BinOp::IsNotDistinctFrom => 3,
            BinOp::Eq | BinOp::Ne | BinOp::Lt | BinOp::Le | BinOp::Gt | BinOp::Ge => 4,
            BinOp::Like | BinOp::NotLike | BinOp::ILike | BinOp::NotILike => 5,
            BinOp::Overlaps
            | BinOp::Contains
            | BinOp::ContainedBy
            | BinOp::JsonGet
            | BinOp::JsonGetText
            | BinOp::JsonHasKey
            | BinOp::JsonHasAnyKey
            | BinOp::JsonHasAllKeys
            | BinOp::InetContainedBy
            | BinOp::InetContainedByOrEq
            | BinOp::InetContains
            | BinOp::InetContainsOrEq
            | BinOp::Concat
            | BinOp::Regex
            | BinOp::IRegex
            | BinOp::NotRegex
            | BinOp::NotIRegex
            | BinOp::TsMatch
            | BinOp::Custom(_) => 6,
            BinOp::Add | BinOp::Sub => 7,
            BinOp::Mul | BinOp::Div | BinOp::Mod => 8,
        }
    }

    /// Comparison operators in PostgreSQL are non-associative (`(a = b) = c` requires parens).
    pub fn is_non_associative(&self) -> bool {
        matches!(
            self,
            BinOp::Eq
                | BinOp::Ne
                | BinOp::Lt
                | BinOp::Le
                | BinOp::Gt
                | BinOp::Ge
                | BinOp::IsDistinctFrom
                | BinOp::IsNotDistinctFrom
        )
    }
}

/// Validate a PostgreSQL function name as 1 or 2 dot-separated ASCII SQL identifiers.
pub fn validate_func_name(name: &str) -> Result<(), CompileError> {
    if name.is_empty() {
        return Err(CompileError::EmptyFuncName);
    }
    let parts: Vec<&str> = name.split('.').collect();
    if parts.len() > 2 {
        return Err(CompileError::InvalidFuncName {
            name: name.to_owned(),
            reason: "expected `func` or `schema.func`",
        });
    }
    for part in parts {
        let mut chars = part.chars();
        let Some(first) = chars.next() else {
            return Err(CompileError::InvalidFuncName {
                name: name.to_owned(),
                reason: "empty segment",
            });
        };
        if !(first.is_ascii_alphabetic() || first == '_') {
            return Err(CompileError::InvalidFuncName {
                name: name.to_owned(),
                reason: "must start with ASCII letter or `_`",
            });
        }
        if !chars.all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '$') {
            return Err(CompileError::InvalidFuncName {
                name: name.to_owned(),
                reason: "contains forbidden characters",
            });
        }
    }
    Ok(())
}
