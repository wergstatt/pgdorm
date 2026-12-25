//! Rectangular N-D PostgreSQL binary array codec (`ndim >= 0`).

use bytes::{BufMut, BytesMut};
use pgdorm_ir::types::oid;
use pgdorm_ir::{PgType, Value};
use postgres_protocol::IsNull;

use crate::codec::{decode_value, encode_value};
use crate::error::WireError;

fn leaf_elem_type(mut ty: &PgType) -> &PgType {
    while let PgType::Array(inner) = ty {
        ty = inner;
    }
    ty
}

pub(super) fn read_be_i32(
    bytes: &[u8],
    offset: usize,
    err: &'static str,
) -> Result<i32, WireError> {
    let arr: [u8; 4] = offset
        .checked_add(4)
        .and_then(|end| bytes.get(offset..end))
        .ok_or_else(|| WireError::Codec(err.into()))?
        .try_into()
        .map_err(|_| WireError::Codec(err.into()))?;
    Ok(i32::from_be_bytes(arr))
}

pub(super) fn read_be_u32(
    bytes: &[u8],
    offset: usize,
    err: &'static str,
) -> Result<u32, WireError> {
    read_be_i32(bytes, offset, err).map(|v| v as u32)
}

fn collect_nd_array<'a>(
    items: &'a [Value],
    flat: &mut Vec<&'a Value>,
) -> Result<Vec<i32>, WireError> {
    if items.is_empty() {
        return Ok(Vec::new());
    }
    if matches!(items[0], Value::Array(_, _)) {
        let mut expected_sub: Option<Vec<i32>> = None;
        for item in items {
            let Value::Array(_, sub) = item else {
                return Err(WireError::Codec(
                    "ragged multi-dimensional array: mixed scalar and array elements".into(),
                ));
            };
            let sub_dims = collect_nd_array(sub, flat)?;
            match &expected_sub {
                None => expected_sub = Some(sub_dims),
                Some(exp) if *exp != sub_dims => {
                    return Err(WireError::Codec(format!(
                        "ragged multi-dimensional array: expected sub-dimensions {exp:?}, got {sub_dims:?}"
                    )));
                }
                Some(_) => {}
            }
        }
        let sub_dims = expected_sub.unwrap_or_default();
        if sub_dims.is_empty() {
            return Ok(Vec::new());
        }
        let mut dims = Vec::with_capacity(1 + sub_dims.len());
        dims.push(items.len() as i32);
        dims.extend(sub_dims);
        Ok(dims)
    } else {
        for item in items {
            if matches!(item, Value::Array(_, _)) {
                return Err(WireError::Codec(
                    "ragged multi-dimensional array: mixed scalar and array elements".into(),
                ));
            }
            flat.push(item);
        }
        Ok(vec![items.len() as i32])
    }
}

fn push_text_array_item(item: &Value, out: &mut String) -> Result<(), WireError> {
    match item {
        Value::Null => out.push_str("NULL"),
        Value::Text(s) => {
            out.push('"');
            for ch in s.chars() {
                if ch == '"' || ch == '\\' {
                    out.push('\\');
                }
                out.push(ch);
            }
            out.push('"');
        }
        Value::Array(_, sub) => write_text_array_literal(sub, out)?,
        other => {
            return Err(WireError::Codec(format!(
                "unsupported element in unknown-typed text array: {other:?}"
            )));
        }
    }
    Ok(())
}

fn write_text_array_literal(items: &[Value], out: &mut String) -> Result<(), WireError> {
    out.push('{');
    for (idx, item) in items.iter().enumerate() {
        if idx > 0 {
            out.push(',');
        }
        push_text_array_item(item, out)?;
    }
    out.push('}');
    Ok(())
}

