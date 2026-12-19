//! Allocation-free PostgreSQL lexical scanner for SQL command classification guards.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum SqlToken<'a> {
    Word(&'a str),
    QuotedIdent,
    StringLit,
    Punct(u8),
}

pub(crate) struct SqlScanner<'a> {
    src: &'a str,
    bytes: &'a [u8],
    pos: usize,
}

impl<'a> SqlScanner<'a> {
    pub(crate) fn new(src: &'a str) -> Self {
        Self {
            src,
            bytes: src.as_bytes(),
            pos: 0,
        }
    }

    pub(crate) fn next_token(&mut self) -> Option<SqlToken<'a>> {
        self.skip_trivia();
        let &b = self.bytes.get(self.pos)?;
        match b {
            b'"' => {
                self.skip_quoted(b'"', false);
                Some(SqlToken::QuotedIdent)
            }
            b'\'' => {
                self.skip_quoted(b'\'', false);
                Some(SqlToken::StringLit)
            }
            b'$' if self.try_skip_dollar_quote() => Some(SqlToken::StringLit),
            _ if b != b'$' && is_word_byte(b) => Some(self.scan_word()),
            _ => {
                self.pos += 1;
                Some(SqlToken::Punct(b))
            }
        }
    }

    fn scan_word(&mut self) -> SqlToken<'a> {
        let start = self.pos;
        while self.bytes.get(self.pos).is_some_and(|&b| is_word_byte(b)) {
            self.pos += 1;
        }
        let slice = self.bytes.get(start..self.pos);
        if matches!(slice, Some(b"E" | b"e")) && self.bytes.get(self.pos) == Some(&b'\'') {
            self.skip_quoted(b'\'', true);
            return SqlToken::StringLit;
        }
        SqlToken::Word(self.src.get(start..self.pos).unwrap_or_default())
    }

    fn skip_trivia(&mut self) {
        while let Some(&b) = self.bytes.get(self.pos) {
            if b.is_ascii_whitespace() || b == 0x0b {
                self.pos += 1;
            } else if b == b'-' && self.bytes.get(self.pos + 1) == Some(&b'-') {
                self.skip_line_comment();
            } else if b == b'/' && self.bytes.get(self.pos + 1) == Some(&b'*') {
                self.skip_block_comment();
            } else {
                break;
            }
        }
    }

    fn skip_line_comment(&mut self) {
        self.pos += 2;
        while let Some(&b) = self.bytes.get(self.pos) {
            self.pos += 1;
            if b == b'\n' {
                break;
            }
        }
    }

    fn skip_block_comment(&mut self) {
        self.pos += 2;
        let mut depth = 1usize;
        while depth > 0 && self.pos < self.bytes.len() {
            let cur = self.bytes.get(self.pos);
            let next = self.bytes.get(self.pos + 1);
            if cur == Some(&b'/') && next == Some(&b'*') {
                depth += 1;
                self.pos += 2;
            } else if cur == Some(&b'*') && next == Some(&b'/') {
                depth -= 1;
                self.pos += 2;
            } else {
                self.pos += 1;
            }
        }
    }

    fn skip_quoted(&mut self, quote: u8, allow_backslash_escape: bool) {
        self.pos += 1;
        while let Some(&b) = self.bytes.get(self.pos) {
            if allow_backslash_escape && b == b'\\' {
                self.pos = (self.pos + 2).min(self.bytes.len());
            } else if b == quote {
                if self.bytes.get(self.pos + 1) == Some(&quote) {
                    self.pos += 2;
                } else {
                    self.pos += 1;
                    break;
                }
            } else {
                self.pos += 1;
            }
        }
    }

    fn try_skip_dollar_quote(&mut self) -> bool {
        let Some(rest) = self.bytes.get(self.pos..) else {
            return false;
        };
        let Some(tag_len) = dollar_tag_len(rest) else {
            return false;
        };
        let tag = &rest[..tag_len];
        let body_start = self.pos + tag_len;
        let Some(body) = self.bytes.get(body_start..) else {
            self.pos = self.bytes.len();
            return true;
        };
        if let Some(rel) = body.windows(tag_len).position(|w| w == tag) {
            self.pos = body_start + rel + tag_len;
        } else {
            self.pos = self.bytes.len();
        }
        true
    }
}

fn is_word_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_' || b == b'$' || b >= 0x80
}

fn is_dollar_tag_start(b: u8) -> bool {
    b.is_ascii_alphabetic() || b == b'_' || b >= 0x80
}

