//! Schema IR: tables, columns, foreign keys, and smart `auto_index_fk` resolution.

use crate::ident::{auto_ix_ident, quote_ident, PG_MAX_IDENT_BYTES};
use crate::keywords::is_ascii_lower_ident;
use crate::types::PgType;
use crate::IrError;

/// PostgreSQL generated column specification (PG 18 defaults to `VIRTUAL`!).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GeneratedCol {
    pub expr_sql: String,
    pub stored: bool,
}

/// PG 18 temporal constraint (`PRIMARY KEY / UNIQUE (..., range_col WITHOUT OVERLAPS)`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TemporalConstraint {
    pub name: Option<String>,
    pub columns: Vec<String>,
    pub range_column: String,
    pub is_primary_key: bool,
}

/// Column definition inside a PostgreSQL table.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ColumnDef {
    pub name: String,
    pub pg_type: PgType,
    pub nullable: bool,
    pub primary_key: bool,
    pub unique: bool,
    pub nulls_not_distinct: bool,
    pub identity: bool,
    pub is_discriminator: bool,
    pub default_sql: Option<String>,
    pub generated: Option<GeneratedCol>,
    pub collation: Option<String>,
    pub comment: Option<String>,
}

/// Foreign key constraint definition (single or composite).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ForeignKeyDef {
    pub name: Option<String>,
    pub columns: Vec<String>,
    pub ref_schema: Option<String>,
    pub ref_table: String,
    pub ref_columns: Vec<String>,
    pub on_delete: Option<ReferentialAction>,
    /// Defaults to `true`: automatically creates a B-tree index unless already covered
    /// by a leftmost prefix of the table's PK, UNIQUE constraint, or an explicit index.
    pub auto_index: bool,
    pub deferrable: bool,
    pub initially_deferred: bool,
    pub enforced: bool,
    /// PostgreSQL 18 temporal `PERIOD` foreign key (`FOREIGN KEY (..., PERIOD range_col)`).
    pub period: bool,
}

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

/// Index definition (explicit or auto-generated for an FK).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct IndexDef {
    pub name: String,
    pub columns: Vec<String>,
    pub column_orders: Vec<IndexColumnOrder>,
    pub unique: bool,
    pub nulls_not_distinct: bool,
    pub where_sql: Option<String>,
    pub method: IndexMethod,
    pub opclasses: Vec<Option<String>>,
    pub include: Vec<String>,
    pub exprs: Vec<Option<String>>,
    pub storage_params: Vec<StorageParam>,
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

/// Table-level `EXCLUDE USING <method> (col WITH op, ...) [WHERE (...)]` constraint.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExcludeConstraintDef {
    pub name: String,
    pub using: IndexMethod,
    pub elements: Vec<(String, String)>,
    pub where_sql: Option<String>,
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

/// Table-level `CHECK (...)` constraint (explicit or auto-generated for STI variants).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CheckConstraint {
    pub name: Option<String>,
    pub expr_sql: String,
    pub enforced: bool,
}

/// Table-level `UNIQUE (col1, col2, ...)` constraint.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UniqueConstraint {
    pub name: Option<String>,
    pub columns: Vec<String>,
    pub nulls_not_distinct: bool,
}

/// Complete PostgreSQL table definition in `pgdorm-ir`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TableDef {
    pub schema: Option<String>,
    pub name: String,
    pub columns: Vec<ColumnDef>,
    pub pk_order: Vec<String>,
    pub foreign_keys: Vec<ForeignKeyDef>,
    pub unique_constraints: Vec<UniqueConstraint>,
    pub indexes: Vec<IndexDef>,
    pub temporal_constraints: Vec<TemporalConstraint>,
    pub excludes: Vec<ExcludeConstraintDef>,
    pub checks: Vec<CheckConstraint>,
    pub partition_by: Option<PartitionSpec>,
    pub external_partition: bool,
    pub temp_mode: Option<TempMode>,
    pub unlogged: bool,
    pub comment: Option<String>,
}

