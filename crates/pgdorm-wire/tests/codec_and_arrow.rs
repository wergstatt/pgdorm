#![allow(
    clippy::unwrap_used,
    clippy::too_many_lines,
    clippy::cognitive_complexity
)]

use std::sync::Arc;
use std::time::Duration;

use arrow_array::{
    Array, Date64Array, Decimal128Array, Float32Array, Float64Array, Int32Array, Int8Array,
    LargeBinaryArray, LargeStringArray, ListArray, RecordBatch, Time32MillisecondArray,
    Time32SecondArray, Time64NanosecondArray, TimestampMillisecondArray, TimestampNanosecondArray,
    TimestampSecondArray, UInt16Array, UInt32Array, UInt8Array,
};
use arrow_schema::{DataType, Field, Schema, TimeUnit};
use bytes::{BufMut, BytesMut};
use pgdorm_compiler::compile_raw;
use pgdorm_ir::types::oid;
use pgdorm_ir::{PgNumeric, PgRange, PgType, RangeSubType, Value};
use pgdorm_wire::arrow::copy_in::{
    arrow_cell_to_value, encode_batch_copy_binary, encode_batch_copy_text,
};
use pgdorm_wire::arrow::rows_to_record_batch;
use pgdorm_wire::codec::{decode_value, encode_value, is_binary_supported_oid};
use pgdorm_wire::copy::IncrementalCopyDecoder;
use pgdorm_wire::{
    query_result_to_json_array, query_result_to_json_object, query_result_to_record_batch,
    ColumnMeta, FlushHooks, PgConfig, PgConn, PoolMode, QueryResult,
};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

fn put_msg(buf: &mut Vec<u8>, tag: u8, payload: &[u8]) {
    buf.push(tag);
    buf.extend_from_slice(&((payload.len() + 4) as i32).to_be_bytes());
    buf.extend_from_slice(payload);
}

fn wire_query_result(cols: Vec<ColumnMeta>, vals: Vec<Value>) -> QueryResult {
    tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap()
        .block_on(async move {
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let port = listener.local_addr().unwrap().port();
            let srv = tokio::spawn(async move {
                let (mut s, _) = listener.accept().await.unwrap();
                loop {
                    let mut len_buf = [0u8; 4];
                    s.read_exact(&mut len_buf).await.unwrap();
                    let len = i32::from_be_bytes(len_buf) as usize;
                    let mut body = vec![0u8; len - 4];
                    s.read_exact(&mut body).await.unwrap();
                    if body == 80_877_103i32.to_be_bytes() {
                        s.write_all(b"N").await.unwrap();
                        continue;
                    }
                    break;
                }
                let mut hs = Vec::new();
                put_msg(&mut hs, b'R', &0i32.to_be_bytes());
                put_msg(&mut hs, b'S', b"server_version\x0019.0\0");
                put_msg(&mut hs, b'K', &[0; 8]);
                put_msg(&mut hs, b'Z', b"I");
                s.write_all(&hs).await.unwrap();

                loop {
                    let mut hdr = [0u8; 5];
                    s.read_exact(&mut hdr).await.unwrap();
                    let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
                    let mut body = vec![0u8; len - 4];
                    s.read_exact(&mut body).await.unwrap();
                    if hdr[0] == b'S' {
                        break;
                    }
                }
                let mut rd = Vec::new();
                rd.extend_from_slice(&(cols.len() as i16).to_be_bytes());
                for c in &cols {
                    rd.extend_from_slice(c.name.as_bytes());
                    rd.push(0);
                    rd.extend_from_slice(&0i32.to_be_bytes());
                    rd.extend_from_slice(&0i16.to_be_bytes());
                    rd.extend_from_slice(&(c.pg_oid as i32).to_be_bytes());
                    rd.extend_from_slice(&(-1i16).to_be_bytes());
                    rd.extend_from_slice(&(-1i32).to_be_bytes());
                    rd.extend_from_slice(&c.format.to_be_bytes());
                }
                let mut dr = BytesMut::new();
                dr.put_i16(vals.len() as i16);
                let mut cell = BytesMut::new();
                for v in &vals {
                    cell.clear();
                    match encode_value(v, &mut cell).unwrap() {
                        postgres_protocol::IsNull::Yes => dr.put_i32(-1),
                        postgres_protocol::IsNull::No => {
                            dr.put_i32(cell.len() as i32);
                            dr.put_slice(&cell);
                        }
                    }
                }
                let mut resp = Vec::new();
                put_msg(&mut resp, b'1', &[]);
                put_msg(&mut resp, b't', &0i16.to_be_bytes());
                put_msg(&mut resp, b'T', &rd);
                put_msg(&mut resp, b'2', &[]);
                put_msg(&mut resp, b'D', &dr);
                put_msg(&mut resp, b'C', b"SELECT 1\0");
                put_msg(&mut resp, b'3', &[]);
                put_msg(&mut resp, b'Z', b"I");
                s.write_all(&resp).await.unwrap();
            });
            let cfg =
                PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
            let mut conn = PgConn::connect(&cfg).await.unwrap();
            let q = compile_raw("SELECT 1".into(), vec![], vec![], true);
            let res = conn
                .query_compiled(&q, &FlushHooks::default())
                .await
                .unwrap();
            srv.await.unwrap();
            res
        })
}

