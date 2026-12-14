//! Allocation-bound and loopback fault-injection tests for PostgreSQL binary decoders.
#![allow(clippy::unwrap_used, clippy::too_many_lines)]

use std::future::Future;

use pgdorm_compiler::compile_raw;
use pgdorm_ir::types::oid;
use pgdorm_ir::{PgType, Value};
use pgdorm_wire::codec::decode_value;
use pgdorm_wire::{FlushHooks, PgConfig, PgConn, WireError};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};

fn block_on<F: Future>(f: F) -> F::Output {
    tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap()
        .block_on(f)
}

fn put_msg(buf: &mut Vec<u8>, tag: u8, payload: &[u8]) {
    buf.push(tag);
    buf.extend_from_slice(&((payload.len() + 4) as i32).to_be_bytes());
    buf.extend_from_slice(payload);
}

async fn read_startup(stream: &mut TcpStream) {
    loop {
        let mut len_buf = [0u8; 4];
        stream.read_exact(&mut len_buf).await.unwrap();
        let len = i32::from_be_bytes(len_buf) as usize;
        let mut body = vec![0u8; len - 4];
        stream.read_exact(&mut body).await.unwrap();
        if body == 80_877_103i32.to_be_bytes() {
            stream.write_all(b"N").await.unwrap();
            continue;
        }
        return;
    }
}

async fn read_until_sync(stream: &mut TcpStream) {
    loop {
        let mut hdr = [0u8; 5];
        if stream.read_exact(&mut hdr).await.is_err() {
            break;
        }
        let len = i32::from_be_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
        let mut body = vec![0u8; len - 4];
        stream.read_exact(&mut body).await.unwrap();
        if hdr[0] == b'S' || hdr[0] == b'Q' {
            break;
        }
    }
}

async fn write_handshake(stream: &mut TcpStream) {
    let mut out = Vec::new();
    put_msg(&mut out, b'R', &0i32.to_be_bytes());
    let param = b"server_version\x0018.1\x00";
    put_msg(&mut out, b'S', param);
    let mut key = Vec::with_capacity(8);
    key.extend_from_slice(&4242i32.to_be_bytes());
    key.extend_from_slice(&9999i32.to_be_bytes());
    put_msg(&mut out, b'K', &key);
    put_msg(&mut out, b'Z', b"I");
    stream.write_all(&out).await.unwrap();
}

fn single_col_response(col_oid: u32, cell_bytes: &[u8]) -> Vec<u8> {
    let mut resp = Vec::new();
    put_msg(&mut resp, b'1', &[]);
    put_msg(&mut resp, b't', &0i16.to_be_bytes());

    let mut rd = Vec::new();
    rd.extend_from_slice(&1i16.to_be_bytes());
    rd.extend_from_slice(b"v\0");
    rd.extend_from_slice(&0i32.to_be_bytes());
    rd.extend_from_slice(&0i16.to_be_bytes());
    rd.extend_from_slice(&(col_oid as i32).to_be_bytes());
    rd.extend_from_slice(&(-1i16).to_be_bytes());
    rd.extend_from_slice(&(-1i32).to_be_bytes());
    rd.extend_from_slice(&1i16.to_be_bytes()); // binary format
    put_msg(&mut resp, b'T', &rd);

    put_msg(&mut resp, b'2', &[]);

    let mut dr = Vec::new();
    dr.extend_from_slice(&1i16.to_be_bytes());
    dr.extend_from_slice(&(cell_bytes.len() as i32).to_be_bytes());
    dr.extend_from_slice(cell_bytes);
    put_msg(&mut resp, b'D', &dr);

    put_msg(&mut resp, b'C', b"SELECT 1\0");
    put_msg(&mut resp, b'3', &[]);
    put_msg(&mut resp, b'Z', b"I");
    resp
}

fn inflated_array_header(elem_oid: u32, dims: &[i32]) -> Vec<u8> {
    let mut buf = Vec::new();
    buf.extend_from_slice(&(dims.len() as i32).to_be_bytes());
    buf.extend_from_slice(&0i32.to_be_bytes());
    buf.extend_from_slice(&elem_oid.to_be_bytes());
    for &d in dims {
        buf.extend_from_slice(&d.to_be_bytes());
        buf.extend_from_slice(&1i32.to_be_bytes());
    }
    buf
}

