//! Validation and formatting helpers for schema identifiers, collations, operators, and storage params.

use crate::ident::PG_MAX_IDENT_BYTES;
use crate::keywords::is_ascii_lower_ident;
use crate::schema::ExcludeConstraintDef;
use crate::IrError;

/// Validated PostgreSQL index `WITH (key = value)` storage parameter.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct StorageParam {
    key: String,
    value_sql: String,
}

impl StorageParam {
    /// Validate a storage parameter `(key, value)` pair and construct a formatted SQL entry.
    pub fn new(key: impl AsRef<str>, value: impl AsRef<str>) -> Result<Self, IrError> {
        let key = key.as_ref();
        let value_sql = validate_storage_param(key, value.as_ref())?;
        Ok(Self {
            key: key.to_owned(),
            value_sql,
        })
    }

    pub fn key(&self) -> &str {
        &self.key
    }

    pub fn value_sql(&self) -> &str {
        &self.value_sql
    }
}

/// Validate a PostgreSQL index operator class identifier path (`opclass` or `schema.opclass`).
pub fn validate_opclass(opclass: &str) -> Result<(), IrError> {
    let trimmed = opclass.trim();
    if !trimmed.is_empty() && !crate::types::validate_sql_ident_path(trimmed) {
        return Err(IrError::InvalidIndexOpclass {
            raw: opclass.to_owned(),
        });
    }
    Ok(())
}

/// Validate every entry in a per-column index operator class slice.
pub fn validate_opclasses(opclasses: &[Option<String>]) -> Result<(), IrError> {
    for oc in opclasses.iter().flatten() {
        validate_opclass(oc)?;
    }
    Ok(())
}

fn unquote_collation_segment(raw: &str, seg: &str) -> Result<String, IrError> {
    let s = seg.trim();
    if let Some(inner) = s.strip_prefix('"').and_then(|rest| rest.strip_suffix('"')) {
        if inner.is_empty() || !is_valid_doubled_quote_body(inner, '"') {
            return Err(IrError::InvalidCollation {
                raw: raw.to_owned(),
            });
        }
        return Ok(inner.replace("\"\"", "\""));
    }
    let mut chars = s.chars();
    let valid = matches!(chars.next(), Some(c) if c.is_ascii_alphabetic() || c == '_')
        && chars.all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '$');
    if !valid {
        return Err(IrError::InvalidCollation {
            raw: raw.to_owned(),
        });
    }
    Ok(s.to_owned())
}

/// Parse and strictly validate a 1- or 2-segment PostgreSQL collation identifier path
/// (`name` or `schema.name`, optionally double-quoted).
pub fn parse_collation_name(raw: &str) -> Result<(Option<String>, String), IrError> {
    let trimmed = raw.trim();
    if trimmed.is_empty() || trimmed.contains('\0') {
        return Err(IrError::InvalidCollation {
            raw: raw.to_owned(),
        });
    }
    let (parts, unclosed) = split_outside_double_quotes(trimmed, '.');
    if unclosed || !(1..=2).contains(&parts.len()) {
        return Err(IrError::InvalidCollation {
            raw: raw.to_owned(),
        });
    }
    if parts.len() == 2 {
        Ok((
            Some(unquote_collation_segment(raw, parts[0])?),
            unquote_collation_segment(raw, parts[1])?,
        ))
    } else {
        Ok((None, unquote_collation_segment(raw, parts[0])?))
    }
}

/// Validate `CREATE COLLATION` target identifiers, provider (`icu`, `libc`, `builtin`), and locale.
pub fn validate_collation_def(
    schema: &str,
    name: &str,
    provider: &str,
    locale: &str,
) -> Result<(), IrError> {
    if schema.trim().is_empty() || schema.contains('\0') {
        return Err(IrError::InvalidCollation {
            raw: schema.to_owned(),
        });
    }
    if name.trim().is_empty() || name.contains('\0') {
        return Err(IrError::InvalidCollation {
            raw: name.to_owned(),
        });
    }
    let prov = provider.trim().to_ascii_lowercase();
    if !matches!(prov.as_str(), "icu" | "libc" | "builtin") {
        return Err(IrError::InvalidCollation {
            raw: provider.to_owned(),
        });
    }
    if locale.is_empty() || locale.contains('\0') {
        return Err(IrError::InvalidCollation {
            raw: locale.to_owned(),
        });
    }
    Ok(())
}

impl ExcludeConstraintDef {
    /// Validate that the constraint has at least one element and every operator is lexically valid.
    pub fn validate(&self) -> Result<(), IrError> {
        if self.elements.is_empty() {
            return Err(IrError::InvalidExcludeConstraint {
                reason: "EXCLUDE constraint requires at least one element".to_owned(),
            });
        }
        for (col, op) in &self.elements {
            if col.trim().is_empty() {
                return Err(IrError::InvalidExcludeConstraint {
                    reason: "EXCLUDE constraint column must be non-empty".to_owned(),
                });
            }
            validate_pg_operator(op)?;
        }
        Ok(())
    }
}

/// Split `raw` on `delim` outside double-quoted segments (honoring `""` escapes).
/// Returns `(parts, unclosed_quote)`.
pub(crate) fn split_outside_double_quotes(raw: &str, delim: char) -> (Vec<&str>, bool) {
    let mut parts = Vec::new();
    let mut start = 0usize;
    let mut in_quotes = false;
    let bytes = raw.as_bytes();
    let delim_byte = delim as u8;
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
            b if b == delim_byte && !in_quotes => {
                parts.push(&raw[start..i]);
                start = i + 1;
            }
            _ => {}
        }
        i += 1;
    }
    parts.push(&raw[start..]);
    (parts, in_quotes)
}

