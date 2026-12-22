//! Exhaustive 4-encoder `PgType`/`Value` invariant matrix across:
//! 1. `pgdorm_wire::codec` (binary/text parameter encode & decode)
//! 2. `pgdorm_wire::json` (zero-hydration wire-to-JSON serializer)
//! 3. `pgdorm_wire::copy::text` (`COPY ... FROM STDIN WITH (FORMAT text)` cell formatter)
//! 4. `pgdorm_compiler::ddl_expr` (inline DDL SQL literal emitter)

use std::collections::HashSet;
use std::error::Error;
use std::sync::Arc;

use bytes::{BufMut, BytesMut};
use pgdorm_compiler::{compile_ddl_expr, Expr};
use pgdorm_ir::types::oid;
use pgdorm_ir::{IrError, PgNumeric, PgRange, PgType, RangeSubType, Value};
use pgdorm_wire::codec::{decode_value, encode_value, is_binary_supported_oid};
use pgdorm_wire::{
    query_result_to_json_object, ColumnMeta, CopyInSpec, FlushHooks, PgConfig, PgConn, PgRow,
    QueryResult, WireError,
};
use postgres_protocol::message::backend::Message;
use postgres_protocol::IsNull;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;
use uuid::Uuid;

type TestResult<T = ()> = Result<T, Box<dyn Error>>;

macro_rules! exhaustive_match {
    ($v:expr; $($p:pat),+ $(,)?) => {
        match $v { $($p => {})+ }
    };
}

/// Compile-time exhaustiveness guard: adding any variant to `PgType`, `Value`, or `RangeSubType`
/// fails compilation here until it is added to the 4-encoder matrix and variant count below.
fn assert_exhaustive_variants(ty: &PgType, val: &Value, sub: RangeSubType) {
    use PgType as T;
    use RangeSubType as R;
    use Value as V;
    exhaustive_match!(ty;
        T::Bool, T::Int2, T::Int4, T::Int8, T::Float4, T::Float8, T::Text, T::Varchar(_),
        T::Bytea, T::Uuid, T::Date, T::Time, T::Timestamp, T::Timestamptz, T::Interval,
        T::Numeric { .. }, T::Json, T::Jsonb, T::Jsonpath, T::Tsvector, T::Tsquery, T::Regconfig,
        T::Inet, T::Cidr, T::Xid, T::Oid8, T::Xid8, T::PgLsn, T::Tid, T::Record, T::Range(_),
        T::Array(_), T::Custom(_), T::Unknown
    );
    exhaustive_match!(val;
        V::Null, V::Bool(_), V::Int2(_), V::Int4(_), V::Int8(_), V::Float4(_), V::Float8(_),
        V::Text(_), V::Bytea(_), V::Uuid(_), V::DateDays(_), V::TimeMicros(_),
        V::TimestampMicros(_), V::TimestamptzMicros(_), V::Interval { .. }, V::Numeric(_),
        V::Json(_), V::Jsonb(_), V::Inet { .. }, V::Cidr { .. }, V::Range(_, _), V::Array(_, _),
        V::Xid(_), V::Oid8(_), V::Xid8(_), V::PgLsn(_), V::Tid(_, _), V::Record(_)
    );
    exhaustive_match!(sub; R::Int4, R::Int8, R::Numeric, R::Timestamp, R::Timestamptz, R::Date);
}

enum CodecCheck {
    Null,
    Roundtrip(u32),
    CustomArrayTextOid,
    TextArrayLiteral(&'static str),
    EncodeOnlyText,
}

struct MatrixCase {
    label: &'static str,
    pg_type: PgType,
    value: Value,
    codec: CodecCheck,
    json_oid_fmt: (u32, i16),
    json: &'static str,
    copy: &'static str,
    ddl: Option<&'static str>,
}

macro_rules! mcase {
    ($l:expr, $t:expr, $v:expr, bin $o:expr => $j:expr, $c:expr, $d:expr) => {
        mcase!($l, $t, $v, CodecCheck::Roundtrip($o), ($o, 1) => $j, $c, $d)
    };
    ($l:expr, $t:expr, $v:expr, $k:expr, $jf:expr => $j:expr, $c:expr, err_ddl) => {
        MatrixCase { label: $l, pg_type: $t, value: $v, codec: $k, json_oid_fmt: $jf, json: $j, copy: $c, ddl: None }
    };
    ($l:expr, $t:expr, $v:expr, $k:expr, $jf:expr => $j:expr, $c:expr, $d:expr) => {
        MatrixCase { label: $l, pg_type: $t, value: $v, codec: $k, json_oid_fmt: $jf, json: $j, copy: $c, ddl: Some($d) }
    };
}

fn value_eq(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Value::Float4(x), Value::Float4(y)) => {
            x.to_bits() == y.to_bits() || (x.is_nan() && y.is_nan())
        }
        (Value::Float8(x), Value::Float8(y)) => {
            x.to_bits() == y.to_bits() || (x.is_nan() && y.is_nan())
        }
        (Value::Array(ta, xa), Value::Array(tb, xb)) => {
            ta == tb && xa.len() == xb.len() && xa.iter().zip(xb).all(|(l, r)| value_eq(l, r))
        }
        _ => a == b,
    }
}

