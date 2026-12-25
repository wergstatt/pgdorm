//! Zero-copy 1D PostgreSQL binary array parser for columnar `array_agg(...)` hydration.

use super::array::{read_be_i32, read_be_u32};
use crate::error::WireError;

/// Zero-copy 1D PostgreSQL binary array element slices and element OID.
#[derive(Debug, PartialEq, Eq)]
pub struct BinaryArray1d<'a> {
    pub elem_oid: u32,
    pub cells: Vec<Option<&'a [u8]>>,
}

/// Parse a 1D PostgreSQL binary array payload without copying element bytes.
pub fn parse_binary_array_1d(bytes: &[u8]) -> Result<BinaryArray1d<'_>, WireError> {
    if bytes.len() < 12 {
        return Err(WireError::Codec("array header truncated".into()));
    }
    let (ndim, elem_oid) = (
        read_be_i32(bytes, 0, "array header truncated")?,
        read_be_u32(bytes, 8, "array header truncated")?,
    );
    if ndim == 0 {
        return Ok(BinaryArray1d {
            elem_oid,
            cells: Vec::new(),
        });
    }
    if ndim != 1 {
        return Err(WireError::Codec(format!(
            "expected 1D binary array, got ndim={ndim}"
        )));
    }
    if bytes.len() < 20 {
        return Err(WireError::Codec("array dim header truncated".into()));
    }
    let dim_len = read_be_i32(bytes, 12, "array dim header truncated")?;
    let count = usize::try_from(dim_len)
        .map_err(|_| WireError::Codec(format!("negative array dimension length: {dim_len}")))?;
    let remaining = bytes.len() - 20;
    if count.checked_mul(4).is_none_or(|min_b| min_b > remaining) {
        return Err(WireError::Codec(format!(
            "array element count {count} exceeds remaining {remaining} bytes"
        )));
    }
    let (mut pos, mut cells) = (20usize, Vec::with_capacity(count));
    for _ in 0..count {
        let elen = read_be_i32(bytes, pos, "array element length truncated")?;
        pos += 4;
        if elen < 0 {
            cells.push(None);
            continue;
        }
        let end = pos
            .checked_add(elen as usize)
            .filter(|&e| e <= bytes.len())
            .ok_or_else(|| WireError::Codec("array element data truncated".into()))?;
        cells.push(Some(&bytes[pos..end]));
        pos = end;
    }
    Ok(BinaryArray1d { elem_oid, cells })
}

#[cfg(test)]
mod tests {
    use bytes::BytesMut;
    use pgdorm_ir::types::oid;
    use pgdorm_ir::{PgType, Value};

    use super::{parse_binary_array_1d, BinaryArray1d};
    use crate::codec::encode_value;

    #[test]
    fn parse_binary_array_1d_slices_empty_nulls_and_errors() {
        let mut buf = BytesMut::new();
        encode_value(&Value::Array(PgType::Int8, vec![]), &mut buf).unwrap();
        assert_eq!(
            parse_binary_array_1d(&buf).unwrap(),
            BinaryArray1d {
                elem_oid: oid::INT8,
                cells: vec![]
            }
        );
        buf.clear();
        encode_value(
            &Value::Array(
                PgType::Text,
                vec![
                    Value::Text("hi".into()),
                    Value::Null,
                    Value::Text("".into()),
                ],
            ),
            &mut buf,
        )
        .unwrap();
        assert_eq!(
            parse_binary_array_1d(&buf).unwrap(),
            BinaryArray1d {
                elem_oid: oid::TEXT,
                cells: vec![Some(&b"hi"[..]), None, Some(&b""[..])]
            }
        );
        assert!(parse_binary_array_1d(&buf[..8]).is_err());
        assert!(parse_binary_array_1d(&buf[..buf.len() - 1]).is_err());
        buf.clear();
        encode_value(
            &Value::Array(
                PgType::Array(Box::new(PgType::Int4)),
                vec![Value::Array(PgType::Int4, vec![Value::Int4(1)])],
            ),
            &mut buf,
        )
        .unwrap();
        assert!(parse_binary_array_1d(&buf).is_err());
    }
}
