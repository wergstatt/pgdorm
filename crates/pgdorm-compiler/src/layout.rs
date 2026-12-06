//! Quote-aware line layout: indent continuation lines without touching literal or identifier bytes.

fn is_ident_continue(ch: char) -> bool {
    ch.is_ascii_alphanumeric() || ch == '_' || ch == '$' || !ch.is_ascii()
}

/// If `rest` begins with a valid PostgreSQL dollar-quote delimiter (`$$` or `$tag$`),
/// return that delimiter slice including both `$` bytes.
fn parse_dollar_tag(rest: &str) -> Option<&str> {
    let after_first = rest.strip_prefix('$')?;
    let close_rel = after_first.find('$')?;
    let tag = &after_first[..close_rel];
    if !tag.is_empty() {
        let mut chars = tag.chars();
        let first = chars.next()?;
        if !(first.is_ascii_alphabetic() || first == '_' || !first.is_ascii()) {
            return None;
        }
        if !chars.all(|c| c.is_ascii_alphanumeric() || c == '_' || !c.is_ascii()) {
            return None;
        }
    }
    Some(&rest[..close_rel + 2])
}

fn scan_quoted(out: &mut String, rest: &str, quote: char) -> usize {
    let mut chars = rest.char_indices().peekable();
    while let Some((idx, ch)) = chars.next() {
        out.push(ch);
        if ch == quote {
            if let Some(&(_, next)) = chars.peek() {
                if next == quote {
                    chars.next();
                    out.push(next);
                    continue;
                }
            }
            return idx + ch.len_utf8();
        }
    }
    rest.len()
}

fn scan_escape_string(out: &mut String, rest: &str) -> usize {
    let mut chars = rest.char_indices().peekable();
    while let Some((idx, ch)) = chars.next() {
        out.push(ch);
        if ch == '\\' {
            if let Some((_, escaped)) = chars.next() {
                out.push(escaped);
            }
        } else if ch == '\'' {
            if let Some(&(_, '\'')) = chars.peek() {
                chars.next();
                out.push('\'');
            } else {
                return idx + ch.len_utf8();
            }
        }
    }
    rest.len()
}

/// Append `s` to `out`, inserting `pad` after every newline that sits outside a `'...'` string
/// literal, `E'...'` escape string literal, `"..."` quoted identifier, or `$tag$...$tag$`
/// dollar-quoted body.
pub(crate) fn push_indented(out: &mut String, s: &str, pad: &str) {
    let mut i = 0;
    let mut prev_ident = false;
    while i < s.len() {
        let rest = &s[i..];
        let Some(ch) = rest.chars().next() else {
            break;
        };
        if !prev_ident && matches!(ch, 'E' | 'e') && rest[1..].starts_with('\'') {
            out.push(ch);
            out.push('\'');
            i += 2;
            i += scan_escape_string(out, &s[i..]);
            prev_ident = false;
            continue;
        }
        if !prev_ident && ch == '$' {
            if let Some(delim) = parse_dollar_tag(rest) {
                let body_start = i + delim.len();
                if let Some(close_rel) = s[body_start..].find(delim) {
                    let end = body_start + close_rel + delim.len();
                    out.push_str(&s[i..end]);
                    i = end;
                    prev_ident = false;
                    continue;
                }
                out.push_str(rest);
                return;
            }
        }
        if matches!(ch, '\'' | '"') {
            out.push(ch);
            i += 1;
            i += scan_quoted(out, &s[i..], ch);
            prev_ident = false;
            continue;
        }
        out.push(ch);
        if ch == '\n' {
            out.push_str(pad);
        }
        prev_ident = is_ident_continue(ch);
        i += ch.len_utf8();
    }
}

/// Return `s` with `pad` inserted after every newline outside quoted literals, dollar-quoted
/// bodies, and quoted identifiers.
pub(crate) fn indent_continuations(s: &str, pad: &str) -> String {
    let mut out = String::with_capacity(s.len() + pad.len() * 4);
    push_indented(&mut out, s, pad);
    out
}

#[cfg(test)]
mod tests {
    use super::indent_continuations;

    #[test]
    fn indents_code_lines_only() {
        assert_eq!(indent_continuations("a\nb", "  "), "a\n  b");
        assert_eq!(indent_continuations("'x\ny'\nz", "  "), "'x\ny'\n  z");
        assert_eq!(indent_continuations("'it''s\n'\nz", "  "), "'it''s\n'\n  z");
        assert_eq!(
            indent_continuations("\"a\"\"\nb\"\nc", "  "),
            "\"a\"\"\nb\"\n  c"
        );
    }