fn scalar_and_temporal_cases() -> TestResult<Vec<MatrixCase>> {
    let big: PgNumeric = "-123456789012345678901234567890.0005".parse()?;
    let num = PgType::Numeric {
        precision: None,
        scale: None,
    };
    let num_ps = PgType::Numeric {
        precision: Some(10),
        scale: Some(2),
    };
    let v6 = std::net::Ipv6Addr::new(0x2001, 0x0db8, 0, 0, 0, 0, 0, 0)
        .octets()
        .to_vec();
    let iv = |months, days, micros| Value::Interval {
        micros,
        days,
        months,
    };
    Ok(vec![
        mcase!("null", PgType::Text, Value::Null, CodecCheck::Null, (oid::TEXT, 1) => "null", "\\N", "NULL"),
        mcase!("bool", PgType::Bool, Value::Bool(true), bin oid::BOOL => "true", "t", "TRUE"),
        mcase!("int2", PgType::Int2, Value::Int2(-42), bin oid::INT2 => "-42", "-42", "-42"),
        mcase!("int4", PgType::Int4, Value::Int4(1024), bin oid::INT4 => "1024", "1024", "1024"),
        mcase!("int8", PgType::Int8, Value::Int8(9_000_000_000), bin oid::INT8 => "9000000000", "9000000000", "9000000000"),
        mcase!("f4_nan", PgType::Float4, Value::Float4(f32::NAN), bin oid::FLOAT4 => "null", "NaN", "'NaN'::real"),
        mcase!("f8_pinf", PgType::Float8, Value::Float8(f64::INFINITY), bin oid::FLOAT8 => "null", "Infinity", "'Infinity'::double precision"),
        mcase!("f8_ninf", PgType::Float8, Value::Float8(f64::NEG_INFINITY), bin oid::FLOAT8 => "null", "-Infinity", "'-Infinity'::double precision"),
        mcase!("text", PgType::Text, Value::Text("a'b\\c\td".into()), bin oid::TEXT => "\"a'b\\\\c\\td\"", "a'b\\\\c\\td", "'a''b\\c\td'"),
        mcase!("varchar", PgType::Varchar(32), Value::Text("dorm".into()), bin oid::VARCHAR => "\"dorm\"", "dorm", "'dorm'"),
        mcase!("bytea", PgType::Bytea, Value::Bytea(vec![0xde, 0xad, 0xbe]), bin oid::BYTEA => "\"3q2+\"", "\\\\xdeadbe", "'\\xdeadbe'::bytea"),
        mcase!("uuid", PgType::Uuid, Value::Uuid(Uuid::nil()), bin oid::UUID => "\"00000000-0000-0000-0000-000000000000\"", "00000000-0000-0000-0000-000000000000", "'00000000-0000-0000-0000-000000000000'::uuid"),
        mcase!("num_big", num.clone(), Value::Numeric(big), bin oid::NUMERIC => "\"-123456789012345678901234567890.0005\"", "-123456789012345678901234567890.0005", "-123456789012345678901234567890.0005"),
        mcase!("num_pinf", num_ps, Value::Numeric(PgNumeric::PosInfinity), bin oid::NUMERIC => "\"Infinity\"", "Infinity", "'Infinity'::numeric"),
        mcase!("num_nan", num, Value::Numeric(PgNumeric::NaN), bin oid::NUMERIC => "\"NaN\"", "NaN", "'NaN'::numeric"),
        mcase!("date", PgType::Date, Value::DateDays(0), bin oid::DATE => "\"2000-01-01\"", "2000-01-01", "'2000-01-01'::date"),
        mcase!("date_bc", PgType::Date, Value::DateDays(-730_485), bin oid::DATE => "\"0001-01-01 BC\"", "0001-01-01 BC", "'0001-01-01 BC'::date"),
        mcase!("date_pinf", PgType::Date, Value::DateDays(i32::MAX), bin oid::DATE => "\"infinity\"", "infinity", "'infinity'::date"),
        mcase!("date_ninf", PgType::Date, Value::DateDays(i32::MIN), bin oid::DATE => "\"-infinity\"", "-infinity", "'-infinity'::date"),
        mcase!("time", PgType::Time, Value::TimeMicros(3_661_000_005), bin oid::TIME => "\"01:01:01.000005\"", "01:01:01.000005", "'01:01:01.000005'::time"),
        mcase!("time_24h", PgType::Time, Value::TimeMicros(86_400_000_000), bin oid::TIME => "\"24:00:00.000000\"", "24:00:00.000000", "'24:00:00'::time"),
        mcase!("ts_bc", PgType::Timestamp, Value::TimestampMicros(-730_485_i64 * 86_400_000_000), bin oid::TIMESTAMP => "\"0001-01-01T00:00:00 BC\"", "0001-01-01T00:00:00 BC", "'0001-01-01 00:00:00 BC'::timestamp"),
        mcase!("tstz_bc", PgType::Timestamptz, Value::TimestamptzMicros(-730_485_i64 * 86_400_000_000), bin oid::TIMESTAMPTZ => "\"0001-01-01T00:00:00Z BC\"", "0001-01-01T00:00:00Z BC", "'0001-01-01 00:00:00+00 BC'::timestamptz"),
        mcase!("ts_pinf", PgType::Timestamp, Value::TimestampMicros(i64::MAX), bin oid::TIMESTAMP => "\"infinity\"", "infinity", "'infinity'::timestamp"),
        mcase!("tstz_ninf", PgType::Timestamptz, Value::TimestamptzMicros(i64::MIN), bin oid::TIMESTAMPTZ => "\"-infinity\"", "-infinity", "'-infinity'::timestamptz"),
        mcase!("iv_fin", PgType::Interval, iv(1, 2, 500), bin oid::INTERVAL => "{\"months\":1,\"days\":2,\"microseconds\":500}", "1 mons 2 days 500 us", "'1 mon 2 day 500 us'::interval"),
        mcase!("iv_pinf", PgType::Interval, iv(i32::MAX, i32::MAX, i64::MAX), bin oid::INTERVAL => "\"infinity\"", "infinity", "'infinity'::interval"),
        mcase!("iv_ninf", PgType::Interval, iv(i32::MIN, i32::MIN, i64::MIN), bin oid::INTERVAL => "\"-infinity\"", "-infinity", "'-infinity'::interval"),
        mcase!("json", PgType::Json, Value::Json("{\"k\":1}".into()), bin oid::JSON => "{\"k\":1}", "{\"k\":1}", "'{\"k\":1}'::json"),
        mcase!("jsonb", PgType::Jsonb, Value::Jsonb("{\"ok\":true}".into()), bin oid::JSONB => "{\"ok\":true}", "{\"ok\":true}", "'{\"ok\":true}'::jsonb"),
        mcase!("inet_v4", PgType::Inet, Value::Inet { family: 2, bits: 32, addr: vec![10, 0, 0, 1] }, bin oid::INET => "\"10.0.0.1\"", "10.0.0.1", "'10.0.0.1/32'::inet"),
        mcase!("cidr_v6", PgType::Cidr, Value::Cidr { family: 3, bits: 48, addr: v6 }, bin oid::CIDR => "\"2001:db8::/48\"", "2001:db8::/48", "'2001:db8::/48'::cidr"),
        mcase!("xid", PgType::Xid, Value::Xid(3_000_000_000), bin oid::XID => "3000000000", "3000000000", "'3000000000'::xid"),
        mcase!("oid8", PgType::Oid8, Value::Oid8(u64::MAX), bin oid::OID8 => "18446744073709551615", "18446744073709551615", "'18446744073709551615'::oid8"),
        mcase!("xid8", PgType::Xid8, Value::Xid8(u64::MAX), bin oid::XID8 => "18446744073709551615", "18446744073709551615", "'18446744073709551615'::xid8"),
        mcase!("pg_lsn", PgType::PgLsn, Value::PgLsn(0x0000_0016_016B_3748), bin oid::PG_LSN => "\"16/16B3748\"", "16/16B3748", "'16/16B3748'::pg_lsn"),
        mcase!("tid", PgType::Tid, Value::Tid(12, 3), bin oid::TID => "\"(12,3)\"", "(12,3)", "'(12,3)'::tid"),
    ])
}

