//! PostgreSQL 18+ Schema IR, Relation AST, and capability definitions.

/// Minimum supported PostgreSQL `server_version_num` (PostgreSQL 18.0).
pub const MIN_POSTGRES_VERSION: u32 = 180_000;

/// PostgreSQL 19.0 `server_version_num`.
pub const POSTGRES_19_VERSION: u32 = 190_000;

/// Returns `true` if the connected PostgreSQL server satisfies `pgdorm`'s PG 18+ requirement.
pub const fn is_supported_version(server_version_num: u32) -> bool {
    server_version_num >= MIN_POSTGRES_VERSION
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn enforces_pg18_minimum() {
        assert!(!is_supported_version(170_005));
        assert!(is_supported_version(MIN_POSTGRES_VERSION));
        assert!(is_supported_version(POSTGRES_19_VERSION));
    }
}