impl TableDef {
    /// Ordered list of primary key column names (preserving explicit composite PK key order).
    pub fn primary_key_columns(&self) -> Vec<&str> {
        if !self.pk_order.is_empty() {
            return self.pk_order.iter().map(String::as_str).collect();
        }
        self.columns
            .iter()
            .filter(|c| c.primary_key)
            .map(|c| c.name.as_str())
            .collect()
    }

    /// Returns explicit indexes PLUS auto-generated FK indexes, eliminating any
    /// redundant index already covered by a leftmost prefix of a PK, UNIQUE, or explicit index.
    pub fn resolved_indexes(&self) -> Vec<IndexDef> {
        let mut out = self.indexes.clone();
        let btree_covered = self.collect_btree_covered_prefixes();
        let gist_covered = self.collect_gist_covered_prefixes();
        let mut added_btree: Vec<Vec<String>> = Vec::new();
        let mut added_gist: Vec<Vec<String>> = Vec::new();

        for fk in &self.foreign_keys {
            if !fk.auto_index || fk.columns.is_empty() {
                continue;
            }
            let fk_slice: Vec<&str> = fk.columns.iter().map(String::as_str).collect();
            let (covered, added, method, using_tag) = if fk.period {
                (
                    &gist_covered,
                    &mut added_gist,
                    IndexMethod::Gist,
                    Some("gist"),
                )
            } else {
                (&btree_covered, &mut added_btree, IndexMethod::Btree, None)
            };
            if is_covered_by(&fk_slice, covered, added) {
                continue;
            }
            let where_sql = self.nullable_single_col_where(&fk.columns);
            let idx_name = auto_ix_ident(
                &self.name,
                &fk_slice,
                &[],
                false,
                where_sql.as_deref(),
                using_tag,
                None,
            );
            out.push(IndexDef {
                name: idx_name,
                columns: fk.columns.clone(),
                column_orders: Vec::new(),
                unique: false,
                nulls_not_distinct: false,
                where_sql,
                method,
                opclasses: Vec::new(),
                include: Vec::new(),
                exprs: Vec::new(),
                storage_params: Vec::new(),
            });
            added.push(fk.columns.clone());
        }

        out
    }

    fn collect_btree_covered_prefixes(&self) -> Vec<Vec<&str>> {
        let mut prefixes = Vec::new();
        let pk_cols = self.primary_key_columns();
        if !pk_cols.is_empty() {
            prefixes.push(pk_cols);
        }
        for col in &self.columns {
            if col.unique {
                prefixes.push(vec![col.name.as_str()]);
            }
        }
        for uq in &self.unique_constraints {
            if !uq.columns.is_empty() {
                prefixes.push(uq.columns.iter().map(String::as_str).collect());
            }
        }
        for idx in &self.indexes {
            if idx.where_sql.is_none() && idx.method == IndexMethod::Btree {
                let prefix = plain_leading_columns(idx);
                if !prefix.is_empty() {
                    prefixes.push(prefix);
                }
            }
        }
        prefixes
    }

    fn collect_gist_covered_prefixes(&self) -> Vec<Vec<&str>> {
        let mut prefixes = Vec::new();
        for tc in &self.temporal_constraints {
            let mut cols: Vec<&str> = tc.columns.iter().map(String::as_str).collect();
            cols.push(tc.range_column.as_str());
            prefixes.push(cols);
        }
        for idx in &self.indexes {
            if idx.where_sql.is_none() && idx.method == IndexMethod::Gist {
                let prefix = plain_leading_columns(idx);
                if !prefix.is_empty() {
                    prefixes.push(prefix);
                }
            }
        }
        prefixes
    }

    fn nullable_single_col_where(&self, cols: &[String]) -> Option<String> {
        if cols.len() != 1 {
            return None;
        }
        self.columns
            .iter()
            .find(|c| c.name == cols[0] && c.nullable)
            .map(|c| format!("{} IS NOT NULL", quote_ident(&c.name)))
    }
}