#[test]
fn array_decoder_bounds_ndim_and_element_counts() {
    // 1D array claiming i32::MAX elements in a 20-byte payload.
    let bad_arr = inflated_array_header(oid::INT4, &[i32::MAX]);
    let err = decode_value(&bad_arr, oid::INT4_ARRAY).unwrap_err();
    assert!(matches!(err, WireError::Codec(ref m) if m.contains("exceeds remaining")));

    // 2D array claiming i32::MAX x 1 elements in a 28-byte payload.
    let bad_arr_2d = inflated_array_header(oid::INT4, &[i32::MAX, 1]);
    let err_2d = decode_value(&bad_arr_2d, oid::INT4_ARRAY).unwrap_err();
    assert!(matches!(err_2d, WireError::Codec(ref m) if m.contains("exceeds remaining")));

    // 2D array with [i32::MAX, 0] must return empty without allocating i32::MAX outer Vec.
    let zero_arr_2d = inflated_array_header(oid::INT4, &[i32::MAX, 0]);
    assert_eq!(
        decode_value(&zero_arr_2d, oid::INT4_ARRAY).unwrap(),
        Value::Array(PgType::Int4, Vec::new())
    );

    // Array with ndim exceeding PostgreSQL MAXDIM (6), including hostile 10_000-dim [1; 10_000].
    let mut bad_ndim = Vec::new();
    bad_ndim.extend_from_slice(&i32::MAX.to_be_bytes());
    bad_ndim.extend_from_slice(&0i32.to_be_bytes());
    bad_ndim.extend_from_slice(&oid::INT4.to_be_bytes());
    assert!(matches!(
        decode_value(&bad_ndim, oid::INT4_ARRAY).unwrap_err(),
        WireError::Codec(ref m) if m.contains("MAXDIM")
    ));

    for ndim in [7usize, 10_000usize] {
        let mut deep = inflated_array_header(oid::INT4, &vec![1; ndim]);
        deep.extend_from_slice(&4i32.to_be_bytes());
        deep.extend_from_slice(&1i32.to_be_bytes());
        assert!(matches!(
            decode_value(&deep, oid::INT4_ARRAY).unwrap_err(),
            WireError::Codec(ref m) if m.contains("MAXDIM")
        ));
    }

    // Array element with huge length exceeding payload (checked_add guard).
    let mut bad_elen = inflated_array_header(oid::TEXT, &[1]);
    bad_elen.extend_from_slice(&i32::MAX.to_be_bytes());
    assert!(matches!(
        decode_value(&bad_elen, oid::TEXT_ARRAY).unwrap_err(),
        WireError::Codec(ref m) if m.contains("truncated")
    ));
}

#[test]
fn record_and_tsvector_decoders_bound_counts() {
    // Composite RECORD claiming i32::MAX fields in a 4-byte payload.
    let bad_rec = i32::MAX.to_be_bytes();
    let rec_err = decode_value(&bad_rec, oid::RECORD).unwrap_err();
    assert!(matches!(rec_err, WireError::Codec(ref m) if m.contains("exceeds remaining")));

    // Composite RECORD with 1 field whose declared length overflows remaining slice.
    let mut bad_rec_len = Vec::new();
    bad_rec_len.extend_from_slice(&1i32.to_be_bytes());
    bad_rec_len.extend_from_slice(&oid::TEXT.to_be_bytes());
    bad_rec_len.extend_from_slice(&i32::MAX.to_be_bytes());
    assert!(matches!(
        decode_value(&bad_rec_len, oid::RECORD).unwrap_err(),
        WireError::Codec(ref m) if m.contains("truncated")
    ));

    // TSVECTOR claiming u32::MAX lexemes in a 4-byte payload.
    let bad_ts = u32::MAX.to_be_bytes();
    let ts_err = decode_value(&bad_ts, oid::TSVECTOR).unwrap_err();
    assert!(matches!(ts_err, WireError::Codec(ref m) if m.contains("exceeds remaining")));
}

#[test]
fn loopback_fault_injection_rejects_malformed_array_and_record_frames() {
    block_on(async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let bad_arr = inflated_array_header(oid::INT4, &[i32::MAX]);
        let bad_rec = i32::MAX.to_be_bytes().to_vec();
        let bad_ts = u32::MAX.to_be_bytes().to_vec();

        let srv = tokio::spawn(async move {
            let (mut s, _) = listener.accept().await.unwrap();
            read_startup(&mut s).await;
            write_handshake(&mut s).await;

            for (col_oid, payload) in [
                (oid::INT4_ARRAY, bad_arr),
                (oid::RECORD, bad_rec),
                (oid::TSVECTOR, bad_ts),
            ] {
                read_until_sync(&mut s).await;
                let resp = single_col_response(col_oid, &payload);
                s.write_all(&resp).await.unwrap();
            }
        });

        let cfg =
            PgConfig::from_dsn(&format!("postgresql://u:p@127.0.0.1:{port}/db"), None).unwrap();
        let mut conn = PgConn::connect(&cfg).await.unwrap();

        for sql in [
            "SELECT ARRAY[1]::int4[]",
            "SELECT ROW(1)",
            "SELECT to_tsvector('a')",
        ] {
            let q = compile_raw(sql.to_string(), vec![], vec![], true);
            let res = conn
                .query_compiled(&q, &FlushHooks::default())
                .await
                .unwrap();
            assert_eq!(res.rows.len(), 1);
            let err = res.rows[0].decode_col(0).unwrap_err();
            assert!(
                matches!(err, WireError::Codec(ref m) if m.contains("exceeds remaining")),
                "expected WireError::Codec bounds error for {sql}, got {err:?}"
            );
        }
        assert!(conn.is_idle());
        srv.await.unwrap();
    });
}
