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

const AUTO_HASH_LEN: usize = 6;
const AUTO_SEP_UNTRUNCATED: &str = "__";
const AUTO_SEP_TRUNCATED: &str = "___";

fn hash6_bytes(kind: ConstraintKind, table: &str, parts: &[&str]) -> [u8; AUTO_HASH_LEN] {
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
    let mut out = [0u8; AUTO_HASH_LEN];
    for slot in &mut out {
        *slot = b'a' + (val % 26) as u8;
        val /= 26;
    }
    out
}

fn push_segment(out: &mut String, seg: &str) {
    if !seg.is_empty() {
        out.push_str(AUTO_SEP_UNTRUNCATED);
        out.push_str(seg);
    }
}

fn ck_expr_slug(expr: &str) -> String {
    let mut out = String::with_capacity(expr.len());
    let mut in_token = false;
    for b in expr.bytes() {
        if b.is_ascii_alphanumeric() {
            if !in_token && !out.is_empty() {
                out.push('_');
            }
            out.push(b.to_ascii_lowercase() as char);
            in_token = true;
        } else {
            in_token = false;
        }
    }
    out
}

fn build_readable_prefix(kind: ConstraintKind, table: &str, parts: &[&str]) -> String {
    let mut out = String::from(kind.prefix());
    push_segment(&mut out, table);
    match kind {
        ConstraintKind::Pk => {
            if parts.len() > 1 {
                for part in parts {
                    push_segment(&mut out, part);
                }
            }
        }
        ConstraintKind::Uq
        | ConstraintKind::Tp
        | ConstraintKind::Tu
        | ConstraintKind::Nn
        | ConstraintKind::Ex => {
            for part in parts {
                push_segment(&mut out, part);
            }
        }
        ConstraintKind::Ix => {
            for part in parts.iter().take_while(|&&p| p != "|") {
                push_segment(&mut out, part);
            }
        }
        ConstraintKind::Fk => {
            if let Some(arrow) = parts.iter().position(|&p| p == "->") {
                for part in &parts[..arrow] {
                    push_segment(&mut out, part);
                }
                if let Some(ref_table) = parts.get(arrow + 1) {
                    push_segment(&mut out, ref_table);
                }
            } else {
                for part in parts {
                    push_segment(&mut out, part);
                }
            }
        }
        ConstraintKind::Ck => {
            for part in parts {
                let slug = ck_expr_slug(part);
                push_segment(&mut out, &slug);
            }
        }
    }
    out
}

fn finalize_auto_ident(readable: &str, hash: &[u8; AUTO_HASH_LEN]) -> String {
    let untruncated_suffix = AUTO_SEP_UNTRUNCATED.len() + AUTO_HASH_LEN;
    if readable.len() + untruncated_suffix <= PG_MAX_IDENT_BYTES {
        let mut out = String::with_capacity(readable.len() + untruncated_suffix);
        out.push_str(readable);
        out.push_str(AUTO_SEP_UNTRUNCATED);
        for &b in hash {
            out.push(b as char);
        }
        return out;
    }
    let truncated_suffix = AUTO_SEP_TRUNCATED.len() + AUTO_HASH_LEN;
    let mut end = PG_MAX_IDENT_BYTES - truncated_suffix;
    while end > 0 && !readable.is_char_boundary(end) {
        end -= 1;
    }
    let prefix = readable[..end].trim_end_matches('_');
    let mut out = String::with_capacity(prefix.len() + truncated_suffix);
    out.push_str(prefix);
    out.push_str(AUTO_SEP_TRUNCATED);
    for &b in hash {
        out.push(b as char);
    }
    out
}

/// Deterministically generate a readable PostgreSQL constraint/index name capped at 63 UTF-8 bytes:
/// `<kind>__<table>[__<slug>...]__<h6` when `<= 63` bytes, or `<truncated>___<h6` when clamped.
pub fn auto_pg_ident(kind: ConstraintKind, table: &str, parts: &[&str]) -> String {
    let hash = hash6_bytes(kind, table, parts);
    let readable = build_readable_prefix(kind, table, parts);
    finalize_auto_ident(&readable, &hash)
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
    auto_ix_ident_with_opclasses(table, cols, orders, unique, where_sql, using, &[opclass])
}

