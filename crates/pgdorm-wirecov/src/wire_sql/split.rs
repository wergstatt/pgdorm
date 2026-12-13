//! PG-lexical multi-statement splitter and `/* op:... */` tag extractor.

/// One trimmed SQL statement slice extracted from a PostgreSQL wire frame.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SqlSlice<'a> {
    pub sql: &'a str,
    pub op_tag: Option<String>,
}

const fn is_ident_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_' || b == b'$' || b >= 0x80
}

const fn is_tag_start(b: u8) -> bool {
    b.is_ascii_alphabetic() || b == b'_' || b >= 0x80
}

const fn is_tag_cont(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_' || b >= 0x80
}

fn match_dollar_tag(bytes: &[u8], start: usize) -> Option<&[u8]> {
    let mut i = start + 1;
    if i < bytes.len() && bytes[i] == b'$' {
        return Some(&bytes[start..=i]);
    }
    if i >= bytes.len() || !is_tag_start(bytes[i]) {
        return None;
    }
    i += 1;
    while i < bytes.len() && is_tag_cont(bytes[i]) {
        i += 1;
    }
    if i < bytes.len() && bytes[i] == b'$' {
        Some(&bytes[start..=i])
    } else {
        None
    }
}

fn scan_single_quoted(bytes: &[u8], mut i: usize, backslash_escapes: bool) -> usize {
    i += 1;
    while i < bytes.len() {
        match bytes[i] {
            b'\\' if backslash_escapes => {
                i = (i + 2).min(bytes.len());
            }
            b'\'' => {
                if bytes.get(i + 1) == Some(&b'\'') {
                    i += 2;
                } else {
                    return i + 1;
                }
            }
            _ => i += 1,
        }
    }
    bytes.len()
}

fn scan_double_quoted(bytes: &[u8], mut i: usize) -> usize {
    i += 1;
    while i < bytes.len() {
        if bytes[i] == b'"' {
            if bytes.get(i + 1) == Some(&b'"') {
                i += 2;
            } else {
                return i + 1;
            }
        } else {
            i += 1;
        }
    }
    bytes.len()
}

fn scan_dollar_quoted(bytes: &[u8], start: usize, tag: &[u8]) -> usize {
    let mut i = start + tag.len();
    while i + tag.len() <= bytes.len() {
        if &bytes[i..i + tag.len()] == tag {
            return i + tag.len();
        }
        i += 1;
    }
    bytes.len()
}

fn scan_line_comment(bytes: &[u8], mut i: usize) -> usize {
    i += 2;
    while i < bytes.len() && bytes[i] != b'\n' {
        i += 1;
    }
    if i < bytes.len() {
        i + 1
    } else {
        bytes.len()
    }
}

fn scan_block_comment(raw: &str, bytes: &[u8], start: usize) -> (usize, Option<String>) {
    let mut i = start + 2;
    let mut depth = 1usize;
    while i < bytes.len() && depth > 0 {
        if bytes[i] == b'/' && bytes.get(i + 1) == Some(&b'*') {
            depth += 1;
            i += 2;
        } else if bytes[i] == b'*' && bytes.get(i + 1) == Some(&b'/') {
            depth -= 1;
            i += 2;
        } else {
            i += 1;
        }
    }
    let tag = if depth == 0 && i >= start + 4 {
        let body = raw[start + 2..i - 2].trim();
        body.strip_prefix("op:")
            .map(str::trim)
            .filter(|t| !t.is_empty())
            .map(str::to_owned)
    } else {
        None
    };
    (i, tag)
}

fn has_sql_tokens(slice: &str) -> bool {
    let bytes = slice.as_bytes();
    let mut i = 0usize;
    while i < bytes.len() {
        if bytes[i].is_ascii_whitespace() {
            i += 1;
        } else if bytes[i] == b'-' && bytes.get(i + 1) == Some(&b'-') {
            i = scan_line_comment(bytes, i);
        } else if bytes[i] == b'/' && bytes.get(i + 1) == Some(&b'*') {
            let (next, _) = scan_block_comment(slice, bytes, i);
            i = next;
        } else {
            return true;
        }
    }
    false
}

fn push_slice<'a>(
    raw: &'a str,
    start: usize,
    end: usize,
    op_tag: &mut Option<String>,
    out: &mut Vec<SqlSlice<'a>>,
) {
    let trimmed = raw[start..end].trim();
    let tag = op_tag.take();
    if !trimmed.is_empty() && has_sql_tokens(trimmed) {
        out.push(SqlSlice {
            sql: trimmed,
            op_tag: tag,
        });
    }
}

/// Split a raw PostgreSQL wire SQL string into top-level statement slices using PG lexical rules.
///
/// Respects single-quoted strings (`'...'`, `E'...'`), double-quoted identifiers (`"..."`),
/// dollar-quoted strings (`$tag$...$tag$`), `--` line comments, nested `/* ... */` comments,
/// and parenthesis nesting. Never panics on arbitrary UTF-8 input.
pub fn split_sql_statements(raw_sql: &str) -> Vec<SqlSlice<'_>> {
    let bytes = raw_sql.as_bytes();
    let mut out = Vec::new();
    let mut start = 0usize;
    let mut i = 0usize;
    let mut paren_depth = 0usize;
    let mut current_tag: Option<String> = None;

    while i < bytes.len() {
        match bytes[i] {
            b'\'' => {
                let prev_is_e = i > 0
                    && matches!(bytes[i - 1], b'e' | b'E')
                    && (i < 2 || !is_ident_byte(bytes[i - 2]));
                i = scan_single_quoted(bytes, i, prev_is_e);
            }
            b'"' => {
                i = scan_double_quoted(bytes, i);
            }
            b'$' if i == 0 || !is_ident_byte(bytes[i - 1]) => {
                if let Some(tag) = match_dollar_tag(bytes, i) {
                    i = scan_dollar_quoted(bytes, i, tag);
                } else {
                    i += 1;
                }
            }
            b'-' if bytes.get(i + 1) == Some(&b'-') => {
                i = scan_line_comment(bytes, i);
            }
            b'/' if bytes.get(i + 1) == Some(&b'*') => {
                let (next, tag) = scan_block_comment(raw_sql, bytes, i);
                if tag.is_some() {
                    current_tag = tag;
                }
                i = next;
            }
            b'(' => {
                paren_depth += 1;
                i += 1;
            }
            b')' => {
                paren_depth = paren_depth.saturating_sub(1);
                i += 1;
            }
            b';' if paren_depth == 0 => {
                push_slice(raw_sql, start, i, &mut current_tag, &mut out);
                i += 1;
                start = i;
            }
            _ => {
                i += 1;
            }
        }
    }
    push_slice(raw_sql, start, bytes.len(), &mut current_tag, &mut out);
    out
}
