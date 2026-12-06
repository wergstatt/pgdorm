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
    pub const TSVECTOR: u32 = 3614;
    pub const TSQUERY: u32 = 3615;
    pub const REGCONFIG: u32 = 3734;
    pub const JSONB: u32 = 3802;
    pub const JSONPATH: u32 = 4072;

    // Built-in range OIDs
    pub const INT4RANGE: u32 = 3904;
    pub const TSTZRANGE: u32 = 3910;
    pub const DATERANGE: u32 = 3912;
    pub const INT8RANGE: u32 = 3926;

    // Built-in 1D array OIDs
    pub const JSON_ARRAY: u32 = 199;
    pub const CIDR_ARRAY: u32 = 651;
    pub const BOOL_ARRAY: u32 = 1000;
    pub const BYTEA_ARRAY: u32 = 1001;
    pub const INT2_ARRAY: u32 = 1005;
    pub const INT4_ARRAY: u32 = 1007;
    pub const TEXT_ARRAY: u32 = 1009;
    pub const BPCHAR_ARRAY: u32 = 1014;
    pub const VARCHAR_ARRAY: u32 = 1015;
    pub const INT8_ARRAY: u32 = 1016;
    pub const FLOAT4_ARRAY: u32 = 1021;
    pub const FLOAT8_ARRAY: u32 = 1022;
    pub const INET_ARRAY: u32 = 1041;
    pub const BPCHAR: u32 = 1042;
    pub const VARCHAR: u32 = 1043;
    pub const TIMESTAMP_ARRAY: u32 = 1115;
    pub const DATE_ARRAY: u32 = 1182;
    pub const TIME_ARRAY: u32 = 1183;
    pub const TIMESTAMPTZ_ARRAY: u32 = 1185;
    pub const INTERVAL_ARRAY: u32 = 1187;
    pub const NUMERIC_ARRAY: u32 = 1231;
    pub const UUID_ARRAY: u32 = 2951;
    pub const TSVECTOR_ARRAY: u32 = 3643;
    pub const TSQUERY_ARRAY: u32 = 3645;
    pub const REGCONFIG_ARRAY: u32 = 3735;
    pub const JSONB_ARRAY: u32 = 3807;
    pub const JSONPATH_ARRAY: u32 = 4073;
    pub const INT4RANGE_ARRAY: u32 = 3905;
    pub const TSTZRANGE_ARRAY: u32 = 3911;
    pub const DATERANGE_ARRAY: u32 = 3913;
    pub const INT8RANGE_ARRAY: u32 = 3927;
}

macro_rules! range_subtypes {
    ($(($var:ident, $sql:literal, $oid:ident, $arr_oid:ident, $elem_oid:ident, $elem_ty:ident)),* $(,)?) => {
        /// Element subtype for PostgreSQL built-in range types.
        #[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
        pub enum RangeSubType {
            $($var,)*
        }

        impl RangeSubType {
            pub const fn sql_name(self) -> &'static str {
                match self { $(RangeSubType::$var => $sql,)* }
            }

            pub const fn pg_oid(self) -> u32 {
                match self { $(RangeSubType::$var => oid::$oid,)* }
            }

            pub const fn array_oid(self) -> u32 {
                match self { $(RangeSubType::$var => oid::$arr_oid,)* }
            }

            pub const fn elem_oid(self) -> u32 {
                match self { $(RangeSubType::$var => oid::$elem_oid,)* }
            }

            pub const fn elem_pg_type(self) -> PgType {
                match self { $(RangeSubType::$var => PgType::$elem_ty,)* }
            }

            pub(crate) fn from_oid(pg_oid: u32) -> Option<PgType> {
                match pg_oid {
                    $(oid::$oid => Some(PgType::Range(RangeSubType::$var)),)*
                    $(oid::$arr_oid => Some(PgType::Array(Box::new(PgType::Range(RangeSubType::$var)))),)*
                    _ => None,
                }
            }
        }
    };
}

range_subtypes! {
    (Int4, "INT4RANGE", INT4RANGE, INT4RANGE_ARRAY, INT4, Int4),
    (Int8, "INT8RANGE", INT8RANGE, INT8RANGE_ARRAY, INT8, Int8),
    (Timestamptz, "TSTZRANGE", TSTZRANGE, TSTZRANGE_ARRAY, TIMESTAMPTZ, Timestamptz),
    (Date, "DATERANGE", DATERANGE, DATERANGE_ARRAY, DATE, Date),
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
    Jsonpath,
    Tsvector,
    Tsquery,
    Regconfig,
    Inet,
    Cidr,
    Xid,
    Record,
    Range(RangeSubType),
    Array(Box<PgType>),
    Custom(String),
}

