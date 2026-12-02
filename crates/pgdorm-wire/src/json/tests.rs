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
