//! PostgreSQL-native scalar, range, and array type metadata + built-in OIDs.

/// PostgreSQL built-in OIDs (from `pg_type.dat`).
pub mod oid {
    pub const BOOL: u32 = 16;
    pub const BYTEA: u32 = 17;
    pub const INT8: u32 = 20;
    pub const INT2: u32 = 21;
    pub const INT4: u32 = 23;
    pub const TEXT: u32 = 25;
    pub const XID: u32 = 28;
    pub const CID: u32 = 29;
    pub const JSON: u32 = 114;
    pub const CIDR: u32 = 650;
    pub const FLOAT4: u32 = 700;
    pub const FLOAT8: u32 = 701;
    pub const INET: u32 = 869;
    pub const DATE: u32 = 1082;
    pub const TIME: u32 = 1083;
    pub const TIMESTAMP: u32 = 1114;
    pub const TIMESTAMPTZ: u32 = 1184;
    pub const INTERVAL: u32 = 1186;
    pub const NUMERIC: u32 = 1700;
    pub const RECORD: u32 = 2249;
    pub const RECORD_ARRAY: u32 = 2287;
    pub const UUID: u32 = 2950;
    pub const JSONB: u32 = 3802;

    // Built-in range OIDs
    pub const INT4RANGE: u32 = 3904;
    pub const TSTZRANGE: u32 = 3910;
    pub const DATERANGE: u32 = 3912;
    pub const INT8RANGE: u32 = 3926;

    // Built-in 1D array OIDs
    pub const JSON_ARRAY: u32 = 199;
    pub const BOOL_ARRAY: u32 = 1000;
    pub const BYTEA_ARRAY: u32 = 1001;
    pub const INT2_ARRAY: u32 = 1005;
    pub const INT4_ARRAY: u32 = 1007;
    pub const TEXT_ARRAY: u32 = 1009;
    pub const INT8_ARRAY: u32 = 1016;
    pub const FLOAT4_ARRAY: u32 = 1021;
    pub const FLOAT8_ARRAY: u32 = 1022;
    pub const INET_ARRAY: u32 = 1041;
    pub const TIMESTAMP_ARRAY: u32 = 1115;
    pub const DATE_ARRAY: u32 = 1182;
    pub const TIME_ARRAY: u32 = 1183;
    pub const TIMESTAMPTZ_ARRAY: u32 = 1185;
    pub const INTERVAL_ARRAY: u32 = 1187;
    pub const NUMERIC_ARRAY: u32 = 1231;
    pub const UUID_ARRAY: u32 = 2951;
    pub const JSONB_ARRAY: u32 = 3807;
    pub const INT4RANGE_ARRAY: u32 = 3905;
    pub const TSTZRANGE_ARRAY: u32 = 3911;
    pub const DATERANGE_ARRAY: u32 = 3913;
    pub const INT8RANGE_ARRAY: u32 = 3927;
}

/// Element subtype for PostgreSQL built-in range types.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum RangeSubType {
    Int4,
    Int8,
    Timestamptz,
    Date,
}

