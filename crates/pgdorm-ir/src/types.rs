//! PostgreSQL-native scalar and array type metadata + built-in OIDs.

/// PostgreSQL built-in OIDs (from `pg_type.dat`).
pub mod oid {
    pub const BOOL: u32 = 16;
    pub const BYTEA: u32 = 17;
    pub const INT8: u32 = 20;
    pub const INT4: u32 = 23;
    pub const TEXT: u32 = 25;
    pub const FLOAT8: u32 = 701;
    pub const TIMESTAMPTZ: u32 = 1184;
    pub const NUMERIC: u32 = 1700;
    pub const UUID: u32 = 2950;

    // Built-in 1D array OIDs
    pub const BOOL_ARRAY: u32 = 1000;
    pub const BYTEA_ARRAY: u32 = 1001;
    pub const INT4_ARRAY: u32 = 1007;
    pub const TEXT_ARRAY: u32 = 1009;
    pub const INT8_ARRAY: u32 = 1016;
    pub const FLOAT8_ARRAY: u32 = 1022;
    pub const TIMESTAMPTZ_ARRAY: u32 = 1185;
    pub const NUMERIC_ARRAY: u32 = 1231;
    pub const UUID_ARRAY: u32 = 2951;
}

/// PostgreSQL-native column/parameter types.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum PgType {
    Bool,
    Int4,
    Int8,
    Float8,
    Text,
    Varchar(u32),
    Bytea,
    Uuid,
    Timestamptz,
    Numeric {
        precision: Option<u16>,
        scale: Option<u16>,
    },
    Array(Box<PgType>),
}

impl PgType {
    /// Canonical PostgreSQL SQL type name for DDL and explicit casts.
    pub fn sql_name(&self) -> String {
        match self {
            PgType::Bool => "BOOLEAN".to_string(),
            PgType::Int4 => "INTEGER".to_string(),
            PgType::Int8 => "BIGINT".to_string(),
            PgType::Float8 => "DOUBLE PRECISION".to_string(),
            PgType::Text => "TEXT".to_string(),
            PgType::Varchar(n) => format!("VARCHAR({n})"),
            PgType::Bytea => "BYTEA".to_string(),
            PgType::Uuid => "UUID".to_string(),
            PgType::Timestamptz => "TIMESTAMPTZ".to_string(),
            PgType::Numeric {
                precision: Some(p),
                scale: Some(s),
            } => format!("NUMERIC({p}, {s})"),
            PgType::Numeric {
                precision: Some(p),
                scale: None,
            } => format!("NUMERIC({p})"),
            PgType::Numeric { .. } => "NUMERIC".to_string(),
            PgType::Array(inner) => format!("{}[]", inner.sql_name()),
        }
    }

    /// Built-in PostgreSQL wire OID for this type.
    pub fn pg_oid(&self) -> u32 {
        match self {
            PgType::Bool => oid::BOOL,
            PgType::Int4 => oid::INT4,
            PgType::Int8 => oid::INT8,
            PgType::Float8 => oid::FLOAT8,
            PgType::Text | PgType::Varchar(_) => oid::TEXT,
            PgType::Bytea => oid::BYTEA,
            PgType::Uuid => oid::UUID,
            PgType::Timestamptz => oid::TIMESTAMPTZ,
            PgType::Numeric { .. } => oid::NUMERIC,
            PgType::Array(inner) => inner.array_oid(),
        }
    }

    /// Built-in PostgreSQL array OID for `self[]`.
    pub fn array_oid(&self) -> u32 {
        match self {
            PgType::Bool => oid::BOOL_ARRAY,
            PgType::Int4 => oid::INT4_ARRAY,
            PgType::Int8 => oid::INT8_ARRAY,
            PgType::Float8 => oid::FLOAT8_ARRAY,
            PgType::Text | PgType::Varchar(_) => oid::TEXT_ARRAY,
            PgType::Bytea => oid::BYTEA_ARRAY,
            PgType::Uuid => oid::UUID_ARRAY,
            PgType::Timestamptz => oid::TIMESTAMPTZ_ARRAY,
            PgType::Numeric { .. } => oid::NUMERIC_ARRAY,
            PgType::Array(_) => oid::TEXT_ARRAY,
        }
    }

    /// Map a built-in element OID back to its `PgType`.
    pub fn from_oid(pg_oid: u32) -> Option<Self> {
        match pg_oid {
            oid::BOOL => Some(PgType::Bool),
            oid::INT4 => Some(PgType::Int4),
            oid::INT8 => Some(PgType::Int8),
            oid::FLOAT8 => Some(PgType::Float8),
            oid::TEXT => Some(PgType::Text),
            oid::BYTEA => Some(PgType::Bytea),
            oid::UUID => Some(PgType::Uuid),
            oid::TIMESTAMPTZ => Some(PgType::Timestamptz),
            oid::NUMERIC => Some(PgType::Numeric {
                precision: None,
                scale: None,
            }),
            oid::BOOL_ARRAY => Some(PgType::Array(Box::new(PgType::Bool))),
            oid::INT4_ARRAY => Some(PgType::Array(Box::new(PgType::Int4))),
            oid::INT8_ARRAY => Some(PgType::Array(Box::new(PgType::Int8))),
            oid::FLOAT8_ARRAY => Some(PgType::Array(Box::new(PgType::Float8))),
            oid::TEXT_ARRAY => Some(PgType::Array(Box::new(PgType::Text))),
            oid::BYTEA_ARRAY => Some(PgType::Array(Box::new(PgType::Bytea))),
            oid::UUID_ARRAY => Some(PgType::Array(Box::new(PgType::Uuid))),
            oid::TIMESTAMPTZ_ARRAY => Some(PgType::Array(Box::new(PgType::Timestamptz))),
            oid::NUMERIC_ARRAY => Some(PgType::Array(Box::new(PgType::Numeric {
                precision: None,
                scale: None,
            }))),
            _ => None,
        }
    }
}
