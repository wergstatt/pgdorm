//! Zero-dependency byte-slice JSON array splitter for positional JSONB nested collections.

use crate::error::WireError;

#[inline]
fn skip_ws(bytes: &[u8], mut pos: usize) -> usize {
    while pos < bytes.len() && matches!(bytes[pos], b' ' | b'\t' | b'\n' | b'\r') {
        pos += 1;
    }
    pos
}

fn scan_json_string(bytes: &[u8], start: usize) -> Result<usize, WireError> {
    let mut i = start + 1;
    while i < bytes.len() {
        match bytes[i] {
            b'\\' => {
                i += 2;
                if i > bytes.len() {
                    return Err(WireError::Codec("unterminated JSON string escape".into()));
                }
            }
            b'"' => return Ok(i + 1),
            _ => i += 1,
        }
    }
    Err(WireError::Codec("unterminated JSON string".into()))
}

fn scan_json_container(bytes: &[u8], start: usize) -> Result<usize, WireError> {
    let mut depth = 0usize;
    let mut i = start;
    while i < bytes.len() {
        match bytes[i] {
            b'"' => i = scan_json_string(bytes, i)?,
            b'{' | b'[' => {
                depth += 1;
                i += 1;
            }
            b'}' | b']' => {
                depth -= 1;
                i += 1;
                if depth == 0 {
                    return Ok(i);
                }
            }
            _ => i += 1,
        }
    }
    Err(WireError::Codec("unterminated JSON container".into()))
}

fn scan_json_value(bytes: &[u8], start: usize) -> Result<usize, WireError> {
    if start >= bytes.len() {
        return Err(WireError::Codec("unexpected end of JSON value".into()));
    }
    match bytes[start] {
        b'"' => scan_json_string(bytes, start),
        b'{' | b'[' => scan_json_container(bytes, start),
        b',' | b']' | b'}' => Err(WireError::Codec("unexpected JSON delimiter".into())),
        _ => {
            let mut i = start;
            while i < bytes.len()
                && !matches!(bytes[i], b',' | b']' | b'}' | b' ' | b'\t' | b'\n' | b'\r')
            {
                i += 1;
            }
            Ok(i)
        }
    }
}