fn plain_leading_columns(idx: &IndexDef) -> Vec<&str> {
    idx.columns
        .iter()
        .enumerate()
        .take_while(|(i, _)| idx.exprs.get(*i).is_none_or(Option::is_none))
        .map(|(_, c)| c.as_str())
        .collect()
}

fn is_covered_by(needle: &[&str], existing: &[Vec<&str>], added: &[Vec<String>]) -> bool {
    existing.iter().any(|e| is_leftmost_prefix(needle, e))
        || added.iter().any(|a| {
            let refs: Vec<&str> = a.iter().map(String::as_str).collect();
            is_leftmost_prefix(needle, &refs)
        })
}

fn is_leftmost_prefix(needle: &[&str], haystack: &[&str]) -> bool {
    needle.len() <= haystack.len() && haystack[..needle.len()] == *needle
}

/// Referential action for `ON DELETE` / `ON UPDATE` (including PG 15 `SET NULL (col, ...)`).
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum ReferentialAction {
    NoAction,
    Restrict,
    Cascade,
    SetDefault,
    /// Empty `Vec` => `SET NULL`; non-empty => PostgreSQL 15+ `SET NULL ("col1", ...)`.
    SetNull(Vec<String>),
}

impl ReferentialAction {
    /// Parse an `ON DELETE` / `ON UPDATE` action from either snake_case (`"set_null"`, `"no_action"`)
    /// or canonical SQL (`"SET NULL"`, `"NO ACTION"`, `"SET NULL (col1, col2)"`).
    pub fn parse(raw: &str, columns: Vec<String>) -> Result<Self, IrError> {
        let trimmed = raw.trim();
        let upper = trimmed.to_ascii_uppercase();
        if let Some(rest) = upper
            .strip_prefix("SET NULL")
            .or_else(|| upper.strip_prefix("SET_NULL"))
        {
            if rest.trim().is_empty() {
                return Ok(Self::SetNull(columns));
            }
            let orig_rest = trimmed[8..].trim();
            if let Some(inner) = orig_rest
                .strip_prefix('(')
                .and_then(|s| s.strip_suffix(')'))
            {
                let (parts, _) = split_outside_double_quotes(inner, ',');
                let parsed: Vec<String> = parts
                    .into_iter()
                    .map(|c| {
                        let c = c.trim();
                        if c.starts_with('"') && c.ends_with('"') && c.len() >= 2 {
                            c[1..c.len() - 1].replace("\"\"", "\"")
                        } else {
                            c.to_owned()
                        }
                    })
                    .filter(|c| !c.is_empty())
                    .collect();
                if !parsed.is_empty() {
                    return Ok(Self::SetNull(parsed));
                }
            }
        }
        match upper.as_str() {
            "NO ACTION" | "NO_ACTION" => Ok(Self::NoAction),
            "RESTRICT" => Ok(Self::Restrict),
            "CASCADE" => Ok(Self::Cascade),
            "SET DEFAULT" | "SET_DEFAULT" => Ok(Self::SetDefault),
            _ => Err(IrError::InvalidReferentialAction {
                raw: raw.to_owned(),
            }),
        }
    }