macro_rules! for_simple_pg_types {
    ($macro:ident) => {
        $macro! {
            (Bool, "BOOLEAN", BOOL, BOOL_ARRAY),
            (Int2, "SMALLINT", INT2, INT2_ARRAY),
            (Int4, "INTEGER", INT4, INT4_ARRAY),
            (Int8, "BIGINT", INT8, INT8_ARRAY),
            (Float4, "REAL", FLOAT4, FLOAT4_ARRAY),
            (Float8, "DOUBLE PRECISION", FLOAT8, FLOAT8_ARRAY),
            (Text, "TEXT", TEXT, TEXT_ARRAY),
            (Bytea, "BYTEA", BYTEA, BYTEA_ARRAY),
            (Uuid, "UUID", UUID, UUID_ARRAY),
            (Date, "DATE", DATE, DATE_ARRAY),
            (Time, "TIME", TIME, TIME_ARRAY),
            (Timestamp, "TIMESTAMP", TIMESTAMP, TIMESTAMP_ARRAY),
            (Timestamptz, "TIMESTAMPTZ", TIMESTAMPTZ, TIMESTAMPTZ_ARRAY),
            (Interval, "INTERVAL", INTERVAL, INTERVAL_ARRAY),
            (Json, "JSON", JSON, JSON_ARRAY),
            (Jsonb, "JSONB", JSONB, JSONB_ARRAY),
            (Jsonpath, "JSONPATH", JSONPATH, JSONPATH_ARRAY),
            (Tsvector, "TSVECTOR", TSVECTOR, TSVECTOR_ARRAY),
            (Tsquery, "TSQUERY", TSQUERY, TSQUERY_ARRAY),
            (Regconfig, "REGCONFIG", REGCONFIG, REGCONFIG_ARRAY),
            (Inet, "INET", INET, INET_ARRAY),
            (Cidr, "CIDR", CIDR, CIDR_ARRAY),
            (Record, "RECORD", RECORD, RECORD_ARRAY),
        }
    };
}

impl PgType {
    /// Whether parameters of this type are sent in PostgreSQL text wire format (`0`) instead of binary (`1`).
    pub const fn uses_text_param_format(&self) -> bool {
        matches!(
            self,
            PgType::Custom(_)
                | PgType::Jsonpath
                | PgType::Tsvector
                | PgType::Tsquery
                | PgType::Regconfig
        )
    }

    /// Canonical PostgreSQL SQL type name for DDL and explicit casts.
    pub fn sql_name(&self) -> String {
        macro_rules! match_sql {
            ($(($var:ident, $sql:literal, $oid:ident, $arr:ident)),* $(,)?) => {
                match self {
                    $(PgType::$var => $sql.to_string(),)*
                    PgType::Xid => "XID".to_string(),
                    PgType::Varchar(n) => format!("VARCHAR({n})"),
                    PgType::Numeric { precision: Some(p), scale: Some(s) } => {
                        format!("NUMERIC({p}, {s})")
                    }
                    PgType::Numeric { precision: Some(p), scale: None } => format!("NUMERIC({p})"),
                    PgType::Numeric { .. } => "NUMERIC".to_string(),
                    PgType::Range(sub) => sub.sql_name().to_string(),
                    PgType::Array(inner) => format!("{}[]", inner.sql_name()),
                    PgType::Custom(name) => name.clone(),
                }
            };
        }
        for_simple_pg_types!(match_sql)
    }

    /// Built-in PostgreSQL wire OID for this type (`0` = server-inferred for custom/extension types).
    pub fn pg_oid(&self) -> u32 {
        macro_rules! match_oid {
            ($(($var:ident, $sql:literal, $oid:ident, $arr:ident)),* $(,)?) => {
                match self {
                    $(PgType::$var => oid::$oid,)*
                    PgType::Xid => oid::XID,
                    PgType::Varchar(_) => oid::TEXT,
                    PgType::Numeric { .. } => oid::NUMERIC,
                    PgType::Range(sub) => sub.pg_oid(),
                    PgType::Array(inner) => inner.array_oid(),
                    PgType::Custom(_) => 0,
                }
            };
        }
        for_simple_pg_types!(match_oid)
    }

    /// Built-in PostgreSQL array OID for `self[]`.
    pub fn array_oid(&self) -> u32 {
        macro_rules! match_arr {
            ($(($var:ident, $sql:literal, $oid:ident, $arr:ident)),* $(,)?) => {
                match self {
                    $(PgType::$var => oid::$arr,)*
                    PgType::Xid => oid::INT4_ARRAY,
                    PgType::Varchar(_) => oid::VARCHAR_ARRAY,
                    PgType::Numeric { .. } => oid::NUMERIC_ARRAY,
                    PgType::Range(sub) => sub.array_oid(),
                    PgType::Array(inner) => inner.array_oid(),
                    PgType::Custom(_) => oid::TEXT_ARRAY,
                }
            };
        }
        for_simple_pg_types!(match_arr)
    }

    /// Number of array nesting dimensions (`0` for non-arrays, `1` for `T[]`, `2` for `T[][]`, ...).
    pub fn array_dims(&self) -> u8 {
        let mut dims = 0u8;
        let mut cur = self;
        while let PgType::Array(inner) = cur {
            dims = dims.saturating_add(1);
            cur = inner;
        }
        dims
    }

    /// Map a built-in OID back to its `PgType`.
    pub fn from_oid(pg_oid: u32) -> Option<Self> {
        macro_rules! match_from {
            ($(($var:ident, $sql:literal, $oid:ident, $arr:ident)),* $(,)?) => {
                match pg_oid {
                    $(oid::$oid => Some(PgType::$var),)*
                    $(oid::$arr => Some(PgType::Array(Box::new(PgType::$var))),)*
                    oid::XID => Some(PgType::Xid),
                    oid::BPCHAR | oid::VARCHAR => Some(PgType::Text),
                    oid::BPCHAR_ARRAY | oid::VARCHAR_ARRAY => {
                        Some(PgType::Array(Box::new(PgType::Text)))
                    }
                    oid::NUMERIC => Some(PgType::Numeric {
                        precision: None,
                        scale: None,
                    }),
                    oid::NUMERIC_ARRAY => Some(PgType::Array(Box::new(PgType::Numeric {
                        precision: None,
                        scale: None,
                    }))),
                    other => RangeSubType::from_oid(other),
                }
            };
        }
        for_simple_pg_types!(match_from)
    }
}
