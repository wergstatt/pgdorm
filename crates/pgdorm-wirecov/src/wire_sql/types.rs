//! `sqlparser::ast::DataType` and identifier normalization into `pgdorm_ir::PgType`.

use pgdorm_ir::{validate_custom_pg_type, PgType, RangeSubType};
use sqlparser::ast::{
    ArrayElemTypeDef, CharacterLength, DataType, ExactNumberInfo, Ident, ObjectName, TimezoneInfo,
};

use pgdorm_compiler::coverage::ProbeSkipReason;

/// Normalize a PostgreSQL identifier: unquoted folds to ASCII lowercase; quoted preserves case.
pub(crate) fn pg_ident(ident: &Ident) -> String {
    if ident.quote_style.is_some() {
        ident.value.clone()
    } else {
        ident.value.to_ascii_lowercase()
    }
}

/// Extract `(schema, name)` from a 1- or 2-part `ObjectName`.
pub(crate) fn object_name_to_pair(
    name: &ObjectName,
) -> Result<(Option<String>, String), ProbeSkipReason> {
    let idents: Vec<String> = name
        .0
        .iter()
        .map(|part| {
            part.as_ident()
                .map(pg_ident)
                .ok_or_else(|| ProbeSkipReason::UnsupportedSql("computed_object_name".into()))
        })
        .collect::<Result<_, _>>()?;
    match idents.as_slice() {
        [single] => Ok((None, single.clone())),
        [schema, obj] => Ok((Some(schema.clone()), obj.clone())),
        _ => Err(ProbeSkipReason::UnsupportedSql(
            "qualified_name_depth".into(),
        )),
    }
}

/// Extract a single identifier name from a 1-part `ObjectName` (or the final segment if qualified).
pub(crate) fn object_name_single(name: &ObjectName) -> Result<String, ProbeSkipReason> {
    let (_, leaf) = object_name_to_pair(name)?;
    Ok(leaf)
}

fn lower_numeric_info(info: &ExactNumberInfo) -> Result<PgType, ProbeSkipReason> {
    match info {
        ExactNumberInfo::None => Ok(PgType::Numeric {
            precision: None,
            scale: None,
        }),
        ExactNumberInfo::Precision(p) => Ok(PgType::Numeric {
            precision: u16::try_from(*p).ok(),
            scale: None,
        }),
        ExactNumberInfo::PrecisionAndScale(p, s) => {
            let precision = u16::try_from(*p)
                .map_err(|_| ProbeSkipReason::UnsupportedSql("numeric_typmod".into()))?;
            let scale = u16::try_from(*s)
                .map_err(|_| ProbeSkipReason::UnsupportedSql("numeric_typmod".into()))?;
            Ok(PgType::Numeric {
                precision: Some(precision),
                scale: Some(scale),
            })
        }
    }
}

fn lower_varchar(len: Option<&CharacterLength>) -> Result<PgType, ProbeSkipReason> {
    match len {
        None => Ok(PgType::Text),
        Some(CharacterLength::IntegerLength { length, .. }) => u32::try_from(*length)
            .map(PgType::Varchar)
            .map_err(|_| ProbeSkipReason::UnsupportedSql("varchar_length".into())),
        Some(CharacterLength::Max) => Ok(PgType::Text),
    }
}

fn lower_custom_type(name: &ObjectName, raw_dt: &DataType) -> Result<PgType, ProbeSkipReason> {
    let (schema, leaf) = object_name_to_pair(name)?;
    let lower_leaf = leaf.to_ascii_lowercase();
    let is_pg_catalog = schema
        .as_deref()
        .is_none_or(|s| s.eq_ignore_ascii_case("pg_catalog"));
    if is_pg_catalog {
        if let Some(builtin) = map_pg_type_synonym(&lower_leaf) {
            return Ok(builtin);
        }
    }
    let formatted = raw_dt.to_string();
    validate_custom_pg_type(&formatted)
        .map_err(|_| ProbeSkipReason::UnsupportedSql("custom_data_type".into()))?;
    Ok(PgType::Custom(formatted))
}