/// Split a JSON array (`[e0, e1, ...]`) into raw, trimmed UTF-8 value slices with zero copying.
pub fn parse_json_array_elements(raw: &[u8]) -> Result<Vec<&[u8]>, WireError> {
    let mut pos = skip_ws(raw, 0);
    if raw.get(pos) != Some(&b'[') {
        return Err(WireError::Codec(
            "expected JSON array starting with '['".into(),
        ));
    }
    pos = skip_ws(raw, pos + 1);
    let mut elems = Vec::new();
    if raw.get(pos) == Some(&b']') {
        let after = skip_ws(raw, pos + 1);
        if after != raw.len() {
            return Err(WireError::Codec("trailing bytes after JSON array".into()));
        }
        return Ok(elems);
    }
    loop {
        let val_end = scan_json_value(raw, pos)?;
        elems.push(&raw[pos..val_end]);
        pos = skip_ws(raw, val_end);
        match raw.get(pos) {
            Some(&b',') => pos = skip_ws(raw, pos + 1),
            Some(&b']') => {
                let after = skip_ws(raw, pos + 1);
                if after != raw.len() {
                    return Err(WireError::Codec("trailing bytes after JSON array".into()));
                }
                return Ok(elems);
            }
            _ => return Err(WireError::Codec("expected ',' or ']' in JSON array".into())),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::parse_json_array_elements;

    #[test]
    fn splits_empty_primitives_escaped_strings_and_nested_containers() {
        assert!(parse_json_array_elements(b"[]").unwrap().is_empty());
        assert!(parse_json_array_elements(b" [  ] ").unwrap().is_empty());

        let elems = parse_json_array_elements(
            br#"[1, "a,\"b\"\\[]{}", true, null, {"k": [1, 2]}, ["x", "y"]]"#,
        )
        .unwrap();
        let strs: Vec<&str> = elems
            .iter()
            .map(|e| std::str::from_utf8(e).unwrap())
            .collect();
        assert_eq!(
            strs,
            vec![
                "1",
                r#""a,\"b\"\\[]{}""#,
                "true",
                "null",
                r#"{"k": [1, 2]}"#,
                r#"["x", "y"]"#,
            ]
        );
    }

    #[test]
    fn rejects_malformed_json_arrays() {
        for bad in [
            b"{}".as_slice(),
            b"[".as_slice(),
            b"[1,]".as_slice(),
            b"[,1]".as_slice(),
            b"[1 2]".as_slice(),
            b"[\"unterminated]".as_slice(),
            b"[\"bad\\".as_slice(),
            b"[[1, 2]".as_slice(),
            b"[] trailing".as_slice(),
            b"[1] trailing".as_slice(),
        ] {
            assert!(
                parse_json_array_elements(bad).is_err(),
                "expected error for {:?}",
                String::from_utf8_lossy(bad)
            );
        }
    }

    #[test]
    fn fast_binary_1d_and_multidim_arrays_stream_canonical_json() {
        use crate::codec::encode_value;
        use crate::json::write_raw_pg_value;
        use bytes::BytesMut;
        use pgdorm_ir::types::oid;
        use pgdorm_ir::{PgType, Value};

        let mut wire = BytesMut::new();
        let mut out = Vec::new();
        encode_value(&Value::Array(PgType::Int4, vec![]), &mut wire).unwrap();
        write_raw_pg_value(&wire, oid::INT4_ARRAY, &mut out).unwrap();
        assert_eq!(std::str::from_utf8(&out).unwrap(), "[]");

        wire.clear();
        out.clear();
        encode_value(
            &Value::Array(
                PgType::Text,
                vec![
                    Value::Text("plain".into()),
                    Value::Null,
                    Value::Text("a\"b\\c\n".into()),
                ],
            ),
            &mut wire,
        )
        .unwrap();
        write_raw_pg_value(&wire, oid::TEXT_ARRAY, &mut out).unwrap();
        assert_eq!(
            std::str::from_utf8(&out).unwrap(),
            r#"["plain",null,"a\"b\\c\n"]"#
        );

        wire.clear();
        out.clear();
        encode_value(
            &Value::Array(
                PgType::Numeric {
                    precision: None,
                    scale: None,
                },
                vec![
                    Value::Numeric("12.34".parse().unwrap()),
                    Value::Numeric("-0.50".parse().unwrap()),
                ],
            ),
            &mut wire,
        )
        .unwrap();
        write_raw_pg_value(&wire, oid::NUMERIC_ARRAY, &mut out).unwrap();
        assert_eq!(std::str::from_utf8(&out).unwrap(), r#"["12.34","-0.50"]"#);

        wire.clear();
        out.clear();
        encode_value(
            &Value::Array(
                PgType::Array(Box::new(PgType::Int4)),
                vec![Value::Array(
                    PgType::Int4,
                    vec![Value::Int4(1), Value::Int4(2)],
                )],
            ),
            &mut wire,
        )
        .unwrap();
        write_raw_pg_value(&wire, oid::INT4_ARRAY, &mut out).unwrap();
        assert_eq!(std::str::from_utf8(&out).unwrap(), "[[1,2]]");

        for bad in [
            &[0u8, 1, 2][..],
            &[0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 23][..],
            &[
                0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 23, 0xff, 0xff, 0xff, 0xff, 0, 0, 0, 1,
            ][..],
            &[
                0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 23, 0, 0, 0, 5, 0, 0, 0, 1, 0, 0,
            ][..],
        ] {
            out.clear();
            assert!(write_raw_pg_value(bad, oid::INT4_ARRAY, &mut out).is_err());
        }
    }
}