fn col_meta(name: &str, pg_oid: u32) -> ColumnMeta {
    ColumnMeta {
        name: name.into(),
        pg_oid,
        format: 1,
    }
}

#[test]
fn decodes_macaddr_macaddr8_tsvector_and_composite_edge_cases() {
    assert!(is_binary_supported_oid(oid::MACADDR));
    assert!(is_binary_supported_oid(oid::MACADDR8));
    assert!(is_binary_supported_oid(oid::MACADDR_ARRAY));
    assert!(is_binary_supported_oid(oid::MACADDR8_ARRAY));
    assert!(is_binary_supported_oid(oid::OID));
    assert!(is_binary_supported_oid(oid::OID_ARRAY));
    assert!(is_binary_supported_oid(oid::NUMRANGE));
    assert!(is_binary_supported_oid(oid::NUMRANGE_ARRAY));
    assert!(is_binary_supported_oid(oid::TSRANGE));
    assert!(is_binary_supported_oid(oid::TSRANGE_ARRAY));
    assert!(is_binary_supported_oid(oid::TSVECTOR));

    // Binary array decode for MACADDR_ARRAY (1040), MACADDR8_ARRAY (775), OID_ARRAY (1028)
    let mut mac_arr = BytesMut::new();
    mac_arr.put_i32(1);
    mac_arr.put_i32(1);
    mac_arr.put_u32(oid::MACADDR);
    mac_arr.put_i32(2);
    mac_arr.put_i32(1);
    mac_arr.put_i32(6);
    mac_arr.put_slice(&[0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xff]);
    mac_arr.put_i32(-1);
    assert_eq!(
        decode_value(&mac_arr, oid::MACADDR_ARRAY).unwrap(),
        Value::Array(
            PgType::Text,
            vec![Value::Text("aa:bb:cc:dd:ee:ff".into()), Value::Null]
        )
    );

    let mut mac8_arr = BytesMut::new();
    mac8_arr.put_i32(1);
    mac8_arr.put_i32(0);
    mac8_arr.put_u32(oid::MACADDR8);
    mac8_arr.put_i32(1);
    mac8_arr.put_i32(1);
    mac8_arr.put_i32(8);
    mac8_arr.put_slice(&[1, 2, 3, 4, 5, 6, 7, 8]);
    assert_eq!(
        decode_value(&mac8_arr, oid::MACADDR8_ARRAY).unwrap(),
        Value::Array(
            PgType::Text,
            vec![Value::Text("01:02:03:04:05:06:07:08".into())]
        )
    );

    let mut oid_arr = BytesMut::new();
    oid_arr.put_i32(1);
    oid_arr.put_i32(0);
    oid_arr.put_u32(oid::OID);
    oid_arr.put_i32(2);
    oid_arr.put_i32(1);
    oid_arr.put_i32(4);
    oid_arr.put_u32(25);
    oid_arr.put_i32(4);
    oid_arr.put_u32(3_000_000_000);
    assert_eq!(
        decode_value(&oid_arr, oid::OID_ARRAY).unwrap(),
        Value::Array(
            PgType::Int8,
            vec![Value::Int8(25), Value::Int8(3_000_000_000)]
        )
    );

    // NUMRANGE (3906) and TSRANGE (3908) binary roundtrip
    let num_rng = Value::Range(
        RangeSubType::Numeric,
        PgRange {
            empty: false,
            lower: Some(Box::new(Value::Numeric("1.25".parse().unwrap()))),
            upper: Some(Box::new(Value::Numeric("9.50".parse().unwrap()))),
            lower_inc: true,
            upper_inc: false,
        },
    );
    let mut rbuf = BytesMut::new();
    encode_value(&num_rng, &mut rbuf).unwrap();
    assert_eq!(decode_value(&rbuf, oid::NUMRANGE).unwrap(), num_rng);

    let ts_rng = Value::Range(
        RangeSubType::Timestamp,
        PgRange {
            empty: false,
            lower: Some(Box::new(Value::TimestampMicros(1_000_000))),
            upper: Some(Box::new(Value::TimestampMicros(2_000_000))),
            lower_inc: true,
            upper_inc: true,
        },
    );
    rbuf.clear();
    encode_value(&ts_rng, &mut rbuf).unwrap();
    assert_eq!(decode_value(&rbuf, oid::TSRANGE).unwrap(), ts_rng);

    assert_eq!(
        decode_value(&[0x41, 0x42, 0x43, 0x44, 0x45, 0x46], oid::MACADDR).unwrap(),
        Value::Text("41:42:43:44:45:46".into())
    );
    assert_eq!(
        decode_value(&[1, 2, 3, 4, 5, 6, 7, 8], oid::MACADDR8).unwrap(),
        Value::Text("01:02:03:04:05:06:07:08".into())
    );
    assert!(decode_value(&[1, 2], oid::MACADDR).is_err());

    let mut tsv = BytesMut::new();
    tsv.put_u32(2);
    tsv.put_slice(b"a'b\\c\0");
    tsv.put_u16(4);
    tsv.put_u16((3 << 14) | 1);
    tsv.put_u16((2 << 14) | 2);
    tsv.put_u16((1 << 14) | 3);
    tsv.put_u16(4);
    tsv.put_slice(b"world\0");
    tsv.put_u16(0);
    assert_eq!(
        decode_value(&tsv, oid::TSVECTOR).unwrap(),
        Value::Text("'a''b\\\\c':1A,2B,3C,4 'world'".into())
    );
    assert!(decode_value(&[0, 1], oid::TSVECTOR).is_err());
    assert!(decode_value(&[0, 0, 0, 1, b'a'], oid::TSVECTOR).is_err());
    assert!(decode_value(&[0, 0, 0, 1, b'a', 0, 0], oid::TSVECTOR).is_err());
    assert!(decode_value(&[0, 0, 0, 1, b'a', 0, 0, 1, 0], oid::TSVECTOR).is_err());

    let empty_rng = Value::Range(
        RangeSubType::Int4,
        PgRange {
            empty: true,
            lower: None,
            upper: None,
            lower_inc: false,
            upper_inc: false,
        },
    );
    let mut buf = BytesMut::new();
    encode_value(&empty_rng, &mut buf).unwrap();
    assert_eq!(decode_value(&buf, oid::INT4RANGE).unwrap(), empty_rng);

    let unbounded = Value::Range(
        RangeSubType::Int4,
        PgRange {
            empty: false,
            lower: None,
            upper: Some(Box::new(Value::Int4(99))),
            lower_inc: false,
            upper_inc: true,
        },
    );
    buf.clear();
    encode_value(&unbounded, &mut buf).unwrap();
    assert_eq!(decode_value(&buf, oid::INT4RANGE).unwrap(), unbounded);
    assert!(decode_value(&[], oid::INT4RANGE).is_err());
    assert!(decode_value(&[0x00, 0, 0, 0, 99, 1], oid::INT4RANGE).is_err());
    buf.clear();
    assert!(encode_value(&Value::Record(vec![Value::Int4(1)]), &mut buf).is_err());
    assert!(decode_value(&[2, 24, 0, 3, 1, 2, 3], oid::INET).is_err());
}

