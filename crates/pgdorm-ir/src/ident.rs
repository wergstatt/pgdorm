//! Deterministic PostgreSQL identifier clamping (<= 63 UTF-8 bytes with SHA-256 suffix).

use sha2::{Digest, Sha256};

/// PostgreSQL `NAMEDATALEN - 1` maximum identifier length in UTF-8 bytes.
pub const PG_MAX_IDENT_BYTES: usize = 63;

/// Deterministically clamp a PostgreSQL identifier to `<= 63` UTF-8 bytes with an 8-hex SHA-256 suffix.
pub fn clamp_pg_ident(name: &str) -> String {
    if name.len() <= PG_MAX_IDENT_BYTES {
        return name.to_owned();
    }
    let hash = Sha256::digest(name.as_bytes());
    let digest = format!(
        "{:02x}{:02x}{:02x}{:02x}",
        hash[0], hash[1], hash[2], hash[3]
    );
    let max_prefix = PG_MAX_IDENT_BYTES - 9;
    let mut end = max_prefix;
    while end > 0 && !name.is_char_boundary(end) {
        end -= 1;
    }
    let prefix = name[..end].trim_end_matches('_');
    format!("{prefix}_{digest}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn clamps_long_identifiers_deterministically_matching_sha256() {
        assert_eq!(clamp_pg_ident("short_ident"), "short_ident");
        let long = "idx_very_long_table_name_with_many_segments_and_composite_foreign_key_cols";
        let clamped = clamp_pg_ident(long);
        assert!(clamped.len() <= PG_MAX_IDENT_BYTES);
        assert_eq!(
            clamped,
            "idx_very_long_table_name_with_many_segments_and_compos_7301ace6"
        );
    }
}