/// Deterministic auto-index identifier incorporating per-column operator classes.
///
/// Trailing `None` / whitespace-only entries are dropped so `[Some("foo"), None]` matches scalar
/// `Some("foo")`, while positional differences such as `[None, Some("foo")]` stay distinct.
pub fn auto_ix_ident_with_opclasses(
    table: &str,
    cols: &[&str],
    orders: &[&str],
    unique: bool,
    where_sql: Option<&str>,
    using: Option<&str>,
    opclasses: &[Option<&str>],
) -> String {
    let normalized_ocs: Vec<&str> = opclasses
        .iter()
        .map(|oc| oc.map_or("", str::trim))
        .collect();
    let end = normalized_ocs
        .iter()
        .rposition(|s| !s.is_empty())
        .map_or(0, |i| i + 1);
    let active_ocs = &normalized_ocs[..end];

    let mut parts = Vec::with_capacity(cols.len() + orders.len() + active_ocs.len() + 8);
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
    if !active_ocs.is_empty() {
        parts.push("|oc:");
        parts.extend_from_slice(active_ocs);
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

    fn split_hash_suffix(ident: &str) -> (&str, &str, &str) {
        let hash_start = ident.len() - AUTO_HASH_LEN;
        let hash = &ident[hash_start..];
        assert_eq!(hash.len(), AUTO_HASH_LEN);
        assert!(hash.bytes().all(|b| b.is_ascii_lowercase()));
        let before_hash = &ident[..hash_start];
        if let Some(prefix) = before_hash.strip_suffix("___") {
            (prefix, "___", hash)
        } else if let Some(prefix) = before_hash.strip_suffix("__") {
            (prefix, "__", hash)
        } else {
            panic!("auto ident missing __ or ___ delimiter before hash: {ident}");
        }
    }

    #[test]
    fn auto_pg_ident_emits_readable_pk_uq_fk_names() {
        let pk_single = auto_pk_ident("room", &["room_id"]);
        assert_eq!(split_hash_suffix(&pk_single).0, "pk__room");
        assert_eq!(split_hash_suffix(&pk_single).1, "__");
        assert_ne!(pk_single, auto_pk_ident("room", &["other_id"]));

        let pk_comp = auto_pk_ident("room_tag", &["room_id", "tag_id"]);
        assert_eq!(
            split_hash_suffix(&pk_comp).0,
            "pk__room_tag__room_id__tag_id"
        );
        assert_eq!(split_hash_suffix(&pk_comp).1, "__");

        let uq = auto_uq_ident("account", &["email"]);
        assert_eq!(split_hash_suffix(&uq).0, "uq__account__email");
        assert_eq!(split_hash_suffix(&uq).1, "__");
        assert_eq!(uq, auto_uq_ident("account", &["email"]));
        assert_ne!(uq, auto_uq_ident("account", &["name"]));
        assert_ne!(uq, auto_pk_ident("account", &["email"]));

        let uq_multi = auto_uq_ident("room", &["dormitory_id", "number"]);
        assert_eq!(
            split_hash_suffix(&uq_multi).0,
            "uq__room__dormitory_id__number"
        );

        let fk = auto_fk_ident("order", &["account_id"], "account", &["account_id"]);
        assert_eq!(split_hash_suffix(&fk).0, "fk__order__account_id__account");
        assert_eq!(split_hash_suffix(&fk).1, "__");
        let fk_comp = auto_fk_ident(
            "stay",
            &["dorm_id", "room_no"],
            "room",
            &["dorm_id", "number"],
        );
        assert_eq!(
            split_hash_suffix(&fk_comp).0,
            "fk__stay__dorm_id__room_no__room"
        );
        let fk_other_ref_col = auto_fk_ident(
            "stay",
            &["dorm_id", "room_no"],
            "room",
            &["dorm_id", "code"],
        );
        assert_eq!(
            split_hash_suffix(&fk_comp).0,
            split_hash_suffix(&fk_other_ref_col).0
        );
        assert_ne!(fk_comp, fk_other_ref_col);
        let fk_fallback = auto_pg_ident(ConstraintKind::Fk, "order", &["account_id", "account"]);
        assert_eq!(
            split_hash_suffix(&fk_fallback).0,
            "fk__order__account_id__account"
        );
    }

    #[test]
    fn auto_pg_ident_emits_readable_ck_temporal_nn_names() {
        let ck = auto_ck_ident("room", "max_guests > 0");
        assert_eq!(split_hash_suffix(&ck).0, "ck__room__max_guests_0");
        assert_eq!(split_hash_suffix(&ck).1, "__");
        let ck_complex = auto_ck_ident("room", "  ___LENGTH(Code) >= 1 AND code != ''___  ");
        assert_eq!(
            split_hash_suffix(&ck_complex).0,
            "ck__room__length_code_1_and_code"
        );
        let ck_empty_slug = auto_ck_ident("room", "  >= != () ");
        assert_eq!(split_hash_suffix(&ck_empty_slug).0, "ck__room");
        assert_eq!(split_hash_suffix(&ck_empty_slug).1, "__");
        assert_ne!(
            auto_ck_ident("room", "max_guests > 0"),
            auto_ck_ident("room", "max_guests < 0")
        );

        let tp = auto_temporal_ident("stay", &["room_id"], "during", true);
        assert_eq!(split_hash_suffix(&tp).0, "tp__stay__room_id__during");
        let tu = auto_temporal_ident("stay", &["room_id"], "during", false);
        assert_eq!(split_hash_suffix(&tu).0, "tu__stay__room_id__during");
        let tu_multi = auto_temporal_ident("stay", &["dorm_id", "room_id"], "during", false);
        assert_eq!(
            split_hash_suffix(&tu_multi).0,
            "tu__stay__dorm_id__room_id__during"
        );
        let tu_no_eq = auto_temporal_ident("stay", &[], "during", false);
        assert_eq!(split_hash_suffix(&tu_no_eq).0, "tu__stay__during");
        assert_ne!(tp, tu);

        let nn = auto_nn_ident("room", "code");
        assert_eq!(split_hash_suffix(&nn).0, "nn__room__code");
        assert_eq!(split_hash_suffix(&nn).1, "__");

        assert_eq!(ConstraintKind::Ex.prefix(), "ex");
        assert_eq!("ex".parse::<ConstraintKind>(), Ok(ConstraintKind::Ex));
        assert_eq!(" EX ".parse::<ConstraintKind>(), Ok(ConstraintKind::Ex));
        let ex = auto_pg_ident(ConstraintKind::Ex, "booking", &["room_id", "during"]);
        assert_eq!(split_hash_suffix(&ex).0, "ex__booking__room_id__during");
        assert_eq!(split_hash_suffix(&ex).1, "__");
    }

    #[test]
    fn auto_ix_ident_keeps_options_in_hash_and_columns_in_prefix() {
        let base_ix = auto_ix_ident("order", &["account_id"], &[], false, None, None, None);
        assert_eq!(split_hash_suffix(&base_ix).0, "ix__order__account_id");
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
        let desc_ix = auto_ix_ident("order", &["account_id"], &["DESC"], false, None, None, None);
        let uniq_ix = auto_ix_ident("order", &["account_id"], &[], true, None, None, None);
        let partial_ix = auto_ix_ident(
            "order",
            &["account_id"],
            &[],
            false,
            Some("deleted_at IS NULL"),
            None,
            None,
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

        let variants = [base_ix, desc_ix, uniq_ix, partial_ix, gist_ix, oc_ix];
        for v in &variants {
            assert_eq!(split_hash_suffix(v).0, "ix__order__account_id");
            assert_eq!(split_hash_suffix(v).1, "__");
        }
        let unique_set: std::collections::HashSet<&str> =
            variants.iter().map(String::as_str).collect();
        assert_eq!(unique_set.len(), variants.len());

        let multi_ix = auto_ix_ident(
            "guest",
            &["last_name", "expr_1a2b3c4d"],
            &["DESC", "ASC"],
            true,
            Some("active"),
            Some("gin"),
            Some("gin_trgm_ops"),
        );
        assert_eq!(
            split_hash_suffix(&multi_ix).0,
            "ix__guest__last_name__expr_1a2b3c4d"
        );
    }

    #[test]
    fn auto_ix_ident_with_opclasses_distinguishes_positions_and_preserves_scalar() {
        let scalar = auto_ix_ident(
            "guest",
            &["first_name", "last_name"],
            &[],
            false,
            None,
            None,
            Some("text_pattern_ops"),
        );
        let first_only = auto_ix_ident_with_opclasses(
            "guest",
            &["first_name", "last_name"],
            &[],
            false,
            None,
            None,
            &[Some("text_pattern_ops"), None],
        );
        let second_only = auto_ix_ident_with_opclasses(
            "guest",
            &["first_name", "last_name"],
            &[],
            false,
            None,
            None,
            &[None, Some("text_pattern_ops")],
        );
        let both_same = auto_ix_ident_with_opclasses(
            "guest",
            &["first_name", "last_name"],
            &[],
            false,
            None,
            None,
            &[Some("text_pattern_ops"), Some("text_pattern_ops")],
        );
        let both_swapped = auto_ix_ident_with_opclasses(
            "guest",
            &["first_name", "last_name"],
            &[],
            false,
            None,
            None,
            &[Some("text_pattern_ops"), Some("varchar_pattern_ops")],
        );
        let both_reversed = auto_ix_ident_with_opclasses(
            "guest",
            &["first_name", "last_name"],
            &[],
            false,
            None,
            None,
            &[Some("varchar_pattern_ops"), Some("text_pattern_ops")],
        );
        let none_all = auto_ix_ident_with_opclasses(
            "guest",
            &["first_name", "last_name"],
            &[],
            false,
            None,
            None,
            &[None, Some("   ")],
        );
        let base = auto_ix_ident(
            "guest",
            &["first_name", "last_name"],
            &[],
            false,
            None,
            None,
            None,
        );
        assert_eq!(scalar, first_only);
        assert_eq!(base, none_all);
        let distinct: std::collections::HashSet<&str> = [
            base.as_str(),
            first_only.as_str(),
            second_only.as_str(),
            both_same.as_str(),
            both_swapped.as_str(),
            both_reversed.as_str(),
        ]
        .into_iter()
        .collect();
        assert_eq!(distinct.len(), 6);
    }

    #[test]
    fn auto_pg_ident_clamps_at_63_bytes_with_triple_underscore_and_utf8_safety() {
        // Exactly 63 bytes: "pk__" (4) + 51-byte table + "__" (2) + 6-byte hash = 63
        let exact_table = "a".repeat(51);
        let exact = auto_pk_ident(&exact_table, &["id"]);
        assert_eq!(exact.len(), PG_MAX_IDENT_BYTES);
        let (exact_prefix, exact_sep, _) = split_hash_suffix(&exact);
        assert_eq!(exact_sep, "__");
        assert_eq!(exact_prefix, format!("pk__{exact_table}"));

        // 64 bytes unclamped -> truncated to 54 bytes + "___" + 6-byte hash = 63
        let over_table = "a".repeat(52);
        let over = auto_pk_ident(&over_table, &["id"]);
        assert_eq!(over.len(), PG_MAX_IDENT_BYTES);
        let (over_prefix, over_sep, _) = split_hash_suffix(&over);
        assert_eq!(over_sep, "___");
        assert_eq!(over_prefix.len(), 54);
        assert_eq!(over_prefix, format!("pk__{}", "a".repeat(50)));

        // Truncation landing on `__` trims trailing underscores before `___<h6`
        let boundary_table = "t".repeat(48); // "uq__" (4) + 48 = 52, then "__col" puts "__" at 52..54
        let boundary = auto_uq_ident(&boundary_table, &["col_name"]);
        assert!(boundary.len() <= PG_MAX_IDENT_BYTES);
        let (boundary_prefix, boundary_sep, _) = split_hash_suffix(&boundary);
        assert_eq!(boundary_sep, "___");
        assert!(!boundary_prefix.ends_with('_'));
        assert_eq!(boundary_prefix, format!("uq__{boundary_table}"));

        // Multi-byte UTF-8 character straddling byte 54 backs up to a char boundary
        let emoji_table = format!("{}{}", "🐘".repeat(13), "tail");
        let utf8_clamped = auto_pk_ident(&emoji_table, &["id"]);
        assert!(utf8_clamped.len() <= PG_MAX_IDENT_BYTES);
        let (utf8_prefix, utf8_sep, _) = split_hash_suffix(&utf8_clamped);
        assert_eq!(utf8_sep, "___");
        assert_eq!(utf8_prefix, format!("pk__{}", "🐘".repeat(12)));
        assert_eq!(utf8_clamped.len(), 4 + 48 + 3 + 6);

        // Distinct long inputs sharing a 54-byte prefix produce distinct hashes
        let long_a = auto_uq_ident(&"x".repeat(52), &["col_alpha"]);
        let long_b = auto_uq_ident(&"x".repeat(52), &["col_beta"]);
        assert_eq!(split_hash_suffix(&long_a).0, split_hash_suffix(&long_b).0);
        assert_ne!(long_a, long_b);
    }

    mod prop {
        use proptest::prelude::*;

        use super::{
            auto_ck_ident, auto_pg_ident, build_readable_prefix, ck_expr_slug, clamp_pg_ident,
            push_quoted_ident, quote_ident, ConstraintKind, AUTO_HASH_LEN, PG_MAX_IDENT_BYTES,
        };

        fn arb_kind() -> impl Strategy<Value = ConstraintKind> {
            prop_oneof![
                Just(ConstraintKind::Pk),
                Just(ConstraintKind::Uq),
                Just(ConstraintKind::Fk),
                Just(ConstraintKind::Ix),
                Just(ConstraintKind::Ck),
                Just(ConstraintKind::Tp),
                Just(ConstraintKind::Tu),
                Just(ConstraintKind::Nn),
                Just(ConstraintKind::Ex),
            ]
        }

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

            #[test]
            fn auto_pg_ident_respects_63_byte_limit_utf8_delimiter_and_determinism(
                kind in arb_kind(),
                table in "\\PC{0,100}",
                parts in prop::collection::vec("\\PC{0,60}", 0..6),
            ) {
                let part_refs: Vec<&str> = parts.iter().map(String::as_str).collect();
                let ident = auto_pg_ident(kind, &table, &part_refs);
                prop_assert!(ident.len() <= PG_MAX_IDENT_BYTES);
                prop_assert!(ident.starts_with(kind.prefix()));
                prop_assert_eq!(&ident, &auto_pg_ident(kind, &table, &part_refs));

                let hash_start = ident.len() - AUTO_HASH_LEN;
                let hash = &ident[hash_start..];
                prop_assert!(hash.bytes().all(|b| b.is_ascii_lowercase()));

                let readable = build_readable_prefix(kind, &table, &part_refs);
                if readable.len() + 2 + AUTO_HASH_LEN <= PG_MAX_IDENT_BYTES {
                    let expected = format!("{readable}__{hash}");
                    prop_assert_eq!(&ident, &expected);
                } else {
                    let before_hash = &ident[..hash_start];
                    prop_assert!(before_hash.ends_with("___"));
                    let trimmed_prefix = &before_hash[..before_hash.len() - 3];
                    prop_assert!(!trimmed_prefix.ends_with('_'));
                    prop_assert!(trimmed_prefix.len() <= PG_MAX_IDENT_BYTES - 9);
                    prop_assert!(readable.starts_with(trimmed_prefix));
                }
            }

            #[test]
            fn auto_pg_ident_separates_distinct_snake_inputs(
                kind in arb_kind(),
                table in "[a-z][a-z0-9_]{0,30}",
                col_a in "[a-z][a-z0-9_]{0,20}",
                col_b in "[a-z][a-z0-9_]{0,20}",
            ) {
                prop_assume!(col_a != col_b);
                let id_a = auto_pg_ident(kind, &table, &[col_a.as_str()]);
                let id_b = auto_pg_ident(kind, &table, &[col_b.as_str()]);
                prop_assert_ne!(id_a, id_b);
            }

            #[test]
            fn auto_ck_ident_slug_is_clean_ascii_snake(
                table in "[a-z][a-z0-9_]{0,20}",
                expr in "\\PC{0,120}",
            ) {
                let slug = ck_expr_slug(&expr);
                prop_assert!(slug.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_'));
                prop_assert!(!slug.starts_with('_'));
                prop_assert!(!slug.ends_with('_'));
                prop_assert!(!slug.contains("__"));

                let ident = auto_ck_ident(&table, &expr);
                let expected_prefix = format!("ck__{table}");
                prop_assert!(ident.len() <= PG_MAX_IDENT_BYTES);
                prop_assert!(ident.starts_with(&expected_prefix));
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