fn range_custom_and_array_cases() -> TestResult<Vec<MatrixCase>> {
    let mk_rng = |sub, lo: Option<Value>, hi: Option<Value>, li, ui| {
        let empty = lo.is_none() && hi.is_none();
        Value::Range(
            sub,
            PgRange {
                empty,
                lower: lo.map(Box::new),
                upper: hi.map(Box::new),
                lower_inc: li,
                upper_inc: ui,
            },
        )
    };
    let (pt, bx) = (PgType::Custom("point".into()), PgType::Custom("box".into()));
    let arr_2d = Value::Array(
        PgType::Array(Box::new(PgType::Int4)),
        vec![
            Value::Array(PgType::Int4, vec![Value::Int4(1), Value::Null]),
            Value::Array(PgType::Int4, vec![Value::Int4(2), Value::Int4(3)]),
        ],
    );
    let arr_pt = Value::Array(pt.clone(), vec![Value::Text("(1,2)".into()), Value::Null]);
    let arr_bx = Value::Array(
        bx.clone(),
        vec![
            Value::Text("((1,1),(0,0))".into()),
            Value::Text("((2,2),(1,1))".into()),
        ],
    );
    let arr_unk = Value::Array(PgType::Unknown, vec![Value::Text("a".into()), Value::Null]);
    Ok(vec![
        mcase!("rng_i4", PgType::Range(RangeSubType::Int4), mk_rng(RangeSubType::Int4, Some(Value::Int4(1)), Some(Value::Int4(5)), true, false), bin oid::INT4RANGE => "{\"lower\":1,\"upper\":5,\"lower_inc\":true,\"upper_inc\":false,\"empty\":false}", "[\"1\",\"5\")", "'[1,5)'::int4range"),
        mcase!("rng_i8_empty", PgType::Range(RangeSubType::Int8), mk_rng(RangeSubType::Int8, None, None, false, false), bin oid::INT8RANGE => "{\"lower\":null,\"upper\":null,\"lower_inc\":false,\"upper_inc\":false,\"empty\":true}", "empty", "'empty'::int8range"),
        mcase!("rng_num", PgType::Range(RangeSubType::Numeric), mk_rng(RangeSubType::Numeric, Some(Value::Numeric("1.5".parse()?)), Some(Value::Numeric(PgNumeric::PosInfinity)), true, true), bin oid::NUMRANGE => "{\"lower\":\"1.5\",\"upper\":\"Infinity\",\"lower_inc\":true,\"upper_inc\":true,\"empty\":false}", "[\"1.5\",\"Infinity\"]", "'[1.5,Infinity]'::numrange"),
        mcase!("rng_ts", PgType::Range(RangeSubType::Timestamp), mk_rng(RangeSubType::Timestamp, Some(Value::TimestampMicros(0)), None, true, false), bin oid::TSRANGE => "{\"lower\":\"2000-01-01T00:00:00\",\"upper\":null,\"lower_inc\":true,\"upper_inc\":false,\"empty\":false}", "[\"2000-01-01T00:00:00\",)", "'[2000-01-01 00:00:00,)'::tsrange"),
        mcase!("rng_tstz", PgType::Range(RangeSubType::Timestamptz), mk_rng(RangeSubType::Timestamptz, None, Some(Value::TimestamptzMicros(0)), false, true), bin oid::TSTZRANGE => "{\"lower\":null,\"upper\":\"2000-01-01T00:00:00Z\",\"lower_inc\":false,\"upper_inc\":true,\"empty\":false}", "(,\"2000-01-01T00:00:00Z\"]", "'(,2000-01-01 00:00:00+00]'::tstzrange"),
        mcase!("rng_date_inf", PgType::Range(RangeSubType::Date), mk_rng(RangeSubType::Date, Some(Value::DateDays(i32::MIN)), Some(Value::DateDays(i32::MAX)), true, true), bin oid::DATERANGE => "{\"lower\":\"-infinity\",\"upper\":\"infinity\",\"lower_inc\":true,\"upper_inc\":true,\"empty\":false}", "[\"-infinity\",\"infinity\"]", "'[-infinity,infinity]'::daterange"),
        mcase!("custom_point", pt.clone(), Value::Text("(1,2)".into()), CodecCheck::EncodeOnlyText, (0, 0) => "\"(1,2)\"", "(1,2)", "'(1,2)'::point"),
        mcase!("custom_box", bx.clone(), Value::Text("((1,1),(0,0))".into()), CodecCheck::EncodeOnlyText, (0, 0) => "\"((1,1),(0,0))\"", "((1,1),(0,0))", "'((1,1),(0,0))'::box"),
        mcase!("arr_point", PgType::Array(Box::new(pt)), arr_pt, CodecCheck::CustomArrayTextOid, (oid::TEXT_ARRAY, 1) => "[\"(1,2)\",null]", "{\"(1,2)\",NULL}", "ARRAY['(1,2)'::point, NULL]::point[]"),
        mcase!("arr_box", PgType::Array(Box::new(bx)), arr_bx, CodecCheck::CustomArrayTextOid, (oid::TEXT_ARRAY, 1) => "[\"((1,1),(0,0))\",\"((2,2),(1,1))\"]", "{\"((1,1),(0,0))\";\"((2,2),(1,1))\"}", "ARRAY['((1,1),(0,0))'::box, '((2,2),(1,1))'::box]::box[]"),
        mcase!("arr_2d_i4", PgType::Array(Box::new(PgType::Array(Box::new(PgType::Int4)))), arr_2d, bin oid::INT4_ARRAY => "[[1,null],[2,3]]", "{{\"1\",NULL},{\"2\",\"3\"}}", "ARRAY[ARRAY[1, NULL]::INTEGER[], ARRAY[2, 3]::INTEGER[]]::INTEGER[][]"),
        mcase!("arr_xid", PgType::Array(Box::new(PgType::Xid)), Value::Array(PgType::Xid, vec![Value::Xid(42), Value::Null, Value::Xid(3_000_000_000)]), bin oid::XID_ARRAY => "[42,null,3000000000]", "{\"42\",NULL,\"3000000000\"}", "ARRAY['42'::xid, NULL, '3000000000'::xid]::XID[]"),
        mcase!("jsonpath", PgType::Jsonpath, Value::Text("$.a".into()), CodecCheck::EncodeOnlyText, (oid::JSONPATH, 0) => "\"$.a\"", "$.a", "'$.a'"),
        mcase!("tsvector", PgType::Tsvector, Value::Text("'dorm':1".into()), CodecCheck::EncodeOnlyText, (oid::TSVECTOR, 0) => "\"'dorm':1\"", "'dorm':1", "'''dorm'':1'"),
        mcase!("tsquery", PgType::Tsquery, Value::Text("dorm & room".into()), CodecCheck::EncodeOnlyText, (oid::TSQUERY, 0) => "\"dorm & room\"", "dorm & room", "'dorm & room'"),
        mcase!("regconfig", PgType::Regconfig, Value::Text("english".into()), CodecCheck::EncodeOnlyText, (oid::REGCONFIG, 0) => "\"english\"", "english", "'english'"),
        mcase!("unknown", PgType::Unknown, Value::Text("lit".into()), CodecCheck::EncodeOnlyText, (0, 0) => "\"lit\"", "lit", "'lit'"),
        mcase!("arr_unknown", PgType::Array(Box::new(PgType::Unknown)), arr_unk, CodecCheck::TextArrayLiteral("{\"a\",NULL}"), (0, 0) => "\"{\\\"a\\\",NULL}\"", "{\"a\",NULL}", err_ddl),
    ])
}

