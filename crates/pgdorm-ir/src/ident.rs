//! PostgreSQL identifier quoting and deterministic clamping (<= 63 UTF-8 bytes with SHA-256 suffix).

use sha2::{Digest, Sha256};

/// PostgreSQL `NAMEDATALEN - 1` maximum identifier length in UTF-8 bytes.
pub const PG_MAX_IDENT_BYTES: usize = 63;

/// Append a PostgreSQL identifier into `out`, omitting `"` for safe unquoted identifiers
/// (`^[a-z_][a-z0-9_]*$` and not a PG 18 `R`/`T`/`C` keyword) and double-quoting otherwise.
pub fn push_quoted_ident(out: &mut String, name: &str) {
    if crate::keywords::is_safe_unquoted_ident(name) {
        out.push_str(name);
        return;
    }
    out.push('"');
    for ch in name.chars() {
        if ch == '"' {
            out.push('"');
        }
        out.push(ch);
    }
    out.push('"');
}

/// Return a PostgreSQL double-quoted identifier (`"` escaped as `""`).
pub fn quote_ident(name: &str) -> String {
    let mut out = String::with_capacity(name.len() + 2);
    push_quoted_ident(&mut out, name);
    out
}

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

/// Kind of auto-generated PostgreSQL constraint or index identifier.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum ConstraintKind {
    Pk,
    Uq,
    Fk,
    Ix,
    Ck,
    Tp,
    Tu,
    Nn,
}

impl ConstraintKind {
    pub const fn prefix(self) -> &'static str {
        match self {
            Self::Pk => "pk",
            Self::Uq => "uq",
            Self::Fk => "fk",
            Self::Ix => "ix",
            Self::Ck => "ck",
            Self::Tp => "tp",
            Self::Tu => "tu",
            Self::Nn => "nn",
        }
    }
}

impl std::str::FromStr for ConstraintKind {
    type Err = crate::IrError;

    fn from_str(raw: &str) -> Result<Self, Self::Err> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "pk" => Ok(Self::Pk),
            "uq" => Ok(Self::Uq),
            "fk" => Ok(Self::Fk),
            "ix" => Ok(Self::Ix),
            "ck" => Ok(Self::Ck),
            "tp" => Ok(Self::Tp),
            "tu" => Ok(Self::Tu),
            "nn" => Ok(Self::Nn),
            _ => Err(crate::IrError::InvalidConstraintKind {
                raw: raw.to_owned(),
            }),
        }
    }
}

/// Deterministically generate `<kind>_<8 lowercase a-z chars>` from SHA-256 of `(table, kind, parts...)`.
pub fn auto_pg_ident(kind: ConstraintKind, table: &str, parts: &[&str]) -> String {
    let prefix = kind.prefix();
    let mut hasher = Sha256::new();
    hasher.update((table.len() as u32).to_be_bytes());
    hasher.update(table.as_bytes());
    hasher.update((prefix.len() as u32).to_be_bytes());
    hasher.update(prefix.as_bytes());
    for part in parts {
        hasher.update((part.len() as u32).to_be_bytes());
        hasher.update(part.as_bytes());
    }
    let digest = hasher.finalize();
    let mut val = u64::from_be_bytes([
        digest[0], digest[1], digest[2], digest[3], digest[4], digest[5], digest[6], digest[7],
    ]);
    let mut out = String::with_capacity(prefix.len() + 9);
    out.push_str(prefix);
    out.push('_');
    for _ in 0..8 {
        out.push((b'a' + (val % 26) as u8) as char);
        val /= 26;
    }
    out
}

pub fn auto_pk_ident(table: &str, cols: &[&str]) -> String {
    auto_pg_ident(ConstraintKind::Pk, table, cols)
}

pub fn auto_uq_ident(table: &str, cols: &[&str]) -> String {
    auto_pg_ident(ConstraintKind::Uq, table, cols)
}

pub fn auto_fk_ident(table: &str, cols: &[&str], ref_table: &str, ref_cols: &[&str]) -> String {
    let mut parts = Vec::with_capacity(cols.len() + ref_cols.len() + 2);
    parts.extend_from_slice(cols);
    parts.push("->");
    parts.push(ref_table);
    parts.extend_from_slice(ref_cols);
    auto_pg_ident(ConstraintKind::Fk, table, &parts)
}

pub fn auto_ix_ident(
    table: &str,
    cols: &[&str],
    orders: &[&str],
    unique: bool,
    where_sql: Option<&str>,
    using: Option<&str>,
    opclass: Option<&str>,
) -> String {
    let mut parts = Vec::with_capacity(cols.len() + orders.len() + 9);
    parts.extend_from_slice(cols);
    parts.push("|");
    parts.extend_from_slice(orders);
    parts.push("|");
    parts.push(if unique { "u" } else { "n" });
    parts.push("|");
    parts.push(where_sql.map_or("", str::trim));
    let using_owned = using
        .map(str::trim)
        .filter(|u| !u.is_empty() && !u.eq_ignore_ascii_case("btree"))
        .map(str::to_ascii_lowercase);
    if let Some(ref u) = using_owned {
        parts.push("|u:");
        parts.push(u.as_str());
    }
    if let Some(oc) = opclass.map(str::trim).filter(|s| !s.is_empty()) {
        parts.push("|oc:");
        parts.push(oc);
    }
    auto_pg_ident(ConstraintKind::Ix, table, &parts)
}