#[test]
fn arrow_export_temporal_high_scale_decimal_lists_and_2d_arrays() {
    let dec30: PgNumeric = "123.000000000000000000000000000001".parse().unwrap();
    let res = wire_query_result(
        vec![
            col_meta("d", oid::DATE),
            col_meta("t", oid::TIME),
            col_meta("ts", oid::TIMESTAMP),
            col_meta("tz", oid::TIMESTAMPTZ),
            col_meta("dec30", oid::NUMERIC),
            col_meta("f4a", oid::FLOAT4_ARRAY),
            col_meta("numa", oid::NUMERIC_ARRAY),
            col_meta("tza", oid::TIMESTAMPTZ_ARRAY),
            col_meta("da", oid::DATE_ARRAY),
            col_meta("mat", oid::INT4_ARRAY),
            col_meta("rng", oid::INT4RANGE),
            col_meta("ba", oid::BOOL_ARRAY),
            col_meta("i2a", oid::INT2_ARRAY),
            col_meta("i8a", oid::INT8_ARRAY),
            col_meta("f8a", oid::FLOAT8_ARRAY),
            col_meta("ta", oid::TEXT_ARRAY),
            col_meta("ua", oid::UUID_ARRAY),
            col_meta("tma", oid::TIME_ARRAY),
            col_meta("tsa", oid::TIMESTAMP_ARRAY),
        ],
        vec![
            Value::DateDays(0),
            Value::TimeMicros(3_600_000_000),
            Value::TimestampMicros(0),
            Value::TimestamptzMicros(0),
            Value::Numeric(dec30),
            Value::Array(PgType::Float4, vec![Value::Float4(1.5), Value::Null]),
            Value::Array(
                PgType::Numeric {
                    precision: None,
                    scale: None,
                },
                vec![Value::Numeric("1.25".parse().unwrap())],
            ),
            Value::Array(PgType::Timestamptz, vec![Value::TimestamptzMicros(0)]),
            Value::Array(PgType::Date, vec![Value::DateDays(0)]),
            Value::Array(
                PgType::Array(Box::new(PgType::Int4)),
                vec![
                    Value::Array(PgType::Int4, vec![Value::Int4(1), Value::Int4(2)]),
                    Value::Array(PgType::Int4, vec![Value::Int4(3), Value::Null]),
                ],
            ),
            Value::Range(
                RangeSubType::Int4,
                PgRange {
                    empty: false,
                    lower: Some(Box::new(Value::Int4(1))),
                    upper: Some(Box::new(Value::Int4(5))),
                    lower_inc: true,
                    upper_inc: false,
                },
            ),
            Value::Array(PgType::Bool, vec![Value::Bool(true), Value::Null]),
            Value::Array(PgType::Int2, vec![Value::Int2(1), Value::Null]),
            Value::Array(PgType::Int8, vec![Value::Int8(10), Value::Null]),
            Value::Array(PgType::Float8, vec![Value::Float8(2.5), Value::Null]),
            Value::Array(PgType::Text, vec![Value::Text("hi".into()), Value::Null]),
            Value::Array(
                PgType::Uuid,
                vec![Value::Uuid(uuid::Uuid::nil()), Value::Null],
            ),
            Value::Array(PgType::Time, vec![Value::TimeMicros(1000), Value::Null]),
            Value::Array(
                PgType::Timestamp,
                vec![Value::TimestampMicros(0), Value::Null],
            ),
        ],
    );
    let batch = query_result_to_record_batch(&res).unwrap();
    assert_eq!(batch.num_rows(), 1);
    assert_eq!(*batch.schema().field(0).data_type(), DataType::Date32);
    assert_eq!(
        *batch.schema().field(1).data_type(),
        DataType::Time64(TimeUnit::Microsecond)
    );
    assert_eq!(
        *batch.schema().field(2).data_type(),
        DataType::Timestamp(TimeUnit::Microsecond, None)
    );
    assert_eq!(
        *batch.schema().field(4).data_type(),
        DataType::Decimal128(38, 30)
    );
    let mat_col = batch
        .column(9)
        .as_any()
        .downcast_ref::<ListArray>()
        .unwrap();
    assert!(matches!(mat_col.value(0).data_type(), DataType::List(_)));

    // Empty rows_to_record_batch fallback + null list + error branch
    let empty_batch = rows_to_record_batch(&[("a".into(), PgType::Date)], &[]).unwrap();
    assert_eq!(empty_batch.num_rows(), 0);
    let null_list = rows_to_record_batch(
        &[("xs".into(), PgType::Array(Box::new(PgType::Int4)))],
        &[vec![Value::Null]],
    )
    .unwrap();
    assert_eq!(null_list.num_rows(), 1);
    assert!(rows_to_record_batch(
        &[("xs".into(), PgType::Array(Box::new(PgType::Int4)))],
        &[vec![Value::Int4(1)]],
    )
    .is_err());
    // Type mismatch error cases for copy_in extractors
    let bad_str = arrow_array::StringArray::from(vec!["not-a-uuid"]);
    assert!(arrow_cell_to_value(&bad_str, 0, &PgType::Float8).is_err());
    assert!(arrow_cell_to_value(&bad_str, 0, &PgType::Uuid).is_err());
    let ok_uuid = arrow_array::StringArray::from(vec!["00000000-0000-0000-0000-000000000000"]);
    assert_eq!(
        arrow_cell_to_value(&ok_uuid, 0, &PgType::Uuid).unwrap(),
        Value::Uuid(uuid::Uuid::nil())
    );
}

