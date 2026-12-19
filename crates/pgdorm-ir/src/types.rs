//! PostgreSQL-native scalar, range, and array type metadata + built-in OIDs.

/// PostgreSQL built-in OIDs (from `pg_type.dat`).
pub mod oid {
    pub const BOOL: u32 = 16;
    pub const BYTEA: u32 = 17;
    pub const INT8: u32 = 20;
    pub const INT2: u32 = 21;
    pub const INT4: u32 = 23;
    pub const TEXT: u32 = 25;
    pub const OID: u32 = 26;
    pub const TID: u32 = 27;
    pub const XID: u32 = 28;
    pub const CID: u32 = 29;
    pub const JSON: u32 = 114;
    pub const CIDR: u32 = 650;
    pub const FLOAT4: u32 = 700;
    pub const FLOAT8: u32 = 701;
    pub const MACADDR8: u32 = 774;
    pub const MACADDR: u32 = 829;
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
    pub const PG_LSN: u32 = 3220;
    pub const TSVECTOR: u32 = 3614;
    pub const TSQUERY: u32 = 3615;
    pub const REGCONFIG: u32 = 3734;
    pub const JSONB: u32 = 3802;
    pub const JSONPATH: u32 = 4072;
    pub const XID8: u32 = 5069;
    pub const OID8: u32 = 6437;

    // Built-in range OIDs
    pub const INT4RANGE: u32 = 3904;
    pub const NUMRANGE: u32 = 3906;
    pub const TSRANGE: u32 = 3908;
    pub const TSTZRANGE: u32 = 3910;
    pub const DATERANGE: u32 = 3912;
    pub const INT8RANGE: u32 = 3926;

    // Built-in 1D array OIDs
    pub const JSON_ARRAY: u32 = 199;
    pub const XID8_ARRAY: u32 = 271;
    pub const CIDR_ARRAY: u32 = 651;
    pub const MACADDR8_ARRAY: u32 = 775;
    pub const BOOL_ARRAY: u32 = 1000;
    pub const BYTEA_ARRAY: u32 = 1001;
    pub const INT2_ARRAY: u32 = 1005;
    pub const INT4_ARRAY: u32 = 1007;
    pub const TEXT_ARRAY: u32 = 1009;
    pub const TID_ARRAY: u32 = 1010;
    pub const XID_ARRAY: u32 = 1011;
    pub const BPCHAR_ARRAY: u32 = 1014;
    pub const VARCHAR_ARRAY: u32 = 1015;
    pub const INT8_ARRAY: u32 = 1016;
    pub const FLOAT4_ARRAY: u32 = 1021;
    pub const FLOAT8_ARRAY: u32 = 1022;
    pub const OID_ARRAY: u32 = 1028;
    pub const MACADDR_ARRAY: u32 = 1040;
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
    pub const PG_LSN_ARRAY: u32 = 3221;
    pub const TSVECTOR_ARRAY: u32 = 3643;
    pub const TSQUERY_ARRAY: u32 = 3645;
    pub const REGCONFIG_ARRAY: u32 = 3735;
    pub const JSONB_ARRAY: u32 = 3807;
    pub const JSONPATH_ARRAY: u32 = 4073;
    pub const OID8_ARRAY: u32 = 6442;
    pub const INT4RANGE_ARRAY: u32 = 3905;
    pub const NUMRANGE_ARRAY: u32 = 3907;
    pub const TSRANGE_ARRAY: u32 = 3909;
    pub const TSTZRANGE_ARRAY: u32 = 3911;
    pub const DATERANGE_ARRAY: u32 = 3913;
    pub const INT8RANGE_ARRAY: u32 = 3927;
}