fn json_cell(pg_oid: u32, format: i16, cell: Option<&[u8]>) -> TestResult<String> {
    let mut f = BytesMut::new();
    f.put_u8(b'D');
    f.put_i32(0);
    f.put_u16(1);
    if let Some(b) = cell {
        f.put_i32(b.len() as i32);
        f.put_slice(b);
    } else {
        f.put_i32(-1);
    }
    let body_len = (f.len() - 1) as i32;
    f[1..5].copy_from_slice(&body_len.to_be_bytes());
    let Some(Message::DataRow(body)) = Message::parse(&mut f)? else {
        return Err("expected DataRow".into());
    };
    let cols = Arc::new(vec![ColumnMeta {
        name: "v".into(),
        pg_oid,
        format,
    }]);
    let row = PgRow::from_body(Arc::clone(&cols), &body)?;
    let qr = QueryResult {
        columns: cols,
        rows: vec![row],
        rows_affected: 1,
        rolled_back: false,
    };
    Ok(String::from_utf8(query_result_to_json_object(&qr)?)?)
}

fn push_frame(out: &mut Vec<u8>, tag: u8, payload: &[u8]) {
    out.push(tag);
    out.extend_from_slice(&((payload.len() + 4) as i32).to_be_bytes());
    out.extend_from_slice(payload);
}

