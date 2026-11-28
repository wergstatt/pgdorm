//! Arbitrary-precision PostgreSQL `NUMERIC` value backed directly by base-10000 digits.
//!
//! Matches PostgreSQL's binary wire representation (`ndigits`, `weight`, `sign`, `dscale`,
//! `digits: Vec<u16>`) so values beyond 28 significant digits as well as `NaN` and `±Infinity`
//! round-trip losslessly between PostgreSQL and Python `decimal.Decimal`.

use std::fmt;
use std::str::FromStr;

pub const NUMERIC_POS: u16 = 0x0000;
pub const NUMERIC_NEG: u16 = 0x4000;
pub const NUMERIC_NAN: u16 = 0xC000;
pub const NUMERIC_PINF: u16 = 0xD000;
pub const NUMERIC_NINF: u16 = 0xF000;
const MAX_DSCALE: usize = 0x3FFF;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PgNumeric {
    NaN,
    PosInfinity,
    NegInfinity,
    Finite {
        negative: bool,
        weight: i16,
        dscale: u16,
        digits: Vec<u16>,
    },
}

impl PgNumeric {
    pub fn zero(dscale: u16) -> Self {
        Self::Finite {
            negative: false,
            weight: 0,
            dscale,
            digits: Vec::new(),
        }
    }

    pub fn dscale(&self) -> u16 {
        match self {
            Self::Finite { dscale, .. } => *dscale,
            Self::NaN | Self::PosInfinity | Self::NegInfinity => 0,
        }
    }

    pub fn from_i64(val: i64) -> Self {
        Self::from_i128_with_scale(i128::from(val), 0)
    }

    pub fn from_i128_with_scale(val: i128, scale: u32) -> Self {
        let dscale = u16::try_from(scale.min(MAX_DSCALE as u32)).unwrap_or(0);
        if val == 0 {
            return Self::zero(dscale);
        }
        let negative = val < 0;
        let abs = val.unsigned_abs();
        let s = if scale == 0 {
            format!("{}{abs}", if negative { "-" } else { "" })
        } else {
            let digits = abs.to_string();
            let scale_usize = scale as usize;
            let sign = if negative { "-" } else { "" };
            if digits.len() <= scale_usize {
                format!("{sign}0.{}{digits}", "0".repeat(scale_usize - digits.len()))
            } else {
                let split = digits.len() - scale_usize;
                format!("{sign}{}.{}", &digits[..split], &digits[split..])
            }
        };
        Self::from_str(&s).unwrap_or_else(|_| Self::zero(dscale))
    }

    /// Convert a finite `PgNumeric` to an `i128` scaled by `10^target_scale` for Arrow `Decimal128`.
    pub fn to_i128_rescaled(&self, target_scale: u32) -> Result<i128, String> {
        let Self::Finite {
            negative,
            weight,
            digits,
            ..
        } = self
        else {
            return Err(format!(
                "Arrow Decimal128 cannot represent non-finite NUMERIC {self}"
            ));
        };
        if digits.is_empty() {
            return Ok(0);
        }
        // Build exact integer + fractional decimal digits padded/truncated to target_scale
        let mut dec = String::new();
        let int_groups = (i32::from(*weight) + 1).max(0) as usize;
        if int_groups == 0 {
            dec.push('0');
        } else {
            for i in 0..int_groups {
                let g = digits.get(i).copied().unwrap_or(0);
                if i == 0 {
                    let _ = std::fmt::Write::write_fmt(&mut dec, format_args!("{g}"));
                } else {
                    let _ = std::fmt::Write::write_fmt(&mut dec, format_args!("{g:04}"));
                }
            }
        }
        let scale = target_scale as usize;
        if scale > 0 {
            let mut frac = String::new();
            if *weight < -1 {
                for _ in 0..((-i32::from(*weight) - 1) as usize) {
                    frac.push_str("0000");
                    if frac.len() >= scale {
                        break;
                    }
                }
            }
            for &g in digits.iter().skip(int_groups) {
                if frac.len() >= scale {
                    break;
                }
                let _ = std::fmt::Write::write_fmt(&mut frac, format_args!("{g:04}"));
            }
            while frac.len() < scale {
                frac.push('0');
            }
            frac.truncate(scale);
            dec.push_str(&frac);
        }

        let mut acc: i128 = 0;
        for b in dec.bytes() {
            let d = i128::from(b - b'0');
            acc = acc
                .checked_mul(10)
                .and_then(|v| {
                    if *negative {
                        v.checked_sub(d)
                    } else {
                        v.checked_add(d)
                    }
                })
                .ok_or_else(|| {
                    format!("NUMERIC {self} overflows Arrow Decimal128 at scale {target_scale}")
                })?;
        }
        Ok(acc)
    }
}

