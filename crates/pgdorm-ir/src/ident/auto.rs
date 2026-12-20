//! Deterministic readable PostgreSQL constraint and index identifier generation.

use sha2::{Digest, Sha256};

use super::{ConstraintKind, PG_MAX_IDENT_BYTES};

pub(super) const AUTO_HASH_LEN: usize = 6;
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

pub(super) fn ck_expr_slug(expr: &str) -> String {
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

pub(super) fn build_readable_prefix(kind: ConstraintKind, table: &str, parts: &[&str]) -> String {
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

/// Typed specification for deterministic PostgreSQL index identifier generation.
#[derive(Debug, Clone, Copy, Default)]
pub struct AutoIndexIdentSpec<'a> {
    pub table: &'a str,
    pub cols: &'a [&'a str],
    pub orders: &'a [&'a str],
    pub unique: bool,
    pub where_sql: Option<&'a str>,
    pub using: Option<&'a str>,
    pub opclasses: &'a [Option<&'a str>],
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
    auto_ix_ident_with_opclasses(&AutoIndexIdentSpec {
        table,
        cols,
        orders,
        unique,
        where_sql,
        using,
        opclasses: &[opclass],
    })
}

/// Deterministic auto-index identifier incorporating per-column operator classes.
///
/// Trailing `None` / whitespace-only entries are dropped so `[Some("foo"), None]` matches scalar
/// `Some("foo")`, while positional differences such as `[None, Some("foo")]` stay distinct.
pub fn auto_ix_ident_with_opclasses(spec: &AutoIndexIdentSpec<'_>) -> String {
    let normalized_ocs: Vec<&str> = spec
        .opclasses
        .iter()
        .map(|oc| oc.map_or("", str::trim))
        .collect();
    let end = normalized_ocs
        .iter()
        .rposition(|s| !s.is_empty())
        .map_or(0, |i| i + 1);
    let active_ocs = &normalized_ocs[..end];

    let mut parts = Vec::with_capacity(spec.cols.len() + spec.orders.len() + active_ocs.len() + 8);
    parts.extend_from_slice(spec.cols);
    parts.push("|");
    parts.extend_from_slice(spec.orders);
    parts.push("|");
    parts.push(if spec.unique { "u" } else { "n" });
    parts.push("|");
    parts.push(spec.where_sql.map_or("", str::trim));
    let using_owned = spec
        .using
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
    auto_pg_ident(ConstraintKind::Ix, spec.table, &parts)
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