async fn read_frame(s: &mut tokio::net::TcpStream) -> std::io::Result<(u8, Vec<u8>)> {
    let mut h = [0u8; 5];
    s.read_exact(&mut h).await?;
    let n = (i32::from_be_bytes([h[1], h[2], h[3], h[4]]) as usize).saturating_sub(4);
    let mut body = vec![0u8; n];
    if n > 0 {
        s.read_exact(&mut body).await?;
    }
    Ok((h[0], body))
}

fn run_copy_text(values: Vec<Value>) -> TestResult<Result<Vec<String>, WireError>> {
    let rt = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?;
    rt.block_on(async move {
        let listener = TcpListener::bind("127.0.0.1:0").await?;
        let (port, n) = (listener.local_addr()?.port(), values.len());
        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await?;
            let mut lb = [0u8; 4];
            s.read_exact(&mut lb).await?;
            s.read_exact(&mut vec![0u8; i32::from_be_bytes(lb) as usize - 4])
                .await?;
            let mut hs = Vec::new();
            for (t, p) in [
                (b'R', &0i32.to_be_bytes()[..]),
                (b'S', b"server_version\x0019.0\0"),
                (b'K', &[0u8; 8][..]),
                (b'Z', b"I"),
            ] {
                push_frame(&mut hs, t, p);
            }
            s.write_all(&hs).await?;
            let _ = read_frame(&mut s).await?;
            let mut g = Vec::new();
            push_frame(&mut g, b'G', &[0, 0, 2, 0, 0, 0, 0]);
            s.write_all(&g).await?;
            let (mut raw, mut failed) = (Vec::new(), false);
            loop {
                match read_frame(&mut s).await? {
                    (b'd', b) => raw.extend_from_slice(&b),
                    (b'c', _) => break,
                    (b'f', _) => {
                        failed = true;
                        break;
                    }
                    _ => return Err(std::io::Error::other("unexpected copy frame")),
                }
            }
            let mut done = Vec::new();
            let ctag = format!("COPY {n}\0");
            if failed {
                push_frame(&mut done, b'E', b"SERROR\0C57014\0Mcopy fail\0\0");
            } else {
                push_frame(&mut done, b'C', ctag.as_bytes());
            }
            push_frame(&mut done, b'Z', b"I");
            s.write_all(&done).await?;
            Ok::<Vec<u8>, std::io::Error>(raw)
        });
        let dsn = format!("postgresql://u:p@127.0.0.1:{port}/db?sslmode=disable");
        let mut conn = PgConn::connect(&PgConfig::from_dsn(&dsn, None)?).await?;
        let spec = CopyInSpec {
            schema: None,
            table: "matrix".into(),
            columns: vec!["val".into(), "sentinel".into()],
            column_types: vec![PgType::Text, PgType::Custom("text_force".into())],
            column_arrays: vec![values, vec![Value::Text("ok".into()); n]],
        };
        assert!(!spec.uses_binary_format());
        let res = conn.copy_in(&spec, &FlushHooks::default()).await;
        let raw = String::from_utf8(srv.await??)?;
        Ok(res.map(|copied| {
            assert_eq!(copied, n as u64);
            raw.lines()
                .map(|l| l.strip_suffix("\tok").unwrap_or(l).to_owned())
                .collect()
        }))
    })
}

