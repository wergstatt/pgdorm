//! PostgreSQL 18+ Schema IR, PG-native type system, value representation, and capabilities.
#![cfg_attr(test, allow(clippy::unwrap_used))]

pub mod ident;
pub mod keywords;
pub mod numeric;
pub mod schema;
pub mod types;
pub mod value;

pub use ident::{
    auto_ck_ident, auto_fk_ident, auto_ix_ident, auto_ix_ident_with_opclasses, auto_nn_ident,
    auto_pg_ident, auto_pk_ident, auto_temporal_ident, auto_uq_ident, clamp_pg_ident,
    push_quoted_ident, quote_ident, AutoIndexIdentSpec, ConstraintKind, PG_MAX_IDENT_BYTES,
};
pub use keywords::{
    is_pg_keyword, is_safe_unquoted_ident, is_valid_pgdorm_ident, PG18_RESTRICTED_KEYWORDS,
};
pub use numeric::{PgNumeric, NUMERIC_NAN, NUMERIC_NEG, NUMERIC_NINF, NUMERIC_PINF, NUMERIC_POS};
pub use schema::{
    format_storage_param_value, is_valid_plain_pg_ident, parse_collation_name,
    validate_collation_def, validate_opclass, validate_opclasses, validate_pg_operator,
    validate_storage_param, CheckConstraint, ColumnDef, ExcludeConstraintDef, ForeignKeyDef,
    GeneratedCol, IndexColumnOrder, IndexDef, IndexMethod, PartitionSpec, PartitionStrategy,
    ReferentialAction, StorageParam, TableDef, TempMode, TemporalConstraint, UniqueConstraint,
};
pub use types::{validate_custom_pg_type, validate_sql_ident_path, PgType, RangeSubType};
pub use value::{
    civil_from_pg_days, civil_from_pg_micros, format_inet_addr, PgRange, Value, PG_EPOCH_UNIX_DAYS,
    PG_EPOCH_UNIX_SECS,
};

use thiserror::Error;

/// Minimum supported PostgreSQL `server_version_num` (PostgreSQL 18.0).
pub const MIN_POSTGRES_VERSION: u32 = 180_000;

/// PostgreSQL 19.0 `server_version_num`.
pub const POSTGRES_19_VERSION: u32 = 190_000;

/// Format PostgreSQL's `server_version_num` integer into a human-readable version string
/// (e.g. `170_004` -> `"17.4"`, `180_003` -> `"18.3"`, `90_624` -> `"9.6.24"`).
pub fn format_pg_version(version_num: u32) -> String {
    if version_num >= 100_000 {
        format!("{}.{}", version_num / 10_000, version_num % 10_000)
    } else {
        format!(
            "{}.{}.{}",
            version_num / 10_000,
            (version_num / 100) % 100,
            version_num % 100
        )
    }
}

/// Errors raised during IR construction, numeric conversion, or server capability validation.
#[derive(Debug, Clone, PartialEq, Eq, Error)]
pub enum IrError {
    #[error(
        "pgdorm requires PostgreSQL 18+ (server_version_num >= {MIN_POSTGRES_VERSION}), \
         connected to PostgreSQL {ver} (server_version_num={actual}). \
         Upgrade the target server to PostgreSQL 18+ (or for local development, run `postgres:19-alpine`).",
        ver = format_pg_version(*actual)
    )]
    UnsupportedServerVersion { actual: u32 },

    #[error(
        "{kind} identifier {name:?} is {bytes} UTF-8 bytes, exceeding PostgreSQL's {max}-byte \
         NAMELEN limit (PostgreSQL would silently truncate it)"
    )]
    IdentifierTooLong {
        kind: &'static str,
        name: String,
        bytes: usize,
        max: usize,
    },

    #[error("invalid NUMERIC '{raw}': {reason}")]
    InvalidNumeric { raw: String, reason: &'static str },

    #[error("NUMERIC display scale {actual} exceeds PostgreSQL limit {max}")]
    NumericScaleOverflow { actual: usize, max: usize },

    #[error("NUMERIC weight {weight} out of range")]
    NumericWeightOutOfRange { weight: i64 },

    #[error("invalid DDL expression: {reason}")]
    InvalidDdlExpression { reason: String },

    #[error("invalid index column order: {raw:?}")]
    InvalidIndexColumnOrder { raw: String },

    #[error("invalid constraint kind: {raw:?}")]
    InvalidConstraintKind { raw: String },

    #[error("invalid referential action: {raw:?}")]
    InvalidReferentialAction { raw: String },

    #[error("invalid partition strategy: {raw:?}")]
    InvalidPartitionStrategy { raw: String },

    #[error("invalid custom PostgreSQL type: {raw:?}")]
    InvalidCustomType { raw: String },

    #[error("invalid PostgreSQL index access method: {raw:?}")]
    InvalidIndexMethod { raw: String },

    #[error("invalid PostgreSQL index operator class: {raw:?}")]
    InvalidIndexOpclass { raw: String },

    #[error("invalid PostgreSQL collation: {raw:?}")]
    InvalidCollation { raw: String },

    #[error("invalid PostgreSQL index storage parameter {key:?} = {value:?}")]
    InvalidStorageParam { key: String, value: String },

    #[error("invalid PostgreSQL operator: {raw:?}")]
    InvalidOperator { raw: String },

    #[error("invalid EXCLUDE constraint: {reason}")]
    InvalidExcludeConstraint { reason: String },
}