fn map_pg_type_synonym(lower: &str) -> Option<PgType> {
    Some(match lower {
        "bool" | "boolean" => PgType::Bool,
        "int2" | "smallint" => PgType::Int2,
        "int4" | "int" | "integer" => PgType::Int4,
        "int8" | "bigint" => PgType::Int8,
        "float4" | "real" => PgType::Float4,
        "float8" | "double precision" => PgType::Float8,
        "text" | "varchar" | "bpchar" | "char" | "name" => PgType::Text,
        "bytea" => PgType::Bytea,
        "uuid" => PgType::Uuid,
        "date" => PgType::Date,
        "time" => PgType::Time,
        "timestamp" => PgType::Timestamp,
        "timestamptz" => PgType::Timestamptz,
        "interval" => PgType::Interval,
        "numeric" | "decimal" => PgType::Numeric {
            precision: None,
            scale: None,
        },
        "json" => PgType::Json,
        "jsonb" => PgType::Jsonb,
        "jsonpath" => PgType::Jsonpath,
        "tsvector" => PgType::Tsvector,
        "tsquery" => PgType::Tsquery,
        "regconfig" => PgType::Regconfig,
        "inet" => PgType::Inet,
        "cidr" => PgType::Cidr,
        "xid" => PgType::Xid,
        "record" => PgType::Record,
        "int4range" => PgType::Range(RangeSubType::Int4),
        "int8range" => PgType::Range(RangeSubType::Int8),
        "tstzrange" => PgType::Range(RangeSubType::Timestamptz),
        "daterange" => PgType::Range(RangeSubType::Date),
        _ => return None,
    })
}

fn lower_array_elem(elem: &ArrayElemTypeDef) -> Result<PgType, ProbeSkipReason> {
    let inner = match elem {
        ArrayElemTypeDef::SquareBracket(dt, _)
        | ArrayElemTypeDef::AngleBracket(dt)
        | ArrayElemTypeDef::Parenthesis(dt)
        | ArrayElemTypeDef::ParenthesisNotNull(dt)
        | ArrayElemTypeDef::Qualified(dt, _) => lower_data_type(dt)?,
        ArrayElemTypeDef::None => {
            return Err(ProbeSkipReason::UnsupportedSql("untyped_array".into()));
        }
    };
    Ok(PgType::Array(Box::new(inner)))
}

/// Lower a `sqlparser::ast::DataType` into a canonical `pgdorm_ir::PgType`.
pub(crate) fn lower_data_type(dt: &DataType) -> Result<PgType, ProbeSkipReason> {
    match dt {
        DataType::Bool | DataType::Boolean => Ok(PgType::Bool),
        DataType::Int2(_) | DataType::SmallInt(_) => Ok(PgType::Int2),
        DataType::Int(_) | DataType::Int4(_) | DataType::Integer(_) => Ok(PgType::Int4),
        DataType::Int8(_) | DataType::BigInt(_) => Ok(PgType::Int8),
        DataType::Float4 | DataType::Real => Ok(PgType::Float4),
        DataType::Float(info) => match info {
            ExactNumberInfo::Precision(p) if *p <= 24 => Ok(PgType::Float4),
            _ => Ok(PgType::Float8),
        },
        DataType::Float8 | DataType::DoublePrecision | DataType::Double(_) => Ok(PgType::Float8),
        DataType::Numeric(info) | DataType::Decimal(info) | DataType::Dec(info) => {
            lower_numeric_info(info)
        }
        DataType::Text | DataType::String(_) => Ok(PgType::Text),
        DataType::Varchar(len)
        | DataType::CharacterVarying(len)
        | DataType::CharVarying(len)
        | DataType::Nvarchar(len) => lower_varchar(len.as_ref()),
        DataType::Char(_) | DataType::Character(_) => Ok(PgType::Text),
        DataType::Bytea => Ok(PgType::Bytea),
        DataType::Uuid => Ok(PgType::Uuid),
        DataType::Date => Ok(PgType::Date),
        DataType::Time(_, TimezoneInfo::None | TimezoneInfo::WithoutTimeZone) => Ok(PgType::Time),
        DataType::Time(_, TimezoneInfo::WithTimeZone | TimezoneInfo::Tz) => {
            Ok(PgType::Custom("timetz".into()))
        }
        DataType::Timestamp(_, TimezoneInfo::None | TimezoneInfo::WithoutTimeZone) => {
            Ok(PgType::Timestamp)
        }
        DataType::Timestamp(_, TimezoneInfo::WithTimeZone | TimezoneInfo::Tz) => {
            Ok(PgType::Timestamptz)
        }
        DataType::Interval { .. } => Ok(PgType::Interval),
        DataType::JSON => Ok(PgType::Json),
        DataType::JSONB => Ok(PgType::Jsonb),
        DataType::TsVector => Ok(PgType::Tsvector),
        DataType::TsQuery => Ok(PgType::Tsquery),
        DataType::Regclass => Ok(PgType::Custom("regclass".into())),
        DataType::Array(elem) => lower_array_elem(elem),
        DataType::Custom(name, _) => lower_custom_type(name, dt),
        _ => Err(ProbeSkipReason::UnsupportedSql("data_type".into())),
    }
}
