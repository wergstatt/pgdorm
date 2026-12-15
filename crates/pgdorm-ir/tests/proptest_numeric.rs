#![allow(clippy::unwrap_used, clippy::expect_used)]

use std::str::FromStr;

use pgdorm_ir::{PgNumeric, NUMERIC_NAN, NUMERIC_NEG, NUMERIC_NINF, NUMERIC_PINF, NUMERIC_POS};
use proptest::prelude::*;

fn encode_pg_numeric_binary(num: &PgNumeric) -> Vec<u8> {
    let mut buf = Vec::new();
    match num {
        PgNumeric::NaN => {
            buf.extend_from_slice(&0u16.to_be_bytes());
            buf.extend_from_slice(&0i16.to_be_bytes());
            buf.extend_from_slice(&NUMERIC_NAN.to_be_bytes());
            buf.extend_from_slice(&0u16.to_be_bytes());
        }
        PgNumeric::PosInfinity => {
            buf.extend_from_slice(&0u16.to_be_bytes());
            buf.extend_from_slice(&0i16.to_be_bytes());
            buf.extend_from_slice(&NUMERIC_PINF.to_be_bytes());
            buf.extend_from_slice(&0u16.to_be_bytes());
        }
        PgNumeric::NegInfinity => {
            buf.extend_from_slice(&0u16.to_be_bytes());
            buf.extend_from_slice(&0i16.to_be_bytes());
            buf.extend_from_slice(&NUMERIC_NINF.to_be_bytes());
            buf.extend_from_slice(&0u16.to_be_bytes());
        }
        PgNumeric::Finite {
            negative,
            weight,
            dscale,
            digits,
        } => {
            let ndigits = u16::try_from(digits.len()).unwrap();
            let sign = if *negative { NUMERIC_NEG } else { NUMERIC_POS };
            buf.extend_from_slice(&ndigits.to_be_bytes());
            buf.extend_from_slice(&weight.to_be_bytes());
            buf.extend_from_slice(&sign.to_be_bytes());
            buf.extend_from_slice(&dscale.to_be_bytes());
            for &d in digits {
                buf.extend_from_slice(&d.to_be_bytes());
            }
        }
    }
    buf
}

fn decode_pg_numeric_binary(bytes: &[u8]) -> PgNumeric {
    assert!(bytes.len() >= 8);
    let ndigits = u16::from_be_bytes([bytes[0], bytes[1]]) as usize;
    let weight = i16::from_be_bytes([bytes[2], bytes[3]]);
    let sign = u16::from_be_bytes([bytes[4], bytes[5]]);
    let dscale = u16::from_be_bytes([bytes[6], bytes[7]]);
    match sign {
        NUMERIC_NAN => PgNumeric::NaN,
        NUMERIC_PINF => PgNumeric::PosInfinity,
        NUMERIC_NINF => PgNumeric::NegInfinity,
        NUMERIC_POS | NUMERIC_NEG => {
            assert_eq!(bytes.len(), 8 + ndigits * 2);
            let mut digits = Vec::with_capacity(ndigits);
            for i in 0..ndigits {
                let off = 8 + i * 2;
                digits.push(u16::from_be_bytes([bytes[off], bytes[off + 1]]));
            }
            PgNumeric::Finite {
                negative: sign == NUMERIC_NEG,
                weight,
                dscale,
                digits,
            }
        }
        other => panic!("unexpected sign: {other:#x}"),
    }
}

proptest! {
    #[test]
    fn numeric_string_and_binary_roundtrip(
        negative in any::<bool>(),
        int_digits in "[0-9]{1,30}",
        frac_digits in prop::option::of("[0-9]{1,20}"),
    ) {
        let sign = if negative { "-" } else { "" };
        let raw = match &frac_digits {
            Some(f) => format!("{sign}{int_digits}.{f}"),
            None => format!("{sign}{int_digits}"),
        };
        let parsed = PgNumeric::from_str(&raw).unwrap();
        if let PgNumeric::Finite { digits, dscale, .. } = &parsed {
            prop_assert!(digits.iter().all(|&d| d < 10_000));
            prop_assert!(digits.last() != Some(&0));
            let expected_scale = frac_digits.as_ref().map_or(0, String::len) as u16;
            prop_assert_eq!(*dscale, expected_scale);
        }
        let formatted = parsed.to_string();
        let reparsed = PgNumeric::from_str(&formatted).unwrap();
        prop_assert_eq!(&parsed, &reparsed);
        let wire = encode_pg_numeric_binary(&parsed);
        prop_assert_eq!(decode_pg_numeric_binary(&wire), parsed);
    }

    #[test]
    fn numeric_i128_rescaling_roundtrip(
        val in any::<i128>(),
        scale in 0u32..=38,
    ) {
        let num = PgNumeric::from_i128_with_scale(val, scale);
        prop_assert_eq!(num.dscale(), scale as u16);
        let reparsed = PgNumeric::from_str(&num.to_string()).unwrap();
        prop_assert_eq!(&reparsed, &num);
        let wire = encode_pg_numeric_binary(&num);
        prop_assert_eq!(decode_pg_numeric_binary(&wire), num);
    }
}