/// Validate a plain lowercase PostgreSQL identifier (`^[a-z_][a-z0-9_]*$`, `<= 63` bytes).
pub fn is_valid_plain_pg_ident(raw: &str) -> bool {
    raw.len() <= PG_MAX_IDENT_BYTES && is_ascii_lower_ident(raw, true)
}

/// Strictly validate a PostgreSQL lexical operator symbol (PostgreSQL §4.1.3).
///
/// Permits only `[+\-*/<>=~!@#%^&|`?]` (1..=63 bytes), rejects comment tokens (`--`, `/*`, `*/`),
/// and enforces PostgreSQL's rule that multi-character operators cannot end in `+` or `-` unless
/// they also contain at least one of `~!@#%^&|`?`.
pub fn validate_pg_operator(op: &str) -> Result<(), IrError> {
    let err = || IrError::InvalidOperator { raw: op.to_owned() };
    if op.is_empty() || op.len() > PG_MAX_IDENT_BYTES {
        return Err(err());
    }
    let bytes = op.as_bytes();
    if !bytes.iter().all(|&b| is_pg_operator_byte(b)) {
        return Err(err());
    }
    if op.contains("--") || op.contains("/*") || op.contains("*/") {
        return Err(err());
    }
    if bytes.len() > 1
        && matches!(bytes[bytes.len() - 1], b'+' | b'-')
        && !bytes.iter().any(|&b| is_pg_special_op_byte(b))
    {
        return Err(err());
    }
    Ok(())
}

fn is_pg_operator_byte(b: u8) -> bool {
    matches!(
        b,
        b'+' | b'-'
            | b'*'
            | b'/'
            | b'<'
            | b'>'
            | b'='
            | b'~'
            | b'!'
            | b'@'
            | b'#'
            | b'%'
            | b'^'
            | b'&'
            | b'|'
            | b'`'
            | b'?'
    )
}

fn is_pg_special_op_byte(b: u8) -> bool {
    matches!(
        b,
        b'~' | b'!' | b'@' | b'#' | b'%' | b'^' | b'&' | b'|' | b'`' | b'?'
    )
}

/// Validate that `inner` contains no NUL bytes and only doubled occurrences of `quote`.
pub(crate) fn is_valid_doubled_quote_body(inner: &str, quote: char) -> bool {
    if inner.contains('\0') {
        return false;
    }
    let mut chars = inner.chars();
    while let Some(ch) = chars.next() {
        if ch == quote && chars.next() != Some(quote) {
            return false;
        }
    }
    true
}

fn is_valid_single_quoted_literal(raw: &str) -> bool {
    raw.strip_prefix('\'')
        .and_then(|s| s.strip_suffix('\''))
        .is_some_and(|inner| is_valid_doubled_quote_body(inner, '\''))
}

fn is_signed_int_or_float(raw: &str) -> bool {
    let digits = raw.strip_prefix('-').unwrap_or(raw);
    if digits.is_empty() {
        return false;
    }
    if let Some((int_part, frac_part)) = digits.split_once('.') {
        !int_part.is_empty()
            && !frac_part.is_empty()
            && int_part.bytes().all(|b| b.is_ascii_digit())
            && frac_part.bytes().all(|b| b.is_ascii_digit())
    } else {
        digits.bytes().all(|b| b.is_ascii_digit())
    }
}

pub(crate) fn is_ascii_ident_token(raw: &str) -> bool {
    let mut bytes = raw.bytes();
    let Some(first) = bytes.next() else {
        return false;
    };
    (first.is_ascii_alphabetic() || first == b'_')
        && bytes.all(|b| b.is_ascii_alphanumeric() || b == b'_')
}

/// Validate and format a PostgreSQL index `WITH (k = v)` storage parameter scalar value.
///
/// Accepts booleans (`true`/`false`/`on`/`off`), integers, decimal floats, properly escaped
/// single-quoted SQL string literals (`'...'`), and bare ASCII enum identifiers (emitted single-quoted).
pub fn format_storage_param_value(key: &str, value: &str) -> Result<String, IrError> {
    let err = || IrError::InvalidStorageParam {
        key: key.to_owned(),
        value: value.to_owned(),
    };
    if value.is_empty() || value.contains('\0') {
        return Err(err());
    }
    let lower = value.to_ascii_lowercase();
    if matches!(lower.as_str(), "true" | "false" | "on" | "off") {
        return Ok(lower);
    }
    if is_signed_int_or_float(value) {
        return Ok(value.to_owned());
    }
    if is_valid_single_quoted_literal(value) {
        return Ok(value.to_owned());
    }
    if is_ascii_ident_token(value) {
        return Ok(format!("'{value}'"));
    }
    Err(err())
}

/// Validate a PostgreSQL index storage parameter `(key, value)` pair and return the formatted value.
pub fn validate_storage_param(key: &str, value: &str) -> Result<String, IrError> {
    if !is_valid_plain_pg_ident(key) {
        return Err(IrError::InvalidStorageParam {
            key: key.to_owned(),
            value: value.to_owned(),
        });
    }
    format_storage_param_value(key, value)
}
