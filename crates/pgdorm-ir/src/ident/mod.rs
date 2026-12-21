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
    Ex,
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
            Self::Ex => "ex",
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
            "ex" => Ok(Self::Ex),
            _ => Err(crate::IrError::InvalidConstraintKind {
                raw: raw.to_owned(),
            }),
        }
    }
}

mod auto;
#[cfg(test)]
mod auto_tests;

pub use auto::{
    auto_ck_ident, auto_fk_ident, auto_ix_ident, auto_ix_ident_with_opclasses, auto_nn_ident,
    auto_pg_ident, auto_pk_ident, auto_temporal_ident, auto_uq_ident, AutoIndexIdentSpec,
};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn clamps_quotes_and_parses_all_constraint_kinds() {
        assert_eq!(clamp_pg_ident("short_ident"), "short_ident");
        let long = "idx_very_long_table_name_with_many_segments_and_composite_foreign_key_cols";
        let clamped = clamp_pg_ident(long);
        assert!(clamped.len() <= PG_MAX_IDENT_BYTES);
        assert_eq!(
            clamped,
            "idx_very_long_table_name_with_many_segments_and_compos_7301ace6"
        );

        for (raw, expected) in [
            ("guest_id", "guest_id"),
            ("order", "\"order\""),
            ("User", "\"User\""),
            ("a\"b\"c", "\"a\"\"b\"\"c\""),
        ] {
            assert_eq!(quote_ident(raw), expected);
        }
        let mut buf = String::from("SELECT ");
        push_quoted_ident(&mut buf, "weird\"col");
        assert_eq!(buf, "SELECT \"weird\"\"col\"");

        for (raw, kind) in [
            ("pk", ConstraintKind::Pk),
            ("uq", ConstraintKind::Uq),
            ("fk", ConstraintKind::Fk),
            ("ix", ConstraintKind::Ix),
            ("ck", ConstraintKind::Ck),
            ("tp", ConstraintKind::Tp),
            ("tu", ConstraintKind::Tu),
            ("nn", ConstraintKind::Nn),
            ("ex", ConstraintKind::Ex),
        ] {
            assert_eq!(raw.parse::<ConstraintKind>(), Ok(kind));
            assert_eq!(
                format!(" {} ", raw.to_ascii_uppercase()).parse::<ConstraintKind>(),
                Ok(kind)
            );
            assert_eq!(kind.prefix(), raw);
        }
        assert!(matches!(
            "bogus".parse::<ConstraintKind>(),
            Err(crate::IrError::InvalidConstraintKind { .. })
        ));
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

        #[test]
        fn clamp_pg_ident_separates_multibyte_inputs_at_boundary() {
            let base_prefix = "äöü🐘".repeat(5); // 50 bytes, just before byte 54 boundary
            let mut seen = std::collections::HashSet::new();
            for i in 0..200 {
                let candidate = format!("{base_prefix}suffix_segment_{i}");
                assert!(candidate.len() > PG_MAX_IDENT_BYTES);
                let clamped = clamp_pg_ident(&candidate);
                assert!(clamped.len() <= PG_MAX_IDENT_BYTES);
                assert!(seen.insert(clamped));
            }
        }
    }
}