pub(super) fn encode_array(
    elem_ty: &PgType,
    items: &[Value],
    buf: &mut BytesMut,
) -> Result<(), WireError> {
    let leaf_ty = leaf_elem_type(elem_ty);
    if matches!(leaf_ty, PgType::Unknown) {
        let mut out = String::with_capacity(items.len() * 8 + 2);
        write_text_array_literal(items, &mut out)?;
        buf.put_slice(out.as_bytes());
        return Ok(());
    }
    let wire_elem_oid = match leaf_ty {
        PgType::Custom(_) => PgType::Text.pg_oid(),
        PgType::Varchar(_) => oid::VARCHAR,
        _ => leaf_ty.pg_oid(),
    };
    let mut flat = Vec::new();
    let dims = collect_nd_array(items, &mut flat)?;
    if dims.is_empty() {
        buf.put_i32(0);
        buf.put_i32(0);
        buf.put_u32(wire_elem_oid);
        return Ok(());
    }

    let has_null = flat.iter().any(|v| matches!(v, Value::Null));
    buf.put_i32(dims.len() as i32);
    buf.put_i32(i32::from(has_null));
    buf.put_u32(wire_elem_oid);
    for d in dims {
        buf.put_i32(d);
        buf.put_i32(1);
    }

    let mut elem_buf = BytesMut::new();
    for item in flat {
        elem_buf.clear();
        match encode_value(item, &mut elem_buf)? {
            IsNull::Yes => buf.put_i32(-1),
            IsNull::No => {
                buf.put_i32(elem_buf.len() as i32);
                buf.put_slice(&elem_buf);
            }
        }
    }
    Ok(())
}

fn nest_array(dims: &[usize], elem_ty: &PgType, iter: &mut std::vec::IntoIter<Value>) -> Value {
    if dims.len() == 1 {
        let items: Vec<Value> = iter.take(dims[0]).collect();
        return Value::Array(elem_ty.clone(), items);
    }
    let mut inner_ty = elem_ty.clone();
    for _ in 1..dims.len() {
        inner_ty = PgType::Array(Box::new(inner_ty));
    }
    let mut items = Vec::with_capacity(dims[0]);
    for _ in 0..dims[0] {
        items.push(nest_array(&dims[1..], elem_ty, iter));
    }
    Value::Array(inner_ty, items)
}

/// PostgreSQL's hard upper bound on array dimensionality (`MAXDIM` in `c.h`).
const PG_MAXDIM: i32 = 6;

pub(super) fn decode_array(bytes: &[u8]) -> Result<Value, WireError> {
    if bytes.len() < 12 {
        return Err(WireError::Codec("array header truncated".into()));
    }
    let ndim = read_be_i32(bytes, 0, "array header truncated")?;
    let elem_oid = read_be_u32(bytes, 8, "array header truncated")?;
    let elem_ty = PgType::from_oid(elem_oid)
        .ok_or_else(|| WireError::Codec(format!("unsupported array element OID {elem_oid}")))?;

    if ndim == 0 {
        return Ok(Value::Array(elem_ty, Vec::new()));
    }
    if ndim < 0 {
        return Err(WireError::Codec(format!("negative array ndim: {ndim}")));
    }
    if ndim > PG_MAXDIM {
        return Err(WireError::Codec(format!(
            "array ndim {ndim} exceeds PostgreSQL MAXDIM ({PG_MAXDIM})"
        )));
    }
    let ndim = ndim as usize;
    let header_len = 12usize
        .checked_add(
            ndim.checked_mul(8)
                .ok_or_else(|| WireError::Codec("array dim header size overflow".into()))?,
        )
        .ok_or_else(|| WireError::Codec("array dim header size overflow".into()))?;
    if bytes.len() < header_len {
        return Err(WireError::Codec("array dim header truncated".into()));
    }
    let mut dims = Vec::with_capacity(ndim);
    let mut total: usize = 1;
    for i in 0..ndim {
        let d = read_be_i32(bytes, 12 + i * 8, "array dim header truncated")?;
        if d < 0 {
            return Err(WireError::Codec(format!(
                "negative array dimension length: {d}"
            )));
        }
        let d = d as usize;
        dims.push(d);
        total = total
            .checked_mul(d)
            .ok_or_else(|| WireError::Codec("array element count overflow".into()))?;
    }
    if total == 0 {
        return Ok(Value::Array(elem_ty, Vec::new()));
    }
    let remaining = bytes.len() - header_len;
    if total
        .checked_mul(4)
        .is_none_or(|min_bytes| min_bytes > remaining)
    {
        return Err(WireError::Codec(format!(
            "array element count {total} exceeds remaining {remaining} bytes"
        )));
    }
    let mut pos = header_len;
    let mut flat = Vec::with_capacity(total);
    for _ in 0..total {
        let elen = read_be_i32(bytes, pos, "array element length truncated")?;
        pos += 4;
        if elen < 0 {
            flat.push(Value::Null);
        } else {
            let elen = elen as usize;
            if pos.checked_add(elen).is_none_or(|end| end > bytes.len()) {
                return Err(WireError::Codec("array element data truncated".into()));
            }
            flat.push(decode_value(&bytes[pos..pos + elen], elem_oid)?);
            pos += elen;
        }
    }
    let mut iter = flat.into_iter();
    Ok(nest_array(&dims, &elem_ty, &mut iter))
}

