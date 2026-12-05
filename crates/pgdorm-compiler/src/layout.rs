//! Quote-aware line layout: indent continuation lines without touching literal or identifier bytes.

/// Append `s` to `out`, inserting `pad` after every newline that sits outside a `'...'` string
/// literal or `"..."` quoted identifier (both escape their quote by doubling it).
pub(crate) fn push_indented(out: &mut String, s: &str, pad: &str) {
    let mut quote: Option<char> = None;
    for ch in s.chars() {
        out.push(ch);
        match (quote, ch) {
            (None, '\'' | '"') => quote = Some(ch),
            // A doubled quote closes and immediately reopens, so toggling handles escapes.
            (Some(q), c) if c == q => quote = None,
            (None, '\n') => out.push_str(pad),
            _ => {}
        }
    }
}

/// Return `s` with `pad` inserted after every newline outside quoted literals and identifiers.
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
}