    pub fn to_sql(&self) -> String {
        match self {
            ReferentialAction::NoAction => "NO ACTION".to_string(),
            ReferentialAction::Restrict => "RESTRICT".to_string(),
            ReferentialAction::Cascade => "CASCADE".to_string(),
            ReferentialAction::SetDefault => "SET DEFAULT".to_string(),
            ReferentialAction::SetNull(cols) if cols.is_empty() => "SET NULL".to_string(),
            ReferentialAction::SetNull(cols) => {
                let quoted: Vec<String> = cols.iter().map(|c| quote_ident(c)).collect();
                format!("SET NULL ({})", quoted.join(", "))
            }
        }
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

/// PostgreSQL index access method (`USING <method>`).
#[derive(Debug, Clone, PartialEq, Eq, Hash, Default)]
pub enum IndexMethod {
    #[default]
    Btree,
    Gin,
    Gist,
    Brin,
    Hash,
    Custom(String),
}

impl IndexMethod {
    pub fn as_sql(&self) -> &str {
        match self {
            IndexMethod::Btree => "btree",
            IndexMethod::Gin => "gin",
            IndexMethod::Gist => "gist",
            IndexMethod::Brin => "brin",
            IndexMethod::Hash => "hash",
            IndexMethod::Custom(name) => name.as_str(),
        }
    }

    pub fn parse(raw: &str) -> Result<Self, IrError> {
        if raw.eq_ignore_ascii_case("btree") {
            return Ok(IndexMethod::Btree);
        }
        if raw.eq_ignore_ascii_case("gin") {
            return Ok(IndexMethod::Gin);
        }
        if raw.eq_ignore_ascii_case("gist") {
            return Ok(IndexMethod::Gist);
        }
        if raw.eq_ignore_ascii_case("brin") {
            return Ok(IndexMethod::Brin);
        }
        if raw.eq_ignore_ascii_case("hash") {
            return Ok(IndexMethod::Hash);
        }
        if is_valid_plain_pg_ident(raw) {
            return Ok(IndexMethod::Custom(raw.to_owned()));
        }
        Err(IrError::InvalidIndexMethod {
            raw: raw.to_owned(),
        })
    }
}

impl std::str::FromStr for IndexMethod {
    type Err = IrError;

    fn from_str(raw: &str) -> Result<Self, Self::Err> {
        Self::parse(raw)
    }
}

/// Column sort order for a PostgreSQL B-tree index key.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
pub enum IndexColumnOrder {
    #[default]
    Asc,
    Desc,
    AscNullsFirst,
    AscNullsLast,
    DescNullsFirst,
    DescNullsLast,
}

impl IndexColumnOrder {
    pub const fn as_sql(self) -> &'static str {
        match self {
            Self::Asc => "",
            Self::Desc => "DESC",
            Self::AscNullsFirst => "ASC NULLS FIRST",
            Self::AscNullsLast => "ASC NULLS LAST",
            Self::DescNullsFirst => "DESC NULLS FIRST",
            Self::DescNullsLast => "DESC NULLS LAST",
        }
    }
}

impl std::str::FromStr for IndexColumnOrder {
    type Err = IrError;

    fn from_str(raw: &str) -> Result<Self, Self::Err> {
        let norm = raw.trim().to_ascii_uppercase().replace('_', " ");
        match norm.as_str() {
            "" | "ASC" => Ok(Self::Asc),
            "DESC" => Ok(Self::Desc),
            "ASC NULLS FIRST" => Ok(Self::AscNullsFirst),
            "ASC NULLS LAST" => Ok(Self::AscNullsLast),
            "DESC NULLS FIRST" => Ok(Self::DescNullsFirst),
            "DESC NULLS LAST" => Ok(Self::DescNullsLast),
            _ => Err(IrError::InvalidIndexColumnOrder {
                raw: raw.to_owned(),
            }),
        }
    }
}

/// PostgreSQL `pg_temp` table lifecycle (`ON COMMIT DELETE ROWS` vs `ON COMMIT DROP`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum TempMode {
    DeleteRows,
    Drop,
}

/// PostgreSQL declarative partitioning strategy (`PARTITION BY RANGE | LIST | HASH`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum PartitionStrategy {
    Range,
    List,
    Hash,
}

impl PartitionStrategy {
    pub const fn as_sql(self) -> &'static str {
        match self {
            PartitionStrategy::Range => "RANGE",
            PartitionStrategy::List => "LIST",
            PartitionStrategy::Hash => "HASH",
        }
    }
}

impl std::str::FromStr for PartitionStrategy {
    type Err = IrError;

    fn from_str(raw: &str) -> Result<Self, Self::Err> {
        match raw.trim().to_ascii_uppercase().as_str() {
            "RANGE" => Ok(Self::Range),
            "LIST" => Ok(Self::List),
            "HASH" => Ok(Self::Hash),
            _ => Err(IrError::InvalidPartitionStrategy {
                raw: raw.to_owned(),
            }),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PartitionSpec {
    pub strategy: PartitionStrategy,
    pub columns: Vec<String>,
}