macro_rules! range_subtypes {
    ($(($var:ident, $sql:literal, $oid:ident, $arr_oid:ident, $elem_oid:ident, $elem_ty:expr)),* $(,)?) => {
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
                match self { $(RangeSubType::$var => $elem_ty,)* }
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
    (Int4, "INT4RANGE", INT4RANGE, INT4RANGE_ARRAY, INT4, PgType::Int4),
    (Int8, "INT8RANGE", INT8RANGE, INT8RANGE_ARRAY, INT8, PgType::Int8),
    (
        Numeric,
        "NUMRANGE",
        NUMRANGE,
        NUMRANGE_ARRAY,
        NUMERIC,
        PgType::Numeric {
            precision: None,
            scale: None,
        }
    ),
    (Timestamp, "TSRANGE", TSRANGE, TSRANGE_ARRAY, TIMESTAMP, PgType::Timestamp),
    (Timestamptz, "TSTZRANGE", TSTZRANGE, TSTZRANGE_ARRAY, TIMESTAMPTZ, PgType::Timestamptz),
    (Date, "DATERANGE", DATERANGE, DATERANGE_ARRAY, DATE, PgType::Date),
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
    Oid8,
    Xid8,
    PgLsn,
    Tid,
    Record,
    Range(RangeSubType),
    Array(Box<PgType>),
    Custom(String),
    /// Unresolved inline text literal (`OID 0`, text wire format `0`) inferred by PostgreSQL.
    Unknown,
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
            (Oid8, "OID8", OID8, OID8_ARRAY),
            (Xid8, "XID8", XID8, XID8_ARRAY),
            (PgLsn, "PG_LSN", PG_LSN, PG_LSN_ARRAY),
            (Tid, "TID", TID, TID_ARRAY),
            (Record, "RECORD", RECORD, RECORD_ARRAY),
        }
    };
}

impl PgType {
    /// Whether parameters of this type are sent in PostgreSQL text wire format (`0`) instead of binary (`1`).
    pub fn uses_text_param_format(&self) -> bool {
        match self {
            PgType::Custom(_)
            | PgType::Unknown
            | PgType::Jsonpath
            | PgType::Tsvector
            | PgType::Tsquery
            | PgType::Regconfig => true,
            PgType::Array(inner) => matches!(inner.as_ref(), PgType::Unknown),
            _ => false,
        }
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
                    PgType::Unknown => "UNKNOWN".to_string(),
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
                    PgType::Custom(_) | PgType::Unknown => 0,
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
                    PgType::Xid => oid::XID_ARRAY,
                    PgType::Varchar(_) => oid::VARCHAR_ARRAY,
                    PgType::Numeric { .. } => oid::NUMERIC_ARRAY,
                    PgType::Range(sub) => sub.array_oid(),
                    PgType::Array(inner) => inner.array_oid(),
                    PgType::Custom(_) => oid::TEXT_ARRAY,
                    PgType::Unknown => 0,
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
                    oid::OID => Some(PgType::Int8),
                    oid::OID_ARRAY => Some(PgType::Array(Box::new(PgType::Int8))),
                    oid::XID => Some(PgType::Xid),
                    oid::XID_ARRAY => Some(PgType::Array(Box::new(PgType::Xid))),
                    oid::BPCHAR | oid::VARCHAR | oid::MACADDR | oid::MACADDR8 => {
                        Some(PgType::Text)
                    }
                    oid::BPCHAR_ARRAY
                    | oid::VARCHAR_ARRAY
                    | oid::MACADDR_ARRAY
                    | oid::MACADDR8_ARRAY => Some(PgType::Array(Box::new(PgType::Text))),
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

fn is_valid_ident_segment(seg: &str) -> bool {
    if let Some(inner) = seg.strip_prefix('"').and_then(|s| s.strip_suffix('"')) {
        if inner.is_empty() || inner.contains('\0') {
            return false;
        }
        let mut chars = inner.chars();
        while let Some(c) = chars.next() {
            if c == '"' && chars.next() != Some('"') {
                return false;
            }
        }
        return true;
    }
    let mut chars = seg.chars();
    matches!(chars.next(), Some(c) if c.is_ascii_alphabetic() || c == '_')
        && chars.all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '$')
}

/// Validate a 1- or 2-segment PostgreSQL identifier path (`ident` or `schema.ident`, optionally quoted).
pub fn validate_sql_ident_path(raw: &str) -> bool {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return false;
    }
    // Split on '.' outside double-quoted segments.
    let mut parts = Vec::with_capacity(2);
    let mut start = 0usize;
    let mut in_quotes = false;
    let bytes = trimmed.as_bytes();
    let mut i = 0usize;
    while i < bytes.len() {
        match bytes[i] {
            b'"' => {
                if in_quotes && bytes.get(i + 1) == Some(&b'"') {
                    i += 1;
                } else {
                    in_quotes = !in_quotes;
                }
            }
            b'.' if !in_quotes => {
                parts.push(&trimmed[start..i]);
                start = i + 1;
            }
            _ => {}
        }
        i += 1;
    }
    if in_quotes {
        return false;
    }
    parts.push(&trimmed[start..]);
    (1..=2).contains(&parts.len()) && parts.into_iter().all(is_valid_ident_segment)
}