/// Server version capabilities negotiated during PostgreSQL startup handshake.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PgCapabilities {
    server_version_num: u32,
}

impl PgCapabilities {
    /// Validate and construct capabilities from PostgreSQL's `server_version_num`.
    pub fn from_version_num(server_version_num: u32) -> Result<Self, IrError> {
        if server_version_num < MIN_POSTGRES_VERSION {
            return Err(IrError::UnsupportedServerVersion {
                actual: server_version_num,
            });
        }
        Ok(Self { server_version_num })
    }

    pub const fn server_version_num(self) -> u32 {
        self.server_version_num
    }

    pub const fn is_pg19_or_newer(self) -> bool {
        self.server_version_num >= POSTGRES_19_VERSION
    }
}

/// Validate an optional SQL `COMMENT ON` string (rejecting empty strings and embedded NUL bytes).
pub fn validate_opt_comment(comment: Option<&str>) -> Result<(), IrError> {
    if let Some(text) = comment {
        if text.is_empty() {
            return Err(IrError::InvalidDdlExpression {
                reason: "empty SQL comment is forbidden (omit comment or pass None)".to_owned(),
            });
        }
        if text.contains('\0') {
            return Err(IrError::InvalidDdlExpression {
                reason: "SQL comment must not contain NUL bytes".to_owned(),
            });
        }
    }
    Ok(())
}

/// Convert a Cargo SemVer string (`1.2.3-rc.10`) to a PEP 440 version (`1.2.3rc10`).
pub fn cargo_to_pep440(version: &str) -> String {
    for (cargo_pre, pep_pre) in [("-alpha.", "a"), ("-beta.", "b"), ("-rc.", "rc")] {
        if let Some((base, num)) = version.split_once(cargo_pre) {
            return format!("{base}{pep_pre}{num}");
        }
    }
    version.to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn converts_cargo_prerelease_to_pep440() {
        assert_eq!(cargo_to_pep440("0.3.0"), "0.3.0");
        assert_eq!(cargo_to_pep440("0.4.0-alpha.1"), "0.4.0a1");
        assert_eq!(cargo_to_pep440("0.4.0-beta.2"), "0.4.0b2");
        assert_eq!(cargo_to_pep440("1.2.3-rc.10"), "1.2.3rc10");
    }

    #[test]
    fn enforces_pg18_minimum() {
        let err = PgCapabilities::from_version_num(170_005).unwrap_err();
        let rendered = err.to_string();
        assert!(rendered.contains("PostgreSQL 17.5"));
        assert!(rendered.contains("server_version_num=170005"));
        assert!(rendered.contains("postgres:19-alpine"));
        assert_eq!(format_pg_version(90_624), "9.6.24");
        let pg18 = PgCapabilities::from_version_num(180_000).unwrap();
        assert_eq!(pg18.server_version_num(), 180_000);
        assert!(!pg18.is_pg19_or_newer());
        let pg19 = PgCapabilities::from_version_num(190_000).unwrap();
        assert_eq!(pg19.server_version_num(), 190_000);
        assert!(pg19.is_pg19_or_newer());
    }

    #[test]
    fn validates_optional_sql_comments() {
        assert_eq!(validate_opt_comment(None), Ok(()));
        assert_eq!(validate_opt_comment(Some("Room description")), Ok(()));
        assert!(matches!(
            validate_opt_comment(Some("")),
            Err(IrError::InvalidDdlExpression { .. })
        ));
        assert!(matches!(
            validate_opt_comment(Some("bad\0comment")),
            Err(IrError::InvalidDdlExpression { .. })
        ));
    }
}