fn dollar_tag_len(bytes: &[u8]) -> Option<usize> {
    if bytes.first() != Some(&b'$') {
        return None;
    }
    let &second = bytes.get(1)?;
    if second == b'$' {
        return Some(2);
    }
    if !is_dollar_tag_start(second) {
        return None;
    }
    let mut i = 2;
    while let Some(&b) = bytes.get(i) {
        if b == b'$' {
            return Some(i + 1);
        }
        if !is_word_byte(b) {
            return None;
        }
        i += 1;
    }
    None
}

/// Return `true` when the leading SQL tokens match `keywords` case-insensitively as whole words.
pub(crate) fn matches_leading_keywords(sql: &str, keywords: &[&str]) -> bool {
    let mut scanner = SqlScanner::new(sql);
    keywords.iter().all(
        |kw| matches!(scanner.next_token(), Some(SqlToken::Word(w)) if w.eq_ignore_ascii_case(kw)),
    )
}

/// Return `true` when any unquoted SQL word token matches one of `keywords` case-insensitively.
pub(crate) fn contains_any_keyword(sql: &str, keywords: &[&str]) -> bool {
    let mut scanner = SqlScanner::new(sql);
    while let Some(tok) = scanner.next_token() {
        if let SqlToken::Word(w) = tok {
            if keywords.iter().any(|kw| w.eq_ignore_ascii_case(kw)) {
                return true;
            }
        }
    }
    false
}

#[cfg(test)]
mod tests {
    use super::{contains_any_keyword, matches_leading_keywords, SqlScanner, SqlToken};

    fn collect_tokens(sql: &str) -> Vec<SqlToken<'_>> {
        let mut scanner = SqlScanner::new(sql);
        let mut out = Vec::new();
        while let Some(tok) = scanner.next_token() {
            out.push(tok);
        }
        out
    }

    #[test]
    fn skips_whitespace_and_nested_comments() {
        let sql = " \t\n\r\x0b\x0c-- line comment\n/* outer /* inner */ still comment */SELECT\t1";
        assert_eq!(
            collect_tokens(sql),
            vec![SqlToken::Word("SELECT"), SqlToken::Word("1")]
        );
        assert_eq!(
            collect_tokens("-- trailing comment without newline"),
            vec![]
        );
        assert_eq!(collect_tokens("/* unterminated /* comment */"), vec![]);
    }

    #[test]
    fn skips_quoted_identifiers_and_literals() {
        let sql = r#""VACUUM" "a""b" 'DROP TABLE' 'it''s REPACK' E'esc\'d \\ VACUUM' $$VACUUM$$ $body$DROP TABLE t$body$ $1"#;
        assert_eq!(
            collect_tokens(sql),
            vec![
                SqlToken::QuotedIdent,
                SqlToken::QuotedIdent,
                SqlToken::StringLit,
                SqlToken::StringLit,
                SqlToken::StringLit,
                SqlToken::StringLit,
                SqlToken::StringLit,
                SqlToken::Punct(b'$'),
                SqlToken::Word("1"),
            ]
        );
        assert_eq!(collect_tokens("'unterminated"), vec![SqlToken::StringLit]);
        assert_eq!(
            collect_tokens(r#""unterminated"#),
            vec![SqlToken::QuotedIdent]
        );
        assert_eq!(
            collect_tokens("$tag$unterminated"),
            vec![SqlToken::StringLit]
        );
        assert_eq!(
            collect_tokens("$bad-tag$"),
            vec![
                SqlToken::Punct(b'$'),
                SqlToken::Word("bad"),
                SqlToken::Punct(b'-'),
                SqlToken::Word("tag$"),
            ]
        );
        assert_eq!(
            collect_tokens("e'escaped\\' end' ok"),
            vec![SqlToken::StringLit, SqlToken::Word("ok")]
        );
    }

    #[test]
    fn respects_word_boundaries_for_identifiers_and_unicode() {
        assert!(!contains_any_keyword(
            "CREATE TABLE vacuum_log (repack_jobs int, drop_table_audit text, caféVACUUM int, 123vacuum int)",
            &["VACUUM", "REPACK", "CONCURRENTLY"]
        ));
        assert!(contains_any_keyword(
            "CREATE TABLE t (id int); /* c */ VACUUM(FULL) t",
            &["VACUUM"]
        ));
        assert!(matches_leading_keywords(
            "/* lead */ DROP /* mid */ TABLE\tfoo",
            &["DROP", "TABLE"]
        ));
        assert!(!matches_leading_keywords(
            "DROP TABLESPACE ts",
            &["DROP", "TABLE"]
        ));
        assert!(!matches_leading_keywords("DROP", &["DROP", "TABLE"]));
    }
}
