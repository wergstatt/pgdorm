//! Typed schema enums: referential actions, index methods/orders, temp modes, and partitioning.

use crate::ident::quote_ident;
use crate::IrError;

/// Referential action for `ON DELETE` / `ON UPDATE` (including PG 15 `SET NULL (col, ...)`).
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum ReferentialAction {
    NoAction,
    Restrict,
    Cascade,
    SetDefault,
    /// Empty `Vec` => `SET NULL`; non-empty => PostgreSQL 15+ `SET NULL ("col1", ...)`.
    SetNull(Vec<String>),
}

impl ReferentialAction {
    /// Parse an `ON DELETE` / `ON UPDATE` action from either snake_case (`"set_null"`, `"no_action"`)
    /// or canonical SQL (`"SET NULL"`, `"NO ACTION"`, `"SET NULL (col1, col2)"`).
    pub fn parse(raw: &str, columns: Vec<String>) -> Result<Self, IrError> {
        let trimmed = raw.trim();
        let upper = trimmed.to_ascii_uppercase();
        if let Some(rest) = upper
            .strip_prefix("SET NULL")
            .or_else(|| upper.strip_prefix("SET_NULL"))
        {
            if rest.trim().is_empty() {
                return Ok(Self::SetNull(columns));
            }
            let orig_rest = trimmed[8..].trim();
            if let Some(inner) = orig_rest
                .strip_prefix('(')
                .and_then(|s| s.strip_suffix(')'))
            {
                let parsed: Vec<String> = inner
                    .split(',')
                    .map(|c| {
                        let c = c.trim();
                        if c.starts_with('"') && c.ends_with('"') && c.len() >= 2 {
                            c[1..c.len() - 1].replace("\"\"", "\"")
                        } else {
                            c.to_owned()
                        }
                    })
                    .filter(|c| !c.is_empty())
                    .collect();
                if !parsed.is_empty() {
                    return Ok(Self::SetNull(parsed));
                }
            }
        }
        match upper.as_str() {
            "NO ACTION" | "NO_ACTION" => Ok(Self::NoAction),
            "RESTRICT" => Ok(Self::Restrict),
            "CASCADE" => Ok(Self::Cascade),
            "SET DEFAULT" | "SET_DEFAULT" => Ok(Self::SetDefault),
            _ => Err(IrError::InvalidReferentialAction {
                raw: raw.to_owned(),
            }),
        }
    }

    pub fn to_sql(&self) -> String {
        match self {
            ReferentialAction::NoAction => "NO ACTION".to_string(),
            ReferentialAction::Restrict => "RESTRICT".to_string(),
            ReferentialAction::Cascade => "CASCADE".to_string(),
            ReferentialAction::SetDefault => "SET DEFAULT".to_string(),
            ReferentialAction::SetNull(cols) if cols.is_empty() => "SET NULL".to_string(),
            ReferentialAction::SetNull(cols) => {
                let quoted: Vec<String> = cols.iter().map(|c| quote_ident(c)).collect();
                format!("SET NULL ({})", quoted.join(", "))
            }
        }
    }

    pub fn short_label(&self) -> String {
        match self {
            ReferentialAction::NoAction => "no action".to_string(),
            ReferentialAction::Restrict => "restrict".to_string(),
            ReferentialAction::Cascade => "cascade".to_string(),
            ReferentialAction::SetDefault => "set default".to_string(),
            ReferentialAction::SetNull(cols) if cols.is_empty() => "set null".to_string(),
            ReferentialAction::SetNull(cols) => format!("set null({})", cols.join(",")),
        }
    }
}

/// PostgreSQL index access method (`USING <method>`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
pub enum IndexMethod {
    #[default]
    Btree,
    Gin,
    Gist,
    Brin,
    Hash,
}

impl IndexMethod {
    pub fn as_sql(&self) -> &'static str {
        match self {
            IndexMethod::Btree => "btree",
            IndexMethod::Gin => "gin",
            IndexMethod::Gist => "gist",
            IndexMethod::Brin => "brin",
            IndexMethod::Hash => "hash",
        }
    }

    pub fn parse(raw: &str) -> Option<Self> {
        match raw.to_ascii_lowercase().as_str() {
            "btree" => Some(IndexMethod::Btree),
            "gin" => Some(IndexMethod::Gin),
            "gist" => Some(IndexMethod::Gist),
            "brin" => Some(IndexMethod::Brin),
            "hash" => Some(IndexMethod::Hash),
            _ => None,
        }
    }
}

/// Column sort order for a PostgreSQL B-tree index key.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
pub enum IndexColumnOrder {
    #[default]
    Asc,
    Desc,
    AscNullsFirst,
    AscNullsLast,
    DescNullsFirst,
    DescNullsLast,
}

impl IndexColumnOrder {
    pub const fn as_sql(self) -> &'static str {
        match self {
            Self::Asc => "",
            Self::Desc => "DESC",
            Self::AscNullsFirst => "ASC NULLS FIRST",
            Self::AscNullsLast => "ASC NULLS LAST",
            Self::DescNullsFirst => "DESC NULLS FIRST",
            Self::DescNullsLast => "DESC NULLS LAST",
        }
    }
}

impl std::str::FromStr for IndexColumnOrder {
    type Err = IrError;

    fn from_str(raw: &str) -> Result<Self, Self::Err> {
        let norm = raw.trim().to_ascii_uppercase().replace('_', " ");
        match norm.as_str() {
            "" | "ASC" => Ok(Self::Asc),
            "DESC" => Ok(Self::Desc),
            "ASC NULLS FIRST" => Ok(Self::AscNullsFirst),
            "ASC NULLS LAST" => Ok(Self::AscNullsLast),
            "DESC NULLS FIRST" => Ok(Self::DescNullsFirst),
            "DESC NULLS LAST" => Ok(Self::DescNullsLast),
            _ => Err(IrError::InvalidIndexColumnOrder {
                raw: raw.to_owned(),
            }),
        }
    }
}

/// PostgreSQL `pg_temp` table lifecycle (`ON COMMIT DELETE ROWS` vs `ON COMMIT DROP`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum TempMode {
    DeleteRows,
    Drop,
}

/// PostgreSQL declarative partitioning strategy (`PARTITION BY RANGE | LIST | HASH`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum PartitionStrategy {
    Range,
    List,
    Hash,
}

impl PartitionStrategy {
    pub const fn as_sql(self) -> &'static str {
        match self {
            PartitionStrategy::Range => "RANGE",
            PartitionStrategy::List => "LIST",
            PartitionStrategy::Hash => "HASH",
        }
    }
}

impl std::str::FromStr for PartitionStrategy {
    type Err = IrError;

    fn from_str(raw: &str) -> Result<Self, Self::Err> {
        match raw.trim().to_ascii_uppercase().as_str() {
            "RANGE" => Ok(Self::Range),
            "LIST" => Ok(Self::List),
            "HASH" => Ok(Self::Hash),
            _ => Err(IrError::InvalidPartitionStrategy {
                raw: raw.to_owned(),
            }),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PartitionSpec {
    pub strategy: PartitionStrategy,
    pub columns: Vec<String>,
}