impl FromStr for PgNumeric {
    type Err = String;

    fn from_str(raw: &str) -> Result<Self, Self::Err> {
        let s = raw.trim();
        if s.is_empty() {
            return Err("empty NUMERIC string".into());
        }
        let lower = s.to_ascii_lowercase();
        match lower.as_str() {
            "nan" | "+nan" | "-nan" | "snan" | "+snan" | "-snan" => return Ok(Self::NaN),
            "infinity" | "+infinity" | "inf" | "+inf" => return Ok(Self::PosInfinity),
            "-infinity" | "-inf" => return Ok(Self::NegInfinity),
            _ => {}
        }

        let (negative, unsigned) = if let Some(rest) = s.strip_prefix('-') {
            (true, rest)
        } else if let Some(rest) = s.strip_prefix('+') {
            (false, rest)
        } else {
            (false, s)
        };

        let (mantissa, exp) = match unsigned.find(['e', 'E']) {
            Some(pos) => {
                let e = unsigned[pos + 1..]
                    .parse::<i64>()
                    .map_err(|_| format!("invalid exponent in NUMERIC '{raw}'"))?;
                (&unsigned[..pos], e)
            }
            None => (unsigned, 0i64),
        };

        let (int_part, frac_part) = match mantissa.split_once('.') {
            Some((i, f)) => {
                if f.contains('.') {
                    return Err(format!("multiple decimal points in NUMERIC '{raw}'"));
                }
                (i, f)
            }
            None => (mantissa, ""),
        };

        if int_part.is_empty() && frac_part.is_empty() {
            return Err(format!("no digits in NUMERIC '{raw}'"));
        }
        if !int_part.bytes().all(|b| b.is_ascii_digit())
            || !frac_part.bytes().all(|b| b.is_ascii_digit())
        {
            return Err(format!("invalid character in NUMERIC '{raw}'"));
        }

        let dec_exp = exp
            .checked_sub(frac_part.len() as i64)
            .ok_or_else(|| format!("exponent overflow in NUMERIC '{raw}'"))?;
        let dscale_usize = if dec_exp < 0 {
            usize::try_from(-dec_exp).map_err(|_| format!("scale overflow in NUMERIC '{raw}'"))?
        } else {
            0
        };
        if dscale_usize > MAX_DSCALE {
            return Err(format!(
                "NUMERIC display scale {dscale_usize} exceeds PostgreSQL limit {MAX_DSCALE}"
            ));
        }
        let dscale = dscale_usize as u16;

        let mut all_digits = String::with_capacity(int_part.len() + frac_part.len());
        all_digits.push_str(int_part);
        all_digits.push_str(frac_part);
        let trimmed = all_digits.trim_start_matches('0');
        if trimmed.is_empty() {
            return Ok(Self::zero(dscale));
        }

        let msd_pow10 = dec_exp
            .checked_add((trimmed.len() as i64) - 1)
            .ok_or_else(|| format!("exponent overflow in NUMERIC '{raw}'"))?;
        let weight_i64 = msd_pow10.div_euclid(4);
        let weight = i16::try_from(weight_i64)
            .map_err(|_| format!("NUMERIC weight {weight_i64} out of range"))?;

        let left_pad = (3 - msd_pow10.rem_euclid(4)) as usize;
        let right_pad = dec_exp.rem_euclid(4) as usize;
        let mut padded = Vec::with_capacity(left_pad + trimmed.len() + right_pad);
        padded.resize(left_pad, b'0');
        padded.extend_from_slice(trimmed.as_bytes());
        padded.resize(padded.len() + right_pad, b'0');

        let mut digits: Vec<u16> = Vec::with_capacity(padded.len() / 4);
        for chunk in padded.as_chunks::<4>().0 {
            let val = u16::from(chunk[0] - b'0') * 1000
                + u16::from(chunk[1] - b'0') * 100
                + u16::from(chunk[2] - b'0') * 10
                + u16::from(chunk[3] - b'0');
            digits.push(val);
        }
        while digits.last() == Some(&0) {
            digits.pop();
        }

        Ok(Self::Finite {
            negative,
            weight,
            dscale,
            digits,
        })
    }
}

