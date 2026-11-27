//! PostgreSQL-native scalar, range, and array type metadata + built-in OIDs.

/// PostgreSQL built-in OIDs (from `pg_type.dat`).
pub mod oid {
    pub const BOOL: u32 = 16;
    pub const BYTEA: u32 = 17;
    pub const INT8: u32 = 20;
    pub const INT2: u32 = 21;
    pub const INT4: u32 = 23;
    pub const TEXT: u32 = 25;
    pub const FLOAT8: u32 = 701;
    pub const TIMESTAMPTZ: u32 = 1184;
    pub const NUMERIC: u32 = 1700;
    pub const UUID: u32 = 2950;
    pub const JSONB: u32 = 3802;

    // Built-in range OIDs
    pub const INT4RANGE: u32 = 3904;
    pub const TSTZRANGE: u32 = 3910;
    pub const INT8RANGE: u32 = 3926;

    // Built-in 1D array OIDs
    pub const BOOL_ARRAY: u32 = 1000;
    pub const BYTEA_ARRAY: u32 = 1001;
    pub const INT2_ARRAY: u32 = 1005;
    pub const INT4_ARRAY: u32 = 1007;
    pub const TEXT_ARRAY: u32 = 1009;
    pub const INT8_ARRAY: u32 = 1016;
    pub const FLOAT8_ARRAY: u32 = 1022;
    pub const TIMESTAMPTZ_ARRAY: u32 = 1185;
    pub const NUMERIC_ARRAY: u32 = 1231;
    pub const UUID_ARRAY: u32 = 2951;
    pub const JSONB_ARRAY: u32 = 3807;
    pub const INT4RANGE_ARRAY: u32 = 3905;
    pub const TSTZRANGE_ARRAY: u32 = 3911;
    pub const INT8RANGE_ARRAY: u32 = 3927;
}

/// Element subtype for PostgreSQL built-in range types.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum RangeSubType {
    Int4,
    Int8,
    Timestamptz,
}

impl RangeSubType {
    pub const fn sql_name(self) -> &'static str {
        match self {
            RangeSubType::Int4 => "INT4RANGE",
            RangeSubType::Int8 => "INT8RANGE",
            RangeSubType::Timestamptz => "TSTZRANGE",
        }
    }

    pub const fn pg_oid(self) -> u32 {
        match self {
            RangeSubType::Int4 => oid::INT4RANGE,
            RangeSubType::Int8 => oid::INT8RANGE,
            RangeSubType::Timestamptz => oid::TSTZRANGE,
        }
    }

    pub const fn array_oid(self) -> u32 {
        match self {
            RangeSubType::Int4 => oid::INT4RANGE_ARRAY,
            RangeSubType::Int8 => oid::INT8RANGE_ARRAY,
            RangeSubType::Timestamptz => oid::TSTZRANGE_ARRAY,
        }
    }

    pub const fn elem_oid(self) -> u32 {
        match self {
            RangeSubType::Int4 => oid::INT4,
            RangeSubType::Int8 => oid::INT8,
            RangeSubType::Timestamptz => oid::TIMESTAMPTZ,
        }
    }

    pub const fn elem_pg_type(self) -> PgType {
        match self {
            RangeSubType::Int4 => PgType::Int4,
            RangeSubType::Int8 => PgType::Int8,
            RangeSubType::Timestamptz => PgType::Timestamptz,
        }
    }
}

/// PostgreSQL-native column/parameter types.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum PgType {
    Bool,
    Int2,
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
    Jsonb,
    Range(RangeSubType),
    Array(Box<PgType>),
}

impl PgType {
    /// Canonical PostgreSQL SQL type name for DDL and explicit casts.
    pub fn sql_name(&self) -> String {
        match self {
            PgType::Bool => "BOOLEAN".to_string(),
            PgType::Int2 => "SMALLINT".to_string(),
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
            PgType::Jsonb => "JSONB".to_string(),
            PgType::Range(sub) => sub.sql_name().to_string(),
            PgType::Array(inner) => format!("{}[]", inner.sql_name()),
        }
    }

    /// Built-in PostgreSQL wire OID for this type.
    pub fn pg_oid(&self) -> u32 {
        match self {
            PgType::Bool => oid::BOOL,
            PgType::Int2 => oid::INT2,
            PgType::Int4 => oid::INT4,
            PgType::Int8 => oid::INT8,
            PgType::Float8 => oid::FLOAT8,
            PgType::Text | PgType::Varchar(_) => oid::TEXT,
            PgType::Bytea => oid::BYTEA,
            PgType::Uuid => oid::UUID,
            PgType::Timestamptz => oid::TIMESTAMPTZ,
            PgType::Numeric { .. } => oid::NUMERIC,
            PgType::Jsonb => oid::JSONB,
            PgType::Range(sub) => sub.pg_oid(),
            PgType::Array(inner) => inner.array_oid(),
        }
    }

    /// Built-in PostgreSQL array OID for `self[]`.
    pub fn array_oid(&self) -> u32 {
        match self {
            PgType::Bool => oid::BOOL_ARRAY,
            PgType::Int2 => oid::INT2_ARRAY,
            PgType::Int4 => oid::INT4_ARRAY,
            PgType::Int8 => oid::INT8_ARRAY,
            PgType::Float8 => oid::FLOAT8_ARRAY,
            PgType::Text | PgType::Varchar(_) => oid::TEXT_ARRAY,
            PgType::Bytea => oid::BYTEA_ARRAY,
            PgType::Uuid => oid::UUID_ARRAY,
            PgType::Timestamptz => oid::TIMESTAMPTZ_ARRAY,
            PgType::Numeric { .. } => oid::NUMERIC_ARRAY,
            PgType::Jsonb => oid::JSONB_ARRAY,
            PgType::Range(sub) => sub.array_oid(),
            PgType::Array(_) => oid::TEXT_ARRAY,
        }
    }

    /// Map a built-in OID back to its `PgType`.
    pub fn from_oid(pg_oid: u32) -> Option<Self> {
        match pg_oid {
            oid::BOOL => Some(PgType::Bool),
            oid::INT2 => Some(PgType::Int2),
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
            oid::JSONB => Some(PgType::Jsonb),
            oid::INT4RANGE => Some(PgType::Range(RangeSubType::Int4)),
            oid::INT8RANGE => Some(PgType::Range(RangeSubType::Int8)),
            oid::TSTZRANGE => Some(PgType::Range(RangeSubType::Timestamptz)),
            oid::BOOL_ARRAY => Some(PgType::Array(Box::new(PgType::Bool))),
            oid::INT2_ARRAY => Some(PgType::Array(Box::new(PgType::Int2))),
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
            oid::JSONB_ARRAY => Some(PgType::Array(Box::new(PgType::Jsonb))),
            oid::INT4RANGE_ARRAY => {
                Some(PgType::Array(Box::new(PgType::Range(RangeSubType::Int4))))
            }
            oid::INT8RANGE_ARRAY => {
                Some(PgType::Array(Box::new(PgType::Range(RangeSubType::Int8))))
            }
            oid::TSTZRANGE_ARRAY => Some(PgType::Array(Box::new(PgType::Range(
                RangeSubType::Timestamptz,
            )))),
            _ => None,
        }
    }
}