fn verify_case_encoders(c: &MatrixCase, copy_cell: &str) -> TestResult {
    let mut buf = BytesMut::new();
    let is_null = encode_value(&c.value, &mut buf)?;
    let lbl = c.label;
    match &c.codec {
        CodecCheck::Null => assert!(matches!(is_null, IsNull::Yes) && buf.is_empty(), "{lbl}"),
        CodecCheck::Roundtrip(o) => {
            assert!(
                matches!(is_null, IsNull::No) && is_binary_supported_oid(*o),
                "{lbl}"
            );
            let dec = decode_value(&buf, *o)?;
            assert!(value_eq(&dec, &c.value), "{lbl}: {dec:?} != {:?}", c.value);
        }
        CodecCheck::CustomArrayTextOid => {
            assert_eq!(
                u32::from_be_bytes([buf[8], buf[9], buf[10], buf[11]]),
                oid::TEXT
            );
        }
        CodecCheck::TextArrayLiteral(e) => {
            assert!(
                c.pg_type.uses_text_param_format() && std::str::from_utf8(&buf)? == *e,
                "{lbl}"
            );
        }
        CodecCheck::EncodeOnlyText => assert!(c.pg_type.uses_text_param_format(), "{lbl}"),
    }
    let cell = matches!(is_null, IsNull::No).then_some(buf.as_ref());
    let got_json = json_cell(c.json_oid_fmt.0, c.json_oid_fmt.1, cell)?;
    assert_eq!(got_json, format!("{{\"v\":{}}}", c.json), "json: {lbl}");
    assert_eq!(copy_cell, c.copy, "copy::text: {lbl}");
    let param = Expr::Param {
        value: c.value.clone(),
        pg_type: c.pg_type.clone(),
    };
    match c.ddl {
        Some(expected) => assert_eq!(compile_ddl_expr(&param)?, expected, "ddl_expr: {lbl}"),
        None => assert!(
            matches!(
                compile_ddl_expr(&param),
                Err(IrError::InvalidDdlExpression { .. })
            ),
            "ddl_expr should reject {lbl}"
        ),
    }
    Ok(())
}

