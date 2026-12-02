//! Binary operators and SQL identifier validation for the expression AST.

use crate::ast::sql_enum;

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
pub fn validate_func_name(name: &str) -> Result<(), String> {
    if name.is_empty() {
        return Err("SQL function name must be non-empty".into());
    }
    let parts: Vec<&str> = name.split('.').collect();
    if parts.len() > 2 {
        return Err(format!(
            "Invalid SQL function name {name:?}: expected `func` or `schema.func`"
        ));
    }
    for part in parts {
        let mut chars = part.chars();
        let Some(first) = chars.next() else {
            return Err(format!("Invalid SQL function name {name:?}: empty segment"));
        };
        if !(first.is_ascii_alphabetic() || first == '_') {
            return Err(format!(
                "Invalid SQL function identifier {name:?}: must start with ASCII letter or `_`"
            ));
        }
        if !chars.all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '$') {
            return Err(format!(
                "Invalid SQL function identifier {name:?}: contains forbidden characters"
            ));
        }
    }
    Ok(())
}
