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

const READ_ONLY_LEADING_KEYWORDS: &[&str] = &["SELECT", "WITH", "VALUES", "TABLE"];
const WRITE_OR_DDL_KEYWORDS: &[&str] = &[
    "INSERT", "UPDATE", "DELETE", "MERGE", "COPY", "CREATE", "ALTER", "DROP", "TRUNCATE", "GRANT",
    "REVOKE", "REPACK", "VACUUM", "CALL", "DO",
];

/// Return `true` when `sql` starts with a read-only query keyword (`SELECT`, `WITH`, `VALUES`,
/// or `TABLE`) after skipping leading trivia/comments, contains no unquoted data-modifying or DDL
/// keyword (including writable CTEs and `FOR UPDATE`), and has no top-level `SELECT ... INTO`.
pub(crate) fn is_read_only_query_sql(sql: &str) -> bool {
    let mut scanner = SqlScanner::new(sql);
    let Some(SqlToken::Word(first)) = scanner.next_token() else {
        return false;
    };
    if !READ_ONLY_LEADING_KEYWORDS
        .iter()
        .any(|kw| first.eq_ignore_ascii_case(kw))
    {
        return false;
    }

    let mut paren_depth = 0usize;
    let mut in_top_level_select = first.eq_ignore_ascii_case("SELECT");
    while let Some(tok) = scanner.next_token() {
        match tok {
            SqlToken::Punct(b'(') => paren_depth += 1,
            SqlToken::Punct(b')') => paren_depth = paren_depth.saturating_sub(1),
            SqlToken::Word(w) => {
                if WRITE_OR_DDL_KEYWORDS
                    .iter()
                    .any(|kw| w.eq_ignore_ascii_case(kw))
                {
                    return false;
                }
                if paren_depth == 0 {
                    if w.eq_ignore_ascii_case("SELECT") {
                        in_top_level_select = true;
                    } else if in_top_level_select && w.eq_ignore_ascii_case("INTO") {
                        return false;
                    }
                }
            }
            SqlToken::QuotedIdent | SqlToken::StringLit | SqlToken::Punct(_) => {}
        }
    }
    true
}

#[cfg(test)]
mod tests {
    use super::{
        contains_any_keyword, is_read_only_query_sql, matches_leading_keywords, SqlScanner,
        SqlToken,
    };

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

    #[test]
    fn classifies_read_only_queries_with_comments_literals_and_quoted_idents() {
        for sql in [
            "SELECT 1",
            "select\t1\nfrom\tdorm.room",
            "-- leading line comment\nSELECT id FROM dorm.room",
            "/* op:room.list */ SELECT id FROM dorm.room",
            "/* outer /* inner */ */ select id from dorm.room",
            "WITH cte AS (SELECT id FROM dorm.room) SELECT * FROM cte",
            "/* lead */ with recursive r as (select 1 union all select n + 1 from r where n < 5) select * from r",
            "VALUES (1, 'a'), (2, 'b')",
            "/* op:room.values */ values (1, 'INSERT INTO t')",
            "TABLE dorm.room",
            "/* note */ table dorm.room",
            "SELECT 'UPDATE ', 'DELETE FROM t', 'INSERT INTO t', 'INTO new_tbl'",
            "SELECT E'escaped\\' UPDATE DELETE'",
            "SELECT $$DROP TABLE t$$, $body$MERGE INTO t$body$",
            r#"SELECT "INSERT", "UPDATE", "DELETE", "INTO" FROM "CREATE""#,
            "SELECT updated_at, insert_id, drop_reason, create_time, do_work FROM audit_log",
            "SELECT (SELECT 1) AS x, json_build_object('drop', 1)",
            "SELECT 1 FROM dorm.room WHERE note = 'ALTER TABLE x'",
            "SELECT (SELECT a FROM sub) FROM t",
        ] {
            assert!(is_read_only_query_sql(sql), "expected read-only: {sql:?}");
        }
    }

    #[test]
    fn rejects_mutations_ddl_select_into_and_non_query_statements() {
        for sql in [
            "",
            "   \t\n",
            "-- comment only",
            "/* op:noop */",
            r#""SELECT" 1"#,
            "'SELECT 1'",
            "(SELECT 1)",
            "EXPLAIN SELECT 1",
            "INSERT INTO t VALUES (1)",
            "UPDATE t SET a = 1",
            "DELETE FROM t",
            "MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN DELETE",
            "COPY (SELECT 1) TO STDOUT",
            "CREATE TABLE t AS SELECT 1",
            "ALTER TABLE t ADD COLUMN x int",
            "DROP TABLE t",
            "TRUNCATE t",
            "GRANT SELECT ON t TO r",
            "REVOKE SELECT ON t FROM r",
            "REPACK (CONCURRENTLY) dorm.room",
            "VACUUM dorm.room",
            "CALL my_proc()",
            "DO $$ BEGIN PERFORM 1; END $$",
            "WITH w AS (UPDATE t SET a = 1 RETURNING *) SELECT * FROM w",
            "WITH w AS (INSERT INTO t VALUES (1) RETURNING *) SELECT * FROM w",
            "WITH w AS (DELETE FROM t RETURNING *) SELECT * FROM w",
            "WITH w AS (MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN DELETE RETURNING *) SELECT * FROM w",
            "WITH c AS (SELECT 1) INSERT INTO t SELECT * FROM c",
            "SELECT * INTO new_tbl FROM dorm.room",
            "SELECT /* c */ 'ok' /* c */ into temp_tbl FROM dorm.room",
            "SELECT (SELECT 1) INTO target FROM t",
            "WITH c AS (SELECT 1) SELECT * INTO new_tbl FROM c",
            "SELECT * FROM dorm.room FOR UPDATE",
            "SELECT 1; DELETE FROM dorm.room",
            "SELECT 1; /* c */ DROP TABLE dorm.room",
            "SELECT 1; CALL my_proc()",
            "SELECT 1; DO $$ BEGIN END $$",
            "SELECT 1; CREATE TABLE x (id int)",
            "SELECT 1; ALTER TABLE x ADD COLUMN y int",
            "SELECT 1; TRUNCATE x",
            "SELECT 1; GRANT ALL ON x TO u",
            "SELECT 1; REVOKE ALL ON x FROM u",
            "SELECT 1; REPACK x",
            "SELECT 1; VACUUM x",
            "SELECT 1; COPY x FROM STDIN",
        ] {
            assert!(
                !is_read_only_query_sql(sql),
                "expected non-read-only: {sql:?}"
            );
        }
    }
}