impl RangeSubType {
    pub const fn sql_name(self) -> &'static str {
        match self {
            RangeSubType::Int4 => "INT4RANGE",
            RangeSubType::Int8 => "INT8RANGE",
            RangeSubType::Timestamptz => "TSTZRANGE",
            RangeSubType::Date => "DATERANGE",
        }
    }

    pub const fn pg_oid(self) -> u32 {
        match self {
            RangeSubType::Int4 => oid::INT4RANGE,
            RangeSubType::Int8 => oid::INT8RANGE,
            RangeSubType::Timestamptz => oid::TSTZRANGE,
            RangeSubType::Date => oid::DATERANGE,
        }
    }

    pub const fn array_oid(self) -> u32 {
        match self {
            RangeSubType::Int4 => oid::INT4RANGE_ARRAY,
            RangeSubType::Int8 => oid::INT8RANGE_ARRAY,
            RangeSubType::Timestamptz => oid::TSTZRANGE_ARRAY,
            RangeSubType::Date => oid::DATERANGE_ARRAY,
        }
    }

    pub const fn elem_oid(self) -> u32 {
        match self {
            RangeSubType::Int4 => oid::INT4,
            RangeSubType::Int8 => oid::INT8,
            RangeSubType::Timestamptz => oid::TIMESTAMPTZ,
            RangeSubType::Date => oid::DATE,
        }
    }

    pub const fn elem_pg_type(self) -> PgType {
        match self {
            RangeSubType::Int4 => PgType::Int4,
            RangeSubType::Int8 => PgType::Int8,
            RangeSubType::Timestamptz => PgType::Timestamptz,
            RangeSubType::Date => PgType::Date,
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
    Float4,
    Float8,
    Text,
    Varchar(u32),
    Bytea,
    Uuid,
    Date,
    Time,
    Timestamp,
    Timestamptz,
    Interval,
    Numeric {
        precision: Option<u16>,
        scale: Option<u16>,
    },
    Json,
    Jsonb,
    Inet,
    Xid,
    Record,
    Range(RangeSubType),
    Array(Box<PgType>),
    Custom(String),
}

impl PgType {
    /// Canonical PostgreSQL SQL type name for DDL and explicit casts.
    pub fn sql_name(&self) -> String {
        match self {
            PgType::Bool => "BOOLEAN".to_string(),
            PgType::Int2 => "SMALLINT".to_string(),
            PgType::Int4 => "INTEGER".to_string(),
            PgType::Int8 => "BIGINT".to_string(),
            PgType::Float4 => "REAL".to_string(),
            PgType::Float8 => "DOUBLE PRECISION".to_string(),
            PgType::Text => "TEXT".to_string(),
            PgType::Varchar(n) => format!("VARCHAR({n})"),
            PgType::Bytea => "BYTEA".to_string(),
            PgType::Uuid => "UUID".to_string(),
            PgType::Date => "DATE".to_string(),
            PgType::Time => "TIME".to_string(),
            PgType::Timestamp => "TIMESTAMP".to_string(),
            PgType::Timestamptz => "TIMESTAMPTZ".to_string(),
            PgType::Interval => "INTERVAL".to_string(),
            PgType::Numeric {
                precision: Some(p),
                scale: Some(s),
            } => format!("NUMERIC({p}, {s})"),
            PgType::Numeric {
                precision: Some(p),
                scale: None,
            } => format!("NUMERIC({p})"),
            PgType::Numeric { .. } => "NUMERIC".to_string(),
            PgType::Json => "JSON".to_string(),
            PgType::Jsonb => "JSONB".to_string(),
            PgType::Inet => "INET".to_string(),
            PgType::Xid => "XID".to_string(),
            PgType::Record => "RECORD".to_string(),
            PgType::Range(sub) => sub.sql_name().to_string(),
            PgType::Array(inner) => format!("{}[]", inner.sql_name()),
            PgType::Custom(name) => name.clone(),
        }
    }

    /// Built-in PostgreSQL wire OID for this type (`0` = server-inferred for custom/extension types).
    pub fn pg_oid(&self) -> u32 {
        match self {
            PgType::Bool => oid::BOOL,
            PgType::Int2 => oid::INT2,
            PgType::Int4 => oid::INT4,
            PgType::Int8 => oid::INT8,
            PgType::Float4 => oid::FLOAT4,
            PgType::Float8 => oid::FLOAT8,
            PgType::Text | PgType::Varchar(_) => oid::TEXT,
            PgType::Bytea => oid::BYTEA,
            PgType::Uuid => oid::UUID,
            PgType::Date => oid::DATE,
            PgType::Time => oid::TIME,
            PgType::Timestamp => oid::TIMESTAMP,
            PgType::Timestamptz => oid::TIMESTAMPTZ,
            PgType::Interval => oid::INTERVAL,
            PgType::Numeric { .. } => oid::NUMERIC,
            PgType::Json => oid::JSON,
            PgType::Jsonb => oid::JSONB,
            PgType::Inet => oid::INET,
            PgType::Xid => oid::XID,
            PgType::Record => oid::RECORD,
            PgType::Range(sub) => sub.pg_oid(),
            PgType::Array(inner) => inner.array_oid(),
            PgType::Custom(_) => 0,
        }
    }

    /// Built-in PostgreSQL array OID for `self[]`.
    pub fn array_oid(&self) -> u32 {
        match self {
            PgType::Bool => oid::BOOL_ARRAY,
            PgType::Int2 => oid::INT2_ARRAY,
            PgType::Int4 => oid::INT4_ARRAY,
            PgType::Int8 => oid::INT8_ARRAY,
            PgType::Float4 => oid::FLOAT4_ARRAY,
            PgType::Float8 => oid::FLOAT8_ARRAY,
            PgType::Text | PgType::Varchar(_) => oid::TEXT_ARRAY,
            PgType::Bytea => oid::BYTEA_ARRAY,
            PgType::Uuid => oid::UUID_ARRAY,
            PgType::Date => oid::DATE_ARRAY,
            PgType::Time => oid::TIME_ARRAY,
            PgType::Timestamp => oid::TIMESTAMP_ARRAY,
            PgType::Timestamptz => oid::TIMESTAMPTZ_ARRAY,
            PgType::Interval => oid::INTERVAL_ARRAY,
            PgType::Numeric { .. } => oid::NUMERIC_ARRAY,
            PgType::Json => oid::JSON_ARRAY,
            PgType::Jsonb => oid::JSONB_ARRAY,
            PgType::Inet => oid::INET_ARRAY,
            PgType::Xid => oid::INT4_ARRAY,
            PgType::Record => oid::RECORD_ARRAY,
            PgType::Range(sub) => sub.array_oid(),
            PgType::Array(_) | PgType::Custom(_) => oid::TEXT_ARRAY,
        }
    }

    /// Map a built-in OID back to its `PgType`.
    pub fn from_oid(pg_oid: u32) -> Option<Self> {
        match pg_oid {
            oid::BOOL => Some(PgType::Bool),
            oid::INT2 => Some(PgType::Int2),
            oid::INT4 => Some(PgType::Int4),
            oid::INT8 => Some(PgType::Int8),
            oid::FLOAT4 => Some(PgType::Float4),
            oid::FLOAT8 => Some(PgType::Float8),
            oid::TEXT => Some(PgType::Text),
            oid::BYTEA => Some(PgType::Bytea),
            oid::UUID => Some(PgType::Uuid),
            oid::DATE => Some(PgType::Date),
            oid::TIME => Some(PgType::Time),
            oid::TIMESTAMP => Some(PgType::Timestamp),
            oid::TIMESTAMPTZ => Some(PgType::Timestamptz),
            oid::INTERVAL => Some(PgType::Interval),
            oid::NUMERIC => Some(PgType::Numeric {
                precision: None,
                scale: None,
            }),
            oid::JSON => Some(PgType::Json),
            oid::JSONB => Some(PgType::Jsonb),
            oid::INET | oid::CIDR => Some(PgType::Inet),
            oid::XID => Some(PgType::Xid),
            oid::RECORD => Some(PgType::Record),
            oid::RECORD_ARRAY => Some(PgType::Array(Box::new(PgType::Record))),
            oid::INT4RANGE => Some(PgType::Range(RangeSubType::Int4)),
            oid::INT8RANGE => Some(PgType::Range(RangeSubType::Int8)),
            oid::TSTZRANGE => Some(PgType::Range(RangeSubType::Timestamptz)),
            oid::DATERANGE => Some(PgType::Range(RangeSubType::Date)),
            oid::BOOL_ARRAY => Some(PgType::Array(Box::new(PgType::Bool))),
            oid::INT2_ARRAY => Some(PgType::Array(Box::new(PgType::Int2))),
            oid::INT4_ARRAY => Some(PgType::Array(Box::new(PgType::Int4))),
            oid::INT8_ARRAY => Some(PgType::Array(Box::new(PgType::Int8))),
            oid::FLOAT4_ARRAY => Some(PgType::Array(Box::new(PgType::Float4))),
            oid::FLOAT8_ARRAY => Some(PgType::Array(Box::new(PgType::Float8))),
            oid::TEXT_ARRAY => Some(PgType::Array(Box::new(PgType::Text))),
            oid::BYTEA_ARRAY => Some(PgType::Array(Box::new(PgType::Bytea))),
            oid::UUID_ARRAY => Some(PgType::Array(Box::new(PgType::Uuid))),
            oid::DATE_ARRAY => Some(PgType::Array(Box::new(PgType::Date))),
            oid::TIME_ARRAY => Some(PgType::Array(Box::new(PgType::Time))),
            oid::TIMESTAMP_ARRAY => Some(PgType::Array(Box::new(PgType::Timestamp))),
            oid::TIMESTAMPTZ_ARRAY => Some(PgType::Array(Box::new(PgType::Timestamptz))),
            oid::INTERVAL_ARRAY => Some(PgType::Array(Box::new(PgType::Interval))),
            oid::NUMERIC_ARRAY => Some(PgType::Array(Box::new(PgType::Numeric {
                precision: None,
                scale: None,
            }))),
            oid::JSON_ARRAY => Some(PgType::Array(Box::new(PgType::Json))),
            oid::JSONB_ARRAY => Some(PgType::Array(Box::new(PgType::Jsonb))),
            oid::INET_ARRAY => Some(PgType::Array(Box::new(PgType::Inet))),
            oid::INT4RANGE_ARRAY => {
                Some(PgType::Array(Box::new(PgType::Range(RangeSubType::Int4))))
            }
            oid::INT8RANGE_ARRAY => {
                Some(PgType::Array(Box::new(PgType::Range(RangeSubType::Int8))))
            }
            oid::TSTZRANGE_ARRAY => Some(PgType::Array(Box::new(PgType::Range(
                RangeSubType::Timestamptz,
            )))),
            oid::DATERANGE_ARRAY => {
                Some(PgType::Array(Box::new(PgType::Range(RangeSubType::Date))))
            }
            _ => None,
        }
    }
}