impl fmt::Display for PgNumeric {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NaN => f.write_str("NaN"),
            Self::PosInfinity => f.write_str("Infinity"),
            Self::NegInfinity => f.write_str("-Infinity"),
            Self::Finite {
                negative,
                weight,
                dscale,
                digits,
            } => {
                if digits.is_empty() {
                    if *dscale == 0 {
                        return f.write_str("0");
                    }
                    f.write_str("0.")?;
                    for _ in 0..usize::from(*dscale) {
                        f.write_str("0")?;
                    }
                    return Ok(());
                }

                if *negative {
                    f.write_str("-")?;
                }
                let int_groups = (i32::from(*weight) + 1).max(0) as usize;
                if int_groups == 0 {
                    f.write_str("0")?;
                } else {
                    for i in 0..int_groups {
                        let g = digits.get(i).copied().unwrap_or(0);
                        if i == 0 {
                            write!(f, "{g}")?;
                        } else {
                            write!(f, "{g:04}")?;
                        }
                    }
                }

                if *dscale > 0 {
                    f.write_str(".")?;
                    let scale = usize::from(*dscale);
                    let mut frac = String::with_capacity(scale + 4);
                    if *weight < -1 {
                        for _ in 0..((-i32::from(*weight) - 1) as usize) {
                            frac.push_str("0000");
                            if frac.len() >= scale {
                                break;
                            }
                        }
                    }
                    for &g in digits.iter().skip(int_groups) {
                        if frac.len() >= scale {
                            break;
                        }
                        let _ = std::fmt::Write::write_fmt(&mut frac, format_args!("{g:04}"));
                    }
                    while frac.len() < scale {
                        frac.push('0');
                    }
                    frac.truncate(scale);
                    f.write_str(&frac)?;
                }
                Ok(())
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrips_arbitrary_precision_and_special_values() {
        for raw in [
            "0",
            "0.00",
            "42",
            "-12345.6789",
            "0.00000001",
            "0.00001234",
            "99999999.99",
            "1000000000000000000000000000000",
            "-1234567890123456789012345678901234567890.0000000000000001",
            "NaN",
            "Infinity",
            "-Infinity",
        ] {
            let n: PgNumeric = raw.parse().unwrap();
            assert_eq!(n.to_string(), raw);
        }
        let sci: PgNumeric = "1E+30".parse().unwrap();
        assert_eq!(sci.to_string(), "1000000000000000000000000000000");
    }

    #[test]
    fn arrow_decimal128_rescaling_supports_38_digits() {
        let n: PgNumeric = "123456789012345678901234567890.12".parse().unwrap();
        assert_eq!(
            n.to_i128_rescaled(2).unwrap(),
            12345678901234567890123456789012i128
        );
        assert!(PgNumeric::NaN.to_i128_rescaled(0).is_err());
    }
}