#[test]
fn arrow_copy_in_variants_and_copy_decimal_scale_harmonization() {
    let d64 = Date64Array::from(vec![-86_400_000i64]);
    assert!(matches!(
        arrow_cell_to_value(&d64, 0, &PgType::Date).unwrap(),
        Value::DateDays(_)
    ));
    let t_ns = Time64NanosecondArray::from(vec![1_500i64]);
    assert_eq!(
        arrow_cell_to_value(&t_ns, 0, &PgType::Time).unwrap(),
        Value::TimeMicros(1)
    );
    let t_ms = Time32MillisecondArray::from(vec![5i32]);
    assert_eq!(
        arrow_cell_to_value(&t_ms, 0, &PgType::Time).unwrap(),
        Value::TimeMicros(5_000)
    );
    let t_s = Time32SecondArray::from(vec![2i32]);
    assert_eq!(
        arrow_cell_to_value(&t_s, 0, &PgType::Time).unwrap(),
        Value::TimeMicros(2_000_000)
    );
    let ts_ns = TimestampNanosecondArray::from(vec![-1i64]).with_timezone("UTC");
    let v_tz = arrow_cell_to_value(&ts_ns, 0, &PgType::Timestamptz).unwrap();
    assert_eq!(
        v_tz,
        Value::TimestamptzMicros(-1 - pgdorm_ir::PG_EPOCH_UNIX_US)
    );
    let ts_naive = TimestampMillisecondArray::from(vec![1000i64]);
    assert!(arrow_cell_to_value(&ts_naive, 0, &PgType::Timestamptz).is_err());
    assert!(arrow_cell_to_value(&ts_naive, 0, &PgType::Timestamp).is_ok());
    let ts_s = TimestampSecondArray::from(vec![1i64]);
    assert!(arrow_cell_to_value(&ts_s, 0, &PgType::Timestamp).is_ok());

    let f64_arr = Float64Array::from(vec![1.5]);
    assert_eq!(
        arrow_cell_to_value(&f64_arr, 0, &PgType::Float4).unwrap(),
        Value::Float4(1.5)
    );
    let f32_arr = Float32Array::from(vec![2.5]);
    assert_eq!(
        arrow_cell_to_value(&f32_arr, 0, &PgType::Float8).unwrap(),
        Value::Float8(2.5)
    );
    let i32_arr = Int32Array::from(vec![7]);
    assert_eq!(
        arrow_cell_to_value(&i32_arr, 0, &PgType::Float8).unwrap(),
        Value::Float8(7.0)
    );
    for (arr, exp) in [
        (Arc::new(Int8Array::from(vec![1i8])) as Arc<dyn Array>, 1i64),
        (Arc::new(UInt8Array::from(vec![2u8])) as Arc<dyn Array>, 2),
        (Arc::new(UInt16Array::from(vec![3u16])) as Arc<dyn Array>, 3),
        (Arc::new(UInt32Array::from(vec![4u32])) as Arc<dyn Array>, 4),
    ] {
        assert_eq!(
            arrow_cell_to_value(arr.as_ref(), 0, &PgType::Int8).unwrap(),
            Value::Int8(exp)
        );
    }
    let lstr = LargeStringArray::from(vec!["hello"]);
    assert_eq!(
        arrow_cell_to_value(&lstr, 0, &PgType::Text).unwrap(),
        Value::Text("hello".into())
    );
    let lbin = LargeBinaryArray::from(vec![&b"xy"[..]]);
    assert_eq!(
        arrow_cell_to_value(&lbin, 0, &PgType::Bytea).unwrap(),
        Value::Bytea(b"xy".to_vec())
    );

    let cols = vec![
        ("label".to_string(), PgType::Text),
        (
            "amt".to_string(),
            PgType::Numeric {
                precision: None,
                scale: None,
            },
        ),
    ];
    let mut copy_bytes = BytesMut::new();
    copy_bytes.put_slice(b"PGCOPY\n\xff\r\n\0");
    copy_bytes.put_u32(0);
    copy_bytes.put_u32(0);
    for (lbl, raw_opt) in [("a", Some("1.5")), ("b", None), ("c", Some("2.2500"))] {
        copy_bytes.put_i16(2);
        copy_bytes.put_i32(lbl.len() as i32);
        copy_bytes.put_slice(lbl.as_bytes());
        match raw_opt {
            Some(raw) => {
                let mut cell = BytesMut::new();
                encode_value(&Value::Numeric(raw.parse().unwrap()), &mut cell).unwrap();
                copy_bytes.put_i32(cell.len() as i32);
                copy_bytes.put_slice(&cell);
            }
            None => copy_bytes.put_i32(-1),
        }
    }
    copy_bytes.put_i16(-1);

    let mut dec = IncrementalCopyDecoder::new(cols.clone(), 2);
    dec.push(&copy_bytes).unwrap();
    let (schema, batches) = dec.finish().unwrap();
    assert_eq!(batches.len(), 2);
    assert_eq!(*schema.field(1).data_type(), DataType::Decimal128(38, 4));
    let b0 = batches[0]
        .column(1)
        .as_any()
        .downcast_ref::<Decimal128Array>()
        .unwrap();
    let b1 = batches[1]
        .column(1)
        .as_any()
        .downcast_ref::<Decimal128Array>()
        .unwrap();
    assert_eq!(b0.value(0), 15_000);
    assert!(b0.is_null(1));
    assert_eq!(b1.value(0), 22_500);

    // Decimal128 rescale overflow across multi-batch scale harmonization
    let mut ovf_bytes = BytesMut::new();
    ovf_bytes.put_slice(b"PGCOPY\n\xff\r\n\0");
    ovf_bytes.put_i32(0);
    ovf_bytes.put_i32(0);
    for (id, num_str) in [
        (1i32, "999999999999999999999999999999999999.99"),
        (2i32, "0.000001"),
    ] {
        ovf_bytes.put_i16(2);
        ovf_bytes.put_i32(4);
        ovf_bytes.put_i32(id);
        let mut cell = BytesMut::new();
        encode_value(&Value::Numeric(num_str.parse().unwrap()), &mut cell).unwrap();
        ovf_bytes.put_i32(cell.len() as i32);
        ovf_bytes.put_slice(&cell);
    }
    ovf_bytes.put_i16(-1);
    let mut ovf_dec = IncrementalCopyDecoder::new(cols, 1);
    ovf_dec.push(&ovf_bytes).unwrap();
    assert!(ovf_dec.finish().is_err());

    let bad_schema = Arc::new(Schema::new(vec![Field::new("x", DataType::Int32, false)]));
    let bad_batch =
        RecordBatch::try_new(bad_schema, vec![Arc::new(Int32Array::from(vec![1]))]).unwrap();
    let mut out = BytesMut::new();
    assert!(encode_batch_copy_binary(&bad_batch, &[PgType::Bool], &mut out).is_err());
    assert!(arrow_cell_to_value(&Int32Array::from(vec![1]), 0, &PgType::Date).is_err());
    assert!(arrow_cell_to_value(&Int32Array::from(vec![1]), 0, &PgType::Time).is_err());
    assert!(arrow_cell_to_value(&Int32Array::from(vec![1]), 0, &PgType::Uuid).is_err());
    assert!(arrow_cell_to_value(&Int32Array::from(vec![1]), 0, &PgType::Text).is_err());
    assert!(arrow_cell_to_value(&Int32Array::from(vec![1]), 0, &PgType::Bytea).is_err());
    assert!(arrow_cell_to_value(&Int32Array::from(vec![1]), 0, &PgType::Float4).is_err());
    assert!(arrow_cell_to_value(&Int32Array::from(vec![1]), 0, &PgType::Timestamp).is_err());
    assert!(arrow_cell_to_value(&LargeStringArray::from(vec!["x"]), 0, &PgType::Int8).is_err());

    let tz_schema = Arc::new(Schema::new(vec![
        Field::new(
            "tz",
            DataType::Timestamp(TimeUnit::Nanosecond, Some("UTC".into())),
            true,
        ),
        Field::new("tm", DataType::Time32(TimeUnit::Second), true),
    ]));
    let tz_batch = RecordBatch::try_new(
        tz_schema,
        vec![
            Arc::new(TimestampNanosecondArray::from(vec![Some(0i64)]).with_timezone("UTC")),
            Arc::new(Time32SecondArray::from(vec![Some(3661i32)])),
        ],
    )
    .unwrap();
    out.clear();
    encode_batch_copy_text(&tz_batch, &[PgType::Timestamptz, PgType::Time], &mut out).unwrap();
    let txt = std::str::from_utf8(&out).unwrap();
    assert!(txt.contains("+00") && txt.contains("01:01:01.000000"));
}