#[cfg(test)]
mod tests {
    use bytes::BytesMut;
    use pgdorm_ir::types::oid;
    use pgdorm_ir::{PgType, Value};

    use crate::codec::{decode_value, encode_value};

    #[test]
    fn array_nd_binary_roundtrip_and_ragged_rejection() {
        let matrix = Value::Array(
            PgType::Array(Box::new(PgType::Int4)),
            vec![
                Value::Array(PgType::Int4, vec![Value::Int4(1), Value::Null]),
                Value::Array(PgType::Int4, vec![Value::Int4(3), Value::Int4(4)]),
            ],
        );
        let mut buf = BytesMut::new();
        encode_value(&matrix, &mut buf).unwrap();
        let decoded = decode_value(&buf, oid::INT4_ARRAY).unwrap();
        assert_eq!(decoded, matrix);

        let ragged = Value::Array(
            PgType::Array(Box::new(PgType::Int4)),
            vec![
                Value::Array(PgType::Int4, vec![Value::Int4(1), Value::Int4(2)]),
                Value::Array(PgType::Int4, vec![Value::Int4(3)]),
            ],
        );
        buf.clear();
        assert!(encode_value(&ragged, &mut buf).is_err());
    }

    #[test]
    fn varchar_and_bpchar_array_binary_codec_roundtrip() {
        use crate::codec::is_binary_supported_oid;

        assert!(is_binary_supported_oid(oid::VARCHAR_ARRAY));
        assert!(is_binary_supported_oid(oid::BPCHAR_ARRAY));
        assert_eq!(PgType::Varchar(32).array_oid(), oid::VARCHAR_ARRAY);
        assert_eq!(
            PgType::from_oid(oid::VARCHAR_ARRAY),
            Some(PgType::Array(Box::new(PgType::Text)))
        );
        assert_eq!(
            PgType::from_oid(oid::BPCHAR_ARRAY),
            Some(PgType::Array(Box::new(PgType::Text)))
        );

        let arr = Value::Array(
            PgType::Varchar(32),
            vec![
                Value::Text("alpha".into()),
                Value::Null,
                Value::Text("beta".into()),
            ],
        );
        let mut buf = BytesMut::new();
        encode_value(&arr, &mut buf).unwrap();
        // Verify header carries VARCHAR element OID (1043) so PG matches varchar[].
        let elem_oid = u32::from_be_bytes(buf[8..12].try_into().unwrap());
        assert_eq!(elem_oid, oid::VARCHAR);

        let decoded_varchar = decode_value(&buf, oid::VARCHAR_ARRAY).unwrap();
        assert_eq!(
            decoded_varchar,
            Value::Array(
                PgType::Text,
                vec![
                    Value::Text("alpha".into()),
                    Value::Null,
                    Value::Text("beta".into())
                ]
            )
        );

        // Simulate PG sending BPCHAR_ARRAY (1014) with BPCHAR element OID (1042).
        buf[8..12].copy_from_slice(&oid::BPCHAR.to_be_bytes());
        let decoded_bpchar = decode_value(&buf, oid::BPCHAR_ARRAY).unwrap();
        assert_eq!(decoded_bpchar, decoded_varchar);
    }

    #[test]
    fn unknown_array_encodes_as_pg_text_array_literal() {
        let arr = Value::Array(
            PgType::Unknown,
            vec![
                Value::Text("r".into()),
                Value::Text("a\"b\\c".into()),
                Value::Null,
                Value::Text("".into()),
            ],
        );
        let mut buf = BytesMut::new();
        encode_value(&arr, &mut buf).unwrap();
        assert_eq!(
            std::str::from_utf8(&buf).unwrap(),
            r#"{"r","a\"b\\c",NULL,""}"#
        );
        let nested = Value::Array(
            PgType::Array(Box::new(PgType::Unknown)),
            vec![Value::Array(PgType::Unknown, vec![Value::Text("x".into())])],
        );
        buf.clear();
        encode_value(&nested, &mut buf).unwrap();
        assert_eq!(std::str::from_utf8(&buf).unwrap(), r#"{{"x"}}"#);
        let bad = Value::Array(PgType::Unknown, vec![Value::Int4(1)]);
        buf.clear();
        assert!(encode_value(&bad, &mut buf).is_err());
        let empty = Value::Array(PgType::Unknown, vec![]);
        buf.clear();
        encode_value(&empty, &mut buf).unwrap();
        assert_eq!(std::str::from_utf8(&buf).unwrap(), "{}");
    }
}