pub fn auto_ck_ident(table: &str, expr_sql: &str) -> String {
    auto_pg_ident(ConstraintKind::Ck, table, &[expr_sql.trim()])
}

pub fn auto_temporal_ident(table: &str, cols: &[&str], range_col: &str, is_pk: bool) -> String {
    let mut parts = Vec::with_capacity(cols.len() + 1);
    parts.extend_from_slice(cols);
    parts.push(range_col);
    auto_pg_ident(
        if is_pk {
            ConstraintKind::Tp
        } else {
            ConstraintKind::Tu
        },
        table,
        &parts,
    )
}

pub fn auto_nn_ident(table: &str, col: &str) -> String {
    auto_pg_ident(ConstraintKind::Nn, table, &[col])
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

    #[test]
    fn quotes_and_escapes_identifiers() {
        assert_eq!(quote_ident("guest_id"), "guest_id");
        assert_eq!(quote_ident("order"), "\"order\"");
        assert_eq!(quote_ident("User"), "\"User\"");
        assert_eq!(quote_ident("a\"b\"c"), "\"a\"\"b\"\"c\"");
        let mut buf = String::from("SELECT ");
        push_quoted_ident(&mut buf, "weird\"col");
        assert_eq!(buf, "SELECT \"weird\"\"col\"");
    }

    #[test]
    fn auto_pg_ident_is_short_lowercase_alpha_and_deterministic() {
        let uq = auto_uq_ident("account", &["email"]);
        assert_eq!(uq.len(), 11);
        assert!(uq.starts_with("uq_"));
        assert!(uq[3..].bytes().all(|b| b.is_ascii_lowercase()));
        assert_eq!(uq, auto_uq_ident("account", &["email"]));
        assert_ne!(uq, auto_uq_ident("account", &["name"]));
        assert_ne!(uq, auto_pk_ident("account", &["email"]));
        assert!(
            auto_fk_ident("order", &["account_id"], "account", &["account_id"]).starts_with("fk_")
        );
        let base_ix = auto_ix_ident("order", &["account_id"], &[], false, None, None, None);
        assert!(base_ix.starts_with("ix_"));
        assert_eq!(
            base_ix,
            auto_ix_ident(
                "order",
                &["account_id"],
                &[],
                false,
                None,
                Some("btree"),
                None
            )
        );
        assert_eq!(
            base_ix,
            auto_ix_ident(
                "order",
                &["account_id"],
                &[],
                false,
                None,
                Some("BTREE"),
                Some("")
            )
        );
        let gist_ix = auto_ix_ident(
            "order",
            &["account_id"],
            &[],
            false,
            None,
            Some("gist"),
            None,
        );
        let oc_ix = auto_ix_ident(
            "order",
            &["account_id"],
            &[],
            false,
            None,
            None,
            Some("varchar_pattern_ops"),
        );
        assert_ne!(base_ix, gist_ix);
        assert_ne!(base_ix, oc_ix);
        assert_ne!(gist_ix, oc_ix);
        assert!(auto_ck_ident("room", "max_guests > 0").starts_with("ck_"));
        assert!(auto_temporal_ident("stay", &["room_id"], "during", true).starts_with("tp_"));
        assert!(auto_temporal_ident("stay", &["room_id"], "during", false).starts_with("tu_"));
        assert!(auto_nn_ident("room", "code").starts_with("nn_"));
    }

    mod prop {
        use proptest::prelude::*;

        use super::{clamp_pg_ident, push_quoted_ident, quote_ident, PG_MAX_IDENT_BYTES};

        proptest! {
            #[test]
            fn clamp_pg_ident_respects_utf8_and_63_byte_limit(name in "\\PC{0,200}") {
                let clamped = clamp_pg_ident(&name);
                prop_assert!(clamped.len() <= PG_MAX_IDENT_BYTES);
                if name.len() <= PG_MAX_IDENT_BYTES {
                    prop_assert_eq!(&clamped, &name);
                }
                prop_assert_eq!(clamp_pg_ident(&clamped), clamped);
            }

            #[test]
            fn quote_ident_roundtrips_arbitrary_unicode(name in "\\PC{0,120}") {
                let quoted = quote_ident(&name);
                let mut pushed = String::new();
                push_quoted_ident(&mut pushed, &name);
                prop_assert_eq!(&quoted, &pushed);
                if quoted.starts_with('"') && quoted.ends_with('"') && quoted.len() >= 2 {
                    let unescaped = quoted[1..quoted.len() - 1].replace("\"\"", "\"");
                    prop_assert_eq!(unescaped, name);
                } else {
                    prop_assert_eq!(quoted, name);
                }
            }
        }
    }
}
