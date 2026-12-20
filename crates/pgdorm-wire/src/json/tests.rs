use super::*;
use crate::codec::encode_value;
use bytes::BytesMut;
use pgdorm_ir::value::PG_EPOCH_UNIX_SECS;
use pgdorm_ir::{PgNumeric, PgType, RangeSubType};

#[test]
fn civil_date_matches_known_utc_timestamps() {
    assert_eq!(civil_from_pg_micros(0), Some((2000, 1, 1, 0, 0, 0, 0)));
    assert_eq!(
        civil_from_pg_micros(-PG_EPOCH_UNIX_SECS * 1_000_000),
        Some((1970, 1, 1, 0, 0, 0, 0))
    );
    let secs_2026_06_01 = 1_780_317_296_i64 - PG_EPOCH_UNIX_SECS;
    assert_eq!(
        civil_from_pg_micros(secs_2026_06_01 * 1_000_000 + 789_012),
        Some((2026, 6, 1, 12, 34, 56, 789_012))
    );
    let leap_secs = 1_709_251_199_i64 - PG_EPOCH_UNIX_SECS;
    assert_eq!(
        civil_from_pg_micros(leap_secs * 1_000_000),
        Some((2024, 2, 29, 23, 59, 59, 0))
    );
    assert_eq!(civil_from_pg_micros(i64::MAX), None);
}

#[test]
fn fast_numeric_and_timestamptz_match_canonical_json() {
    let mut out = Vec::new();
    for raw in [
        "0",
        "0.00",
        "42",
        "-12345.6789",
        "0.00000001",
        "0.00001234",
        "99999999.99",
        "1000000000000.00000001",
        "-1234567890123456789012345678901234567890.0000000000000001",
        "NaN",
        "Infinity",
        "-Infinity",
    ] {
        let n: PgNumeric = raw.parse().unwrap();
        let mut wire = BytesMut::new();
        encode_value(&Value::Numeric(n), &mut wire).unwrap();
        out.clear();
        write_raw_pg_value(&wire, oid::NUMERIC, &mut out).unwrap();
        assert_eq!(std::str::from_utf8(&out).unwrap(), format!("\"{raw}\""));

        let mut stack = [0u8; 128];
        let len = write_pg_numeric_buf(&wire, &mut stack).unwrap().unwrap();
        assert_eq!(std::str::from_utf8(&stack[..len]).unwrap(), raw);
    }
    // Verify stack overflow returns Ok(None) cleanly
    let n: PgNumeric = "12345678901234567890.1234".parse().unwrap();
    let mut wire = BytesMut::new();
    encode_value(&Value::Numeric(n), &mut wire).unwrap();
    let mut tiny = [0u8; 8];
    assert_eq!(write_pg_numeric_buf(&wire, &mut tiny).unwrap(), None);

    out.clear();
    write_json_timestamptz(0, &mut out).unwrap();
    assert_eq!(
        std::str::from_utf8(&out).unwrap(),
        "\"2000-01-01T00:00:00Z\""
    );
    out.clear();
    write_json_timestamptz(123_456, &mut out).unwrap();
    assert_eq!(
        std::str::from_utf8(&out).unwrap(),
        "\"2000-01-01T00:00:00.123456Z\""
    );
}

#[test]
fn json_escapes_strings_and_formats_values() {
    let mut out = Vec::new();
    write_json_str("hi \"quote\" \\\n\t\x01", &mut out);
    assert_eq!(
        std::str::from_utf8(&out).unwrap(),
        "\"hi \\\"quote\\\" \\\\\\n\\t\\u0001\""
    );
    out.clear();
    write_json_value(
        &Value::Array(
            PgType::Int4,
            vec![Value::Int4(1), Value::Null, Value::Int4(3)],
        ),
        &mut out,
    )
    .unwrap();
    assert_eq!(std::str::from_utf8(&out).unwrap(), "[1,null,3]");
    out.clear();
    let range = PgRange {
        empty: false,
        lower: Some(Box::new(Value::Int4(10))),
        upper: Some(Box::new(Value::Int4(20))),
        lower_inc: true,
        upper_inc: false,
    };
    write_json_value(&Value::Range(RangeSubType::Int4, range), &mut out).unwrap();
    assert_eq!(
        std::str::from_utf8(&out).unwrap(),
        "{\"lower\":10,\"upper\":20,\"lower_inc\":true,\"upper_inc\":false,\"empty\":false}"
    );
    for (val, expected) in [(3.25, "3.25"), (f64::NAN, "null"), (f64::INFINITY, "null")] {
        out.clear();
        write_json_f64(val, &mut out);
        assert_eq!(std::str::from_utf8(&out).unwrap(), expected);
    }
}

