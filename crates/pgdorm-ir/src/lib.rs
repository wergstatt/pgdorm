//! PostgreSQL 18+ Schema IR, PG-native type system, value representation, and capabilities.
#![cfg_attr(test, allow(clippy::unwrap_used))]

pub mod erd;
pub mod ident;
pub mod numeric;
pub mod schema;
pub mod types;
pub mod value;

pub use erd::to_svg_erd;
pub use ident::{clamp_pg_ident, PG_MAX_IDENT_BYTES};
pub use numeric::{PgNumeric, NUMERIC_NAN, NUMERIC_NEG, NUMERIC_NINF, NUMERIC_PINF, NUMERIC_POS};
pub use schema::{
    CheckConstraint, ColumnDef, ForeignKeyDef, GeneratedCol, IndexDef, PartitionSpec,
    PartitionStrategy, ReferentialAction, TableDef, TempMode, TemporalConstraint, UniqueConstraint,
};
pub use types::{PgType, RangeSubType};
pub use value::{PgRange, Value};

use thiserror::Error;

/// Minimum supported PostgreSQL `server_version_num` (PostgreSQL 18.0).
pub const MIN_POSTGRES_VERSION: u32 = 180_000;

/// PostgreSQL 19.0 `server_version_num`.
pub const POSTGRES_19_VERSION: u32 = 190_000;

/// Errors raised during IR construction or server capability validation.
#[derive(Debug, Error)]
pub enum IrError {
    #[error("pgdorm requires PostgreSQL 18+ (server_version_num >= {MIN_POSTGRES_VERSION}), connected to {actual}")]
    UnsupportedServerVersion { actual: u32 },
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn enforces_pg18_minimum() {
        assert!(PgCapabilities::from_version_num(170_005).is_err());
        let pg18 = PgCapabilities::from_version_num(180_000).unwrap();
        assert!(!pg18.is_pg19_or_newer());
        let pg19 = PgCapabilities::from_version_num(190_000).unwrap();
        assert!(pg19.is_pg19_or_newer());
    }
}
