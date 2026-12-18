#![allow(
    clippy::unwrap_used,
    clippy::too_many_lines,
    clippy::cognitive_complexity
)]

use std::time::Duration;

use bytes::{BufMut, BytesMut};
use pgdorm_compiler::compile_raw;
use pgdorm_ir::types::oid;
use pgdorm_ir::{PgRange, PgType, RangeSubType, Value};
use pgdorm_wire::codec::{decode_value, encode_value, is_binary_supported_oid};
use pgdorm_wire::{
    query_result_to_json_array, query_result_to_json_object, ColumnMeta, FlushHooks, PgConfig,
    PgConn, PoolMode, QueryResult,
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

#[test]
fn oid8_xid8_pg_lsn_and_tid_binary_array_and_json_roundtrip() {
    use pgdorm_wire::codec::is_binary_supported_oid;

    for supported in [
        oid::OID8,
        oid::OID8_ARRAY,
        oid::XID8,
        oid::XID8_ARRAY,
        oid::PG_LSN,
        oid::PG_LSN_ARRAY,
        oid::TID,
        oid::TID_ARRAY,
    ] {
        assert!(is_binary_supported_oid(supported), "OID {supported}");
    }

    let scalar_cases = [
        (oid::OID8, Value::Oid8(0)),
        (oid::OID8, Value::Oid8(i64::MAX as u64 + 1)),
        (oid::OID8, Value::Oid8(u64::MAX)),
        (oid::XID8, Value::Xid8(3)),
        (oid::XID8, Value::Xid8(u64::MAX)),
        (oid::PG_LSN, Value::PgLsn(0)),
        (oid::PG_LSN, Value::PgLsn(0x0000_0016_016B_3748)),
        (oid::PG_LSN, Value::PgLsn(u64::MAX)),
        (oid::TID, Value::Tid(0, 1)),
        (oid::TID, Value::Tid(u32::MAX, u16::MAX)),
    ];
    let mut buf = BytesMut::new();
    for (pg_oid, val) in &scalar_cases {
        buf.clear();
        encode_value(val, &mut buf).unwrap();
        let expected_len = if *pg_oid == oid::TID { 6 } else { 8 };
        assert_eq!(buf.len(), expected_len);
        assert_eq!(decode_value(&buf, *pg_oid).unwrap(), *val);
    }

    // Truncated / overlong binary payloads fail cleanly with Codec error
    for bad_oid in [oid::OID8, oid::XID8, oid::PG_LSN] {
        assert!(decode_value(&[0u8; 7], bad_oid).is_err());
        assert!(decode_value(&[0u8; 9], bad_oid).is_err());
    }
    assert!(decode_value(&[0u8; 5], oid::TID).is_err());
    assert!(decode_value(&[0u8; 7], oid::TID).is_err());

    // Array roundtrips (including NULL elements)
    let array_cases = [
        (
            oid::OID8_ARRAY,
            Value::Array(
                PgType::Oid8,
                vec![Value::Oid8(1), Value::Null, Value::Oid8(u64::MAX)],
            ),
        ),
        (
            oid::XID8_ARRAY,
            Value::Array(PgType::Xid8, vec![Value::Xid8(42), Value::Xid8(u64::MAX)]),
        ),
        (
            oid::PG_LSN_ARRAY,
            Value::Array(
                PgType::PgLsn,
                vec![Value::PgLsn(0), Value::PgLsn(0x16B3748)],
            ),
        ),
        (
            oid::TID_ARRAY,
            Value::Array(PgType::Tid, vec![Value::Tid(0, 1), Value::Tid(10, 2)]),
        ),
    ];
    for (arr_oid, val) in &array_cases {
        buf.clear();
        encode_value(val, &mut buf).unwrap();
        assert_eq!(decode_value(&buf, *arr_oid).unwrap(), *val);
    }

    // JSON client formatting (both raw scalar fast path and Value array path)
    let res = wire_query_result(
        vec![
            col_meta("o", oid::OID8),
            col_meta("x", oid::XID8),
            col_meta("l", oid::PG_LSN),
            col_meta("t", oid::TID),
            col_meta("oa", oid::OID8_ARRAY),
            col_meta("la", oid::PG_LSN_ARRAY),
            col_meta("ta", oid::TID_ARRAY),
        ],
        vec![
            Value::Oid8(u64::MAX),
            Value::Xid8(9_999_999_999_999),
            Value::PgLsn(0x0000_0016_016B_3748),
            Value::Tid(12, 3),
            Value::Array(PgType::Oid8, vec![Value::Oid8(u64::MAX)]),
            Value::Array(PgType::PgLsn, vec![Value::PgLsn(0x16B3748)]),
            Value::Array(PgType::Tid, vec![Value::Tid(0, 1)]),
        ],
    );
    let obj = String::from_utf8(query_result_to_json_object(&res).unwrap()).unwrap();
    assert!(obj.contains("\"o\":18446744073709551615"), "{obj}");
    assert!(obj.contains("\"x\":9999999999999"), "{obj}");
    assert!(obj.contains("\"l\":\"16/16B3748\""), "{obj}");
    assert!(obj.contains("\"t\":\"(12,3)\""), "{obj}");
    assert!(obj.contains("\"oa\":[18446744073709551615]"), "{obj}");
    assert!(obj.contains("\"la\":[\"0/16B3748\"]"), "{obj}");
    assert!(obj.contains("\"ta\":[\"(0,1)\"]"), "{obj}");
}