#[test]
fn json_formats_cidr_inet_and_pg_infinity_sentinels() {
    let mut out = Vec::new();
    write_json_timestamptz(i64::MAX, &mut out).unwrap();
    assert_eq!(std::str::from_utf8(&out).unwrap(), "\"infinity\"");
    out.clear();
    write_json_timestamptz(i64::MIN, &mut out).unwrap();
    assert_eq!(std::str::from_utf8(&out).unwrap(), "\"-infinity\"");

    out.clear();
    write_json_date(i32::MAX, &mut out);
    assert_eq!(std::str::from_utf8(&out).unwrap(), "\"infinity\"");
    out.clear();
    write_json_date(i32::MIN, &mut out);
    assert_eq!(std::str::from_utf8(&out).unwrap(), "\"-infinity\"");
    out.clear();
    write_json_date(0, &mut out);
    assert_eq!(std::str::from_utf8(&out).unwrap(), "\"2000-01-01\"");

    let cases: &[(Value, &str)] = &[
        (
            Value::Inet {
                family: 2,
                bits: 32,
                addr: vec![192, 0, 2, 10],
            },
            "\"192.0.2.10\"",
        ),
        (
            Value::Inet {
                family: 2,
                bits: 24,
                addr: vec![192, 0, 2, 10],
            },
            "\"192.0.2.10/24\"",
        ),
        (
            Value::Cidr {
                family: 2,
                bits: 32,
                addr: vec![192, 0, 2, 10],
            },
            "\"192.0.2.10/32\"",
        ),
        (
            Value::Inet {
                family: 3,
                bits: 128,
                addr: std::net::Ipv6Addr::LOCALHOST.octets().to_vec(),
            },
            "\"::1\"",
        ),
        (
            Value::Cidr {
                family: 3,
                bits: 128,
                addr: std::net::Ipv6Addr::LOCALHOST.octets().to_vec(),
            },
            "\"::1/128\"",
        ),
        (
            Value::Cidr {
                family: 3,
                bits: 64,
                addr: std::net::Ipv6Addr::new(0x2001, 0x0db8, 0, 0, 0, 0, 0, 0)
                    .octets()
                    .to_vec(),
            },
            "\"2001:db8::/64\"",
        ),
        (Value::DateDays(i32::MAX), "\"infinity\""),
        (Value::TimestamptzMicros(i64::MIN), "\"-infinity\""),
    ];
    for (val, expected) in cases {
        out.clear();
        write_json_value(val, &mut out).unwrap();
        assert_eq!(std::str::from_utf8(&out).unwrap(), *expected);
    }

    // Raw PG binary wire values for CIDR, DATE +/-infinity, and TIMESTAMPTZ +/-infinity.
    let mut wire = BytesMut::new();
    encode_value(
        &Value::Cidr {
            family: 2,
            bits: 8,
            addr: vec![10, 0, 0, 0],
        },
        &mut wire,
    )
    .unwrap();
    out.clear();
    write_raw_pg_value(&wire, oid::CIDR, &mut out).unwrap();
    assert_eq!(std::str::from_utf8(&out).unwrap(), "\"10.0.0.0/8\"");

    wire.clear();
    encode_value(&Value::DateDays(i32::MAX), &mut wire).unwrap();
    out.clear();
    write_raw_pg_value(&wire, oid::DATE, &mut out).unwrap();
    assert_eq!(std::str::from_utf8(&out).unwrap(), "\"infinity\"");

    wire.clear();
    encode_value(&Value::TimestamptzMicros(i64::MIN), &mut wire).unwrap();
    out.clear();
    write_raw_pg_value(&wire, oid::TIMESTAMPTZ, &mut out).unwrap();
    assert_eq!(std::str::from_utf8(&out).unwrap(), "\"-infinity\"");
}

#[test]
fn json_time_bounds_and_interval_infinity_sentinels() {
    let mut out = Vec::new();
    // TIME '24:00:00' (86_400_000_000 us) is valid in PostgreSQL JSON formatting.
    let mut wire = BytesMut::new();
    encode_value(&Value::TimeMicros(86_400_000_000), &mut wire).unwrap();
    write_raw_pg_value(&wire, oid::TIME, &mut out).unwrap();
    assert_eq!(std::str::from_utf8(&out).unwrap(), "\"24:00:00.000000\"");

    // Out-of-range TIME values must fail cleanly instead of corrupting ASCII.
    out.clear();
    assert!(write_json_value(&Value::TimeMicros(-1), &mut out).is_err());
    assert!(write_json_value(&Value::TimeMicros(86_400_000_001), &mut out).is_err());

    // INTERVAL 'infinity', '-infinity', and finite values.
    out.clear();
    write_json_value(
        &Value::Interval {
            micros: i64::MAX,
            days: i32::MAX,
            months: i32::MAX,
        },
        &mut out,
    )
    .unwrap();
    assert_eq!(std::str::from_utf8(&out).unwrap(), "\"infinity\"");

    out.clear();
    write_json_value(
        &Value::Interval {
            micros: i64::MIN,
            days: i32::MIN,
            months: i32::MIN,
        },
        &mut out,
    )
    .unwrap();
    assert_eq!(std::str::from_utf8(&out).unwrap(), "\"-infinity\"");

    out.clear();
    write_json_value(
        &Value::Interval {
            micros: 500,
            days: 2,
            months: 1,
        },
        &mut out,
    )
    .unwrap();
    assert_eq!(
        std::str::from_utf8(&out).unwrap(),
        "{\"months\":1,\"days\":2,\"microseconds\":500}"
    );
}

