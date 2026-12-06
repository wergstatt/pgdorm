//! Binary operators and SQL identifier validation for the expression AST.

use crate::ast::sql_enum;
use crate::error::CompileError;

sql_enum! {
    /// Closed set of PostgreSQL `EXTRACT(<field> FROM ...)` keywords.
    pub enum ExtractField {
        Century => "CENTURY",
        Day => "DAY",
        Decade => "DECADE",
        Dow => "DOW",
        Doy => "DOY",
        Epoch => "EPOCH",
        Hour => "HOUR",
        Isodow => "ISODOW",
        Isoyear => "ISOYEAR",
        Julian => "JULIAN",
        Microseconds => "MICROSECONDS",
        Millennium => "MILLENNIUM",
        Milliseconds => "MILLISECONDS",
        Minute => "MINUTE",
        Month => "MONTH",
        Quarter => "QUARTER",
        Second => "SECOND",
        Timezone => "TIMEZONE",
        TimezoneHour => "TIMEZONE_HOUR",
        TimezoneMinute => "TIMEZONE_MINUTE",
        Week => "WEEK",
        Year => "YEAR",
    }
}

impl std::str::FromStr for ExtractField {
    type Err = CompileError;

    fn from_str(raw: &str) -> Result<Self, Self::Err> {
        match raw.trim().to_ascii_uppercase().as_str() {
            "CENTURY" => Ok(Self::Century),
            "DAY" => Ok(Self::Day),
            "DECADE" => Ok(Self::Decade),
            "DOW" => Ok(Self::Dow),
            "DOY" => Ok(Self::Doy),
            "EPOCH" => Ok(Self::Epoch),
            "HOUR" => Ok(Self::Hour),
            "ISODOW" => Ok(Self::Isodow),
            "ISOYEAR" => Ok(Self::Isoyear),
            "JULIAN" => Ok(Self::Julian),
            "MICROSECONDS" => Ok(Self::Microseconds),
            "MILLENNIUM" => Ok(Self::Millennium),
            "MILLISECONDS" => Ok(Self::Milliseconds),
            "MINUTE" => Ok(Self::Minute),
            "MONTH" => Ok(Self::Month),
            "QUARTER" => Ok(Self::Quarter),
            "SECOND" => Ok(Self::Second),
            "TIMEZONE" => Ok(Self::Timezone),
            "TIMEZONE_HOUR" => Ok(Self::TimezoneHour),
            "TIMEZONE_MINUTE" => Ok(Self::TimezoneMinute),
            "WEEK" => Ok(Self::Week),
            "YEAR" => Ok(Self::Year),
            _ => Err(CompileError::InvalidExtractField {
                raw: raw.to_owned(),
            }),
        }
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

sql_enum! {
    pub enum BinOp {
        Eq => "=",
        Ne => "<>",
        IsDistinctFrom => "IS DISTINCT FROM",
        IsNotDistinctFrom => "IS NOT DISTINCT FROM",
        Lt => "<",
        Le => "<=",
        Gt => ">",
        Ge => ">=",
        Like => "LIKE",
        NotLike => "NOT LIKE",
        ILike => "ILIKE",
        NotILike => "NOT ILIKE",
        Regex => "~",
        IRegex => "~*",
        NotRegex => "!~",
        NotIRegex => "!~*",
        And => "AND",
        Or => "OR",
        Overlaps => "&&",
        Contains => "@>",
        ContainedBy => "<@",
        Concat => "||",
        JsonGet => "->",
        JsonText => "->>",
        JsonPath => "#>",
        JsonPathText => "#>>",
        JsonHasKey => "?",
        JsonHasAny => "?|",
        JsonHasAll => "?&",
        JsonMinus => "-",
        JsonMinusPath => "#-",
        JsonPathExists => "@?",
        TsMatch => "@@",
        Add => "+",
        Sub => "-",
        Mul => "*",
        Div => "/",
        Mod => "%",
    }
}

impl BinOp {
    pub const fn precedence(self) -> u8 {
        match self {
            BinOp::Or => 1,
            BinOp::And => 2,
            BinOp::IsDistinctFrom | BinOp::IsNotDistinctFrom => 3,
            BinOp::Eq | BinOp::Ne | BinOp::Lt | BinOp::Le | BinOp::Gt | BinOp::Ge => 4,
            BinOp::Like | BinOp::NotLike | BinOp::ILike | BinOp::NotILike => 5,
            BinOp::Overlaps
            | BinOp::Contains
            | BinOp::ContainedBy
            | BinOp::Concat
            | BinOp::Regex
            | BinOp::IRegex
            | BinOp::NotRegex
            | BinOp::NotIRegex
            | BinOp::JsonGet
            | BinOp::JsonText
            | BinOp::JsonPath
            | BinOp::JsonPathText
            | BinOp::JsonHasKey
            | BinOp::JsonHasAny
            | BinOp::JsonHasAll
            | BinOp::JsonMinus
            | BinOp::JsonMinusPath
            | BinOp::JsonPathExists
            | BinOp::TsMatch => 6,
            BinOp::Add | BinOp::Sub => 7,
            BinOp::Mul | BinOp::Div | BinOp::Mod => 8,
        }
    }

    /// Comparison operators in PostgreSQL are non-associative (`(a = b) = c` requires parens).
    pub const fn is_non_associative(self) -> bool {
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