fn is_valid_typmod_token(tok: &str, numeric_only: bool) -> bool {
    if tok.is_empty() {
        return false;
    }
    if tok.bytes().all(|b| b.is_ascii_digit()) {
        return true;
    }
    if numeric_only {
        return false;
    }
    let mut bytes = tok.bytes();
    matches!(bytes.next(), Some(b) if b.is_ascii_alphabetic() || b == b'_')
        && bytes.all(|b| b.is_ascii_alphanumeric() || b == b'_')
}

fn is_numeric_only_typmod_base(base: &str) -> bool {
    matches!(
        base.to_ascii_lowercase().as_str(),
        "numeric"
            | "decimal"
            | "varchar"
            | "char"
            | "character"
            | "character varying"
            | "bit"
            | "bit varying"
            | "time"
            | "timestamp"
    )
}

fn is_valid_typmod(mod_str: &str, numeric_only: bool) -> bool {
    let mut count = 0usize;
    for part in mod_str.split(',') {
        if !is_valid_typmod_token(part.trim(), numeric_only) {
            return false;
        }
        count += 1;
    }
    let max_args = if numeric_only { 2 } else { 4 };
    (1..=max_args).contains(&count)
}

/// Strictly validate a custom PostgreSQL type specification (preventing DDL/CAST SQL injection).
pub fn validate_custom_pg_type(raw: &str) -> Result<(), crate::IrError> {
    let err = || crate::IrError::InvalidCustomType {
        raw: raw.to_owned(),
    };
    let mut s = raw.trim();
    if s.is_empty() || s.contains('\0') {
        return Err(err());
    }
    while let Some(stripped) = s.strip_suffix("[]") {
        s = stripped.trim_end();
    }
    let lower = s.to_ascii_lowercase();
    let tz_stripped = [" with time zone", " without time zone"]
        .into_iter()
        .find_map(|suf| {
            lower
                .ends_with(suf)
                .then(|| s[..s.len() - suf.len()].trim_end())
        });
    let target = tz_stripped.unwrap_or(s);
    let base = match target.split_once('(') {
        Some((b, rest)) => {
            let trimmed_base = b.trim_end();
            let numeric_only = is_numeric_only_typmod_base(trimmed_base);
            match rest.strip_suffix(')') {
                Some(m) if is_valid_typmod(m, numeric_only) => trimmed_base,
                _ => return Err(err()),
            }
        }
        None => target,
    };
    let ok = if tz_stripped.is_some() {
        matches!(base.to_ascii_lowercase().as_str(), "time" | "timestamp")
    } else {
        matches!(
            base.to_ascii_lowercase().as_str(),
            "character varying" | "double precision" | "bit varying"
        ) || validate_sql_ident_path(base)
    };
    if ok {
        Ok(())
    } else {
        Err(err())
    }
}