#[test]
fn sparse_binary_numeric_formats_in_o1_matching_display() {
    use pgdorm_ir::PgNumeric;

    let cases = [
        PgNumeric::zero(16_383),
        PgNumeric::Finite {
            negative: false,
            weight: i16::MAX,
            dscale: 0,
            digits: vec![1],
        },
        PgNumeric::Finite {
            negative: true,
            weight: 33,
            dscale: 0,
            digits: vec![12, 34],
        },
        "1.2E-200".parse().unwrap(),
        "-1E-200".parse().unwrap(),
        "123400E-202".parse().unwrap(),
        "1E+30".parse().unwrap(),
    ];
    for num in cases {
        let expected = num.to_string();
        let mut wire = BytesMut::new();
        encode_value(&Value::Numeric(num), &mut wire).unwrap();

        let mut out = Vec::new();
        write_pg_numeric_ascii(&wire, &mut out).unwrap();
        assert_eq!(std::str::from_utf8(&out).unwrap(), expected);

        let mut stack = [0u8; 128];
        let len = write_pg_numeric_buf(&wire, &mut stack).unwrap().unwrap();
        assert_eq!(std::str::from_utf8(&stack[..len]).unwrap(), expected);
    }
}

#[test]
fn binary_numeric_stack_overflow_sparse_edge_cases_and_malformed_errors() {
    let encode_raw = |ndigits: u16, weight: i16, sign: u16, dscale: u16, digits: &[u16]| {
        let mut buf = Vec::with_capacity(8 + digits.len() * 2);
        buf.extend_from_slice(&ndigits.to_be_bytes());
        buf.extend_from_slice(&weight.to_be_bytes());
        buf.extend_from_slice(&sign.to_be_bytes());
        buf.extend_from_slice(&dscale.to_be_bytes());
        for &d in digits {
            buf.extend_from_slice(&d.to_be_bytes());
        }
        buf
    };

    // Malformed header, body length mismatch, out-of-range digit, and unknown sign.
    assert!(write_pg_numeric_ascii(&[0, 1, 2], &mut Vec::new()).is_err());
    assert!(write_pg_numeric_ascii(&encode_raw(2, 0, 0x0000, 0, &[1]), &mut Vec::new()).is_err());
    assert!(
        write_pg_numeric_ascii(&encode_raw(1, 0, 0x0000, 0, &[10_000]), &mut Vec::new()).is_err()
    );
    assert!(write_pg_numeric_ascii(&encode_raw(0, 0, 0x1234, 0, &[]), &mut Vec::new()).is_err());

    // Sparse fractional edge cases: dscale=0, dscale<=leading_zeros, and all-zero digits.
    let mut out = Vec::new();
    let sparse_zero_dscale = encode_raw(1, -40, 0x0000, 0, &[1]);
    write_pg_numeric_ascii(&sparse_zero_dscale, &mut out).unwrap();
    assert_eq!(std::str::from_utf8(&out).unwrap(), "0");

    out.clear();
    let sparse_underflow = encode_raw(1, -40, 0x0000, 100, &[1]);
    write_pg_numeric_ascii(&sparse_underflow, &mut out).unwrap();
    assert_eq!(std::str::from_utf8(&out).unwrap(), "0E-100");

    out.clear();
    let sparse_all_zero_digits = encode_raw(1, -40, 0x0000, 160, &[0]);
    write_pg_numeric_ascii(&sparse_all_zero_digits, &mut out).unwrap();
    assert_eq!(std::str::from_utf8(&out).unwrap(), "0E-160");

    out.clear();
    let sparse_padded_zero_digit = encode_raw(2, -40, 0x4000, 168, &[1, 2]);
    write_pg_numeric_ascii(&sparse_padded_zero_digit, &mut out).unwrap();
    assert_eq!(std::str::from_utf8(&out).unwrap(), "-100020000E-168");

    // Exhaustive StackBuf overflow checks across negative, fractional, and sparse paths.
    let samples = [
        encode_raw(2, 1, 0x4000, 6, &[12, 3456]),
        encode_raw(2, -3, 0x0000, 12, &[5, 6789]),
        encode_raw(2, 40, 0x4000, 0, &[12, 34]),
        sparse_padded_zero_digit,
        encode_raw(1, 0, 0x0000, 2, &[1]),
    ];
    for wire in &samples {
        let mut full = Vec::new();
        write_pg_numeric_ascii(wire, &mut full).unwrap();
        for cap in 0..full.len() {
            let mut small = vec![0u8; cap];
            assert_eq!(
                write_pg_numeric_buf(wire, &mut small).unwrap(),
                None,
                "expected overflow for cap={cap} full={}",
                std::str::from_utf8(&full).unwrap()
            );
        }
        let mut exact = vec![0u8; full.len()];
        assert_eq!(
            write_pg_numeric_buf(wire, &mut exact).unwrap(),
            Some(full.len())
        );
        assert_eq!(exact, full);
    }
}