#[test]
fn json_client_formats_naive_timestamp_bc_and_extreme_dates_and_config_builders() {
    let res = wire_query_result(
        vec![
            col_meta("ts", oid::TIMESTAMP),
            col_meta("tz", oid::TIMESTAMPTZ),
            col_meta("bc", oid::DATE),
            col_meta("far", oid::DATE),
            col_meta("inf", oid::DATE),
            col_meta("ninf", oid::TIMESTAMP),
            col_meta("f", oid::FLOAT8),
            col_meta("f4", oid::FLOAT4),
            col_meta("nan", oid::FLOAT8),
            col_meta("i2", oid::INT2),
            col_meta("i4", oid::INT4),
            col_meta("i8", oid::INT8),
            col_meta("b", oid::BOOL),
            col_meta("n", oid::TEXT),
            col_meta("tm", oid::TIME),
            col_meta("iv", oid::INTERVAL),
            col_meta("ip", oid::INET),
            col_meta("u", oid::UUID),
            col_meta("arr", oid::INT4_ARRAY),
            col_meta("oid_c", 26),
            col_meta("tsa", oid::TIMESTAMP_ARRAY),
        ],
        vec![
            Value::TimestampMicros(0),
            Value::TimestamptzMicros(0),
            Value::DateDays(-730_485),
            Value::DateDays(206_920_000),
            Value::DateDays(i32::MAX),
            Value::TimestampMicros(i64::MIN),
            Value::Float8(3.5),
            Value::Float4(1.25),
            Value::Float8(f64::NAN),
            Value::Int2(2),
            Value::Int4(4),
            Value::Int8(8),
            Value::Bool(true),
            Value::Null,
            Value::TimeMicros(3_661_000_000),
            Value::Interval {
                months: 2,
                days: 3,
                micros: 1_000_000,
            },
            Value::Inet {
                family: 2,
                bits: 24,
                addr: vec![10, 0, 0, 1],
            },
            Value::Uuid(uuid::Uuid::nil()),
            Value::Array(PgType::Int4, vec![Value::Int4(1), Value::Null]),
            Value::Int4(777),
            Value::Array(PgType::Timestamp, vec![Value::TimestampMicros(0)]),
        ],
    );
    let json = String::from_utf8(query_result_to_json_array(&res).unwrap()).unwrap();
    assert!(json.contains("\"ts\":\"2000-01-01T00:00:00\""));
    assert!(json.contains("\"tz\":\"2000-01-01T00:00:00Z\""));
    assert!(json.contains("\"bc\":\"0001-01-01 BC\""));
    assert!(json.contains("\"far\":\"568527-09-20\""));
    assert!(json.contains("\"inf\":\"infinity\""));
    assert!(json.contains("\"ninf\":\"-infinity\""));
    assert!(json.contains("\"nan\":null"));
    let obj = String::from_utf8(query_result_to_json_object(&res).unwrap()).unwrap();
    assert!(obj.starts_with('{') && obj.contains("\"i8\":8") && obj.contains("\"oid_c\":777"));

    // Malformed fixed-width cell triggers fixed_slice error path
    let bad_res = wire_query_result(vec![col_meta("x", oid::INT4)], vec![Value::Bool(true)]);
    assert!(query_result_to_json_array(&bad_res).is_err());

    let cfg = PgConfig::from_dsn("postgres://u:p@127.0.0.1:5432/db", None)
        .unwrap()
        .with_password("secret".into())
        .with_password_provider(None)
        .with_prepare_threshold(0)
        .with_prepare_threshold(3)
        .with_application_name(Some("dorm".into()))
        .with_application_name(None)
        .with_pool_mode(PoolMode::Transaction)
        .with_prepared_statements(false)
        .with_connect_timeout(Some(Duration::from_secs(5)))
        .with_acquire_timeout(Some(Duration::from_secs(10)))
        .with_max_waiting(Some(4))
        .with_max_queries(Some(100))
        .with_max_lifetime(Some(Duration::from_secs(60)))
        .with_idle_timeout(Some(Duration::from_secs(30)))
        .with_test_before_acquire(true);
    let dbg = format!("{cfg:?}");
    assert!(dbg.contains("<redacted>") && !dbg.contains("secret"));
    assert_eq!(cfg.primary_addr(), "127.0.0.1:5432");
    assert_eq!(cfg.pool_mode, PoolMode::Transaction);
    assert!(!cfg.prepared_statements);
    assert_eq!(cfg.max_waiting, Some(4));
    assert_eq!(cfg.max_queries, Some(100));
    assert!(cfg.test_before_acquire);
}