#[test]
fn all_four_rust_encoders_agree_exhaustively_across_pg_types_and_values() -> TestResult {
    let mut cases = scalar_and_temporal_cases()?;
    cases.extend(range_custom_and_array_cases()?);
    let copy_cells = run_copy_text(cases.iter().map(|c| c.value.clone()).collect())??;
    assert_eq!(copy_cells.len(), cases.len());

    let (mut types, mut vals, mut rngs) = (HashSet::new(), HashSet::new(), HashSet::new());
    for (case, copy_cell) in cases.iter().zip(copy_cells.iter()) {
        assert_exhaustive_variants(&case.pg_type, &case.value, RangeSubType::Int4);
        types.insert(std::mem::discriminant(&case.pg_type));
        vals.insert(std::mem::discriminant(&case.value));
        if let PgType::Range(sub) = case.pg_type {
            rngs.insert(sub);
        }
        verify_case_encoders(case, copy_cell)?;
    }

    // Output-only Value::Record: rejected by codec encode, copy::text, and ddl_expr;
    // decoded by codec::decode_value and serialized as JSON array by wire::json.
    types.insert(std::mem::discriminant(&PgType::Record));
    let rec = Value::Record(vec![
        Value::Int4(7),
        Value::Text("dorm".into()),
        Value::Null,
    ]);
    vals.insert(std::mem::discriminant(&rec));
    let rec_param = Expr::Param {
        value: rec.clone(),
        pg_type: PgType::Record,
    };
    assert!(matches!(
        encode_value(&rec, &mut BytesMut::new()),
        Err(WireError::Codec(_))
    ));
    assert!(matches!(
        run_copy_text(vec![rec.clone()])?,
        Err(WireError::Codec(_))
    ));
    assert!(matches!(
        compile_ddl_expr(&rec_param),
        Err(IrError::InvalidDdlExpression { .. })
    ));
    let mut w = BytesMut::new();
    for x in [3i32, oid::INT4 as i32, 4, 7, oid::TEXT as i32, 4] {
        w.put_i32(x);
    }
    w.put_slice(b"dorm");
    w.put_u32(oid::TEXT);
    w.put_i32(-1);
    assert_eq!(decode_value(&w, oid::RECORD)?, rec);
    assert_eq!(
        json_cell(oid::RECORD, 1, Some(&w))?,
        "{\"v\":[7,\"dorm\",null]}"
    );
    for bad_us in [-1_000_000_i64, -1, 86_400_000_001] {
        let bad_time = Expr::Param {
            value: Value::TimeMicros(bad_us),
            pg_type: PgType::Time,
        };
        assert!(matches!(
            compile_ddl_expr(&bad_time),
            Err(IrError::InvalidDdlExpression { .. })
        ));
    }
    assert_eq!((types.len(), vals.len(), rngs.len()), (34, 28, 6));
    Ok(())
}