    #[test]
    fn preserves_double_dollar_quoted_bodies() {
        let sql = "AS $$\nBEGIN\n  RETURN NEW;\nEND;\n$$\nLANGUAGE plpgsql";
        assert_eq!(
            indent_continuations(sql, "  "),
            "AS $$\nBEGIN\n  RETURN NEW;\nEND;\n$$\n  LANGUAGE plpgsql"
        );
    }

    #[test]
    fn preserves_tagged_dollar_quoted_bodies_and_nested_delimiters() {
        let sql = "AS $body$\nBEGIN\n  PERFORM $$inner\nline$$;\nEND;\n$body$\nVOLATILE";
        assert_eq!(
            indent_continuations(sql, "  "),
            "AS $body$\nBEGIN\n  PERFORM $$inner\nline$$;\nEND;\n$body$\n  VOLATILE"
        );
    }

    #[test]
    fn handles_unmatched_and_non_delimiter_dollars() {
        // Positional parameters ($1, $2) are not dollar-quote tags.
        assert_eq!(
            indent_continuations("SELECT $1\n+ $2", "  "),
            "SELECT $1\n  + $2"
        );
        // Digit-leading $1$ is not a valid PG dollar-quote tag.
        assert_eq!(
            indent_continuations("a = $1$\nb = $2$", "  "),
            "a = $1$\n  b = $2$"
        );
        // Unclosed single $ followed by newline still indents subsequent code.
        assert_eq!(indent_continuations("x $foo\ny", "  "), "x $foo\n  y");
        // Unterminated dollar-quoted body passes remaining text through verbatim.
        assert_eq!(
            indent_continuations("AS $body$\nline1\nline2", "  "),
            "AS $body$\nline1\nline2"
        );
    }

    #[test]
    fn preserves_escape_string_literals() {
        assert_eq!(
            indent_continuations("E'it\\'s\nstill\\\\'\nnext", "  "),
            "E'it\\'s\nstill\\\\'\n  next"
        );
        assert_eq!(
            indent_continuations("e'a''b\nc\\'d'\nnext", "  "),
            "e'a''b\nc\\'d'\n  next"
        );
        // Trailing backslash before newline does not close or indent.
        assert_eq!(
            indent_continuations("E'line1\\\nline2'\nafter", "  "),
            "E'line1\\\nline2'\n  after"
        );
        // Identifier ending in E followed by '...' is a normal string, not E'...'.
        assert_eq!(
            indent_continuations("CASE'x\ny'\nEND", "  "),
            "CASE'x\ny'\n  END"
        );
    }

    mod prop {
        use proptest::prelude::*;

        use super::indent_continuations;

        proptest! {
            #[test]
            fn dollar_quoted_literal_bytes_are_never_altered(
                tag in "([a-zA-Z_][a-zA-Z0-9_]{0,6})?",
                body in "[^$]{0,80}",
            ) {
                let delim = format!("${tag}$");
                let literal = format!("{delim}{body}{delim}");
                let sql = format!("SELECT {literal}\nFROM t");
                let out = indent_continuations(&sql, "  ");
                let expected = format!("SELECT {literal}\n  FROM t");
                prop_assert_eq!(out, expected);
            }

            #[test]
            fn single_quoted_literal_bytes_are_never_altered(
                parts in prop::collection::vec("[^']{0,25}", 1..5),
            ) {
                let literal = format!("'{}'", parts.join("''"));
                let sql = format!("SELECT {literal}\nWHERE x = 1");
                let out = indent_continuations(&sql, "  ");
                let expected = format!("SELECT {literal}\n  WHERE x = 1");
                prop_assert_eq!(out, expected);
            }

            #[test]
            fn escape_string_literal_bytes_are_never_altered(
                chunks in prop::collection::vec(
                    prop_oneof![
                        Just("\\'".to_string()),
                        Just("''".to_string()),
                        Just("\\\\".to_string()),
                        Just("\\n".to_string()),
                        Just("\n".to_string()),
                        "[^'\\\\]{0,16}",
                    ],
                    0..8,
                ),
                prefix in prop_oneof![Just("E"), Just("e")],
            ) {
                let literal = format!("{prefix}'{}'", chunks.concat());
                let sql = format!("SELECT {literal}\nORDER BY 1");
                let out = indent_continuations(&sql, "  ");
                let expected = format!("SELECT {literal}\n  ORDER BY 1");
                prop_assert_eq!(out, expected);
            }
        }
    }
}
