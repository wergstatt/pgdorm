//! Property-based round-trip tests for PostgreSQL v3 binary wire codecs.
#![allow(clippy::unwrap_used, clippy::too_many_lines)]

use bytes::BytesMut;
use pgdorm_ir::types::oid;
use pgdorm_ir::{PgNumeric, PgType, Value};
use pgdorm_wire::codec::{decode_value, encode_value, is_binary_supported_oid};
use postgres_protocol::IsNull;
use uuid::Uuid;

struct SplitMix64(u64);

impl SplitMix64 {
    const fn new(seed: u64) -> Self {
        Self(seed)
    }

    fn next_u64(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
        z ^ (z >> 31)
    }

    fn range(&mut self, max: usize) -> usize {
        (self.next_u64() as usize) % max
    }
}

fn roundtrip(value: &Value, pg_oid: u32) -> Value {
    let mut buf = BytesMut::new();
    let is_null = encode_value(value, &mut buf).unwrap();
    assert!(matches!(is_null, IsNull::No));
    decode_value(&buf, pg_oid).unwrap()
}

fn rand_string(rng: &mut SplitMix64, max_len: usize) -> String {
    const ALPHABET: &[char] = &['a', 'Z', '0', '_', ' ', '"', 'ä', '🐘', '中'];
    let len = rng.range(max_len + 1);
    (0..len)
        .map(|_| ALPHABET[rng.range(ALPHABET.len())])
        .collect()
}

fn rand_bytes(rng: &mut SplitMix64, max_len: usize) -> Vec<u8> {
    let len = rng.range(max_len + 1);
    (0..len).map(|_| rng.next_u64() as u8).collect()
}

fn rand_numeric(rng: &mut SplitMix64) -> PgNumeric {
    match rng.range(12) {
        0 => PgNumeric::NaN,
        1 => PgNumeric::PosInfinity,
        2 => PgNumeric::NegInfinity,
        _ => {
            let sign = if rng.next_u64() & 1 == 0 { "" } else { "-" };
            let whole = rng.next_u64() % 1_000_000_000;
            let frac_digits = rng.range(6);
            let s = if frac_digits == 0 {
                format!("{sign}{whole}")
            } else {
                let frac = rng.next_u64() % 10_u64.pow(frac_digits as u32);
                format!("{sign}{whole}.{frac:0width$}", width = frac_digits)
            };
            s.parse::<PgNumeric>().unwrap()
        }
    }
}

#[test]
fn scalar_and_numeric_binary_codec_roundtrip_1200_cases() {
    let mut rng = SplitMix64::new(0xc0de_c001);

    for _ in 0..100 {
        let b = Value::Bool(rng.next_u64() & 1 == 1);
        assert_eq!(roundtrip(&b, oid::BOOL), b);

        let i2 = Value::Int2(rng.next_u64() as i16);
        assert_eq!(roundtrip(&i2, oid::INT2), i2);

        let i4 = Value::Int4(rng.next_u64() as i32);
        assert_eq!(roundtrip(&i4, oid::INT4), i4);

        let i8 = Value::Int8(rng.next_u64() as i64);
        assert_eq!(roundtrip(&i8, oid::INT8), i8);

        let f4_raw = f32::from_bits(rng.next_u64() as u32);
        if !f4_raw.is_nan() {
            let f4 = Value::Float4(f4_raw);
            assert_eq!(roundtrip(&f4, oid::FLOAT4), f4);
        }

        let f8_raw = f64::from_bits(rng.next_u64());
        if !f8_raw.is_nan() {
            let f8 = Value::Float8(f8_raw);
            assert_eq!(roundtrip(&f8, oid::FLOAT8), f8);
        }

        let text = Value::Text(rand_string(&mut rng, 40));
        assert_eq!(roundtrip(&text, oid::TEXT), text);

        let bytea = Value::Bytea(rand_bytes(&mut rng, 40));
        assert_eq!(roundtrip(&bytea, oid::BYTEA), bytea);

        let uuid = Value::Uuid(Uuid::from_u128(
            (u128::from(rng.next_u64()) << 64) | u128::from(rng.next_u64()),
        ));
        assert_eq!(roundtrip(&uuid, oid::UUID), uuid);

        let date = Value::DateDays((rng.next_u64() % 40_000) as i32 - 20_000);
        assert_eq!(roundtrip(&date, oid::DATE), date);

        let tstz = Value::TimestamptzMicros((rng.next_u64() as i64) / 1_000);
        assert_eq!(roundtrip(&tstz, oid::TIMESTAMPTZ), tstz);

        let num = Value::Numeric(rand_numeric(&mut rng));
        assert_eq!(roundtrip(&num, oid::NUMERIC), num);
    }
}

#[test]
fn inet_arrays_and_custom_type_roundtrip_300_cases() {
    let mut rng = SplitMix64::new(0x14e7_a44a);

    for _ in 0..100 {
        // IPv4 and IPv6 INET
        let is_v6 = rng.next_u64() & 1 == 1;
        let inet = if is_v6 {
            Value::Inet {
                family: 3,
                bits: (rng.range(129)) as u8,
                addr: (0..16).map(|_| rng.next_u64() as u8).collect(),
            }
        } else {
            Value::Inet {
                family: 2,
                bits: (rng.range(33)) as u8,
                addr: (0..4).map(|_| rng.next_u64() as u8).collect(),
            }
        };
        assert_eq!(roundtrip(&inet, oid::INET), inet);

        let cidr = if is_v6 {
            Value::Cidr {
                family: 3,
                bits: (rng.range(129)) as u8,
                addr: (0..16).map(|_| rng.next_u64() as u8).collect(),
            }
        } else {
            Value::Cidr {
                family: 2,
                bits: (rng.range(33)) as u8,
                addr: (0..4).map(|_| rng.next_u64() as u8).collect(),
            }
        };
        assert_eq!(roundtrip(&cidr, oid::CIDR), cidr);

        // 1D Int4 array (with occasional NULLs)
        let len = rng.range(8);
        let elems: Vec<Value> = (0..len)
            .map(|_| {
                if rng.range(5) == 0 {
                    Value::Null
                } else {
                    Value::Int4(rng.next_u64() as i32)
                }
            })
            .collect();
        let arr_i4 = Value::Array(PgType::Int4, elems);
        assert_eq!(roundtrip(&arr_i4, oid::INT4_ARRAY), arr_i4);

        // 1D Text array (also backs CustomType / enum arrays on the wire)
        let txt_elems: Vec<Value> = (0..rng.range(6))
            .map(|_| Value::Text(rand_string(&mut rng, 16)))
            .collect();
        let arr_txt = Value::Array(PgType::Text, txt_elems);
        assert_eq!(roundtrip(&arr_txt, oid::TEXT_ARRAY), arr_txt);
    }

    // CustomType wire contract: OID 0 is server-inferred (not binary-supported),
    // and CustomType values travel as UTF-8 text payloads.
    let custom = PgType::Custom("mood_enum".into());
    assert_eq!(custom.pg_oid(), 0);
    assert!(!is_binary_supported_oid(custom.pg_oid()));
    let custom_val = Value::Text("happy".into());
    assert_eq!(roundtrip(&custom_val, oid::TEXT), custom_val);
}
