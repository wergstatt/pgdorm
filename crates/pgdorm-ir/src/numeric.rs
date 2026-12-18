//! Arbitrary-precision PostgreSQL `NUMERIC` value backed directly by base-10000 digits.
//!
//! Matches PostgreSQL's binary wire representation (`ndigits`, `weight`, `sign`, `dscale`,
//! `digits: Vec<u16>`) so values beyond 28 significant digits as well as `NaN` and `±Infinity`
//! round-trip losslessly between PostgreSQL and Python `decimal.Decimal`.

use std::fmt;
use std::str::FromStr;

use crate::IrError;

pub const NUMERIC_POS: u16 = 0x0000;
pub const NUMERIC_NEG: u16 = 0x4000;
pub const NUMERIC_NAN: u16 = 0xC000;
pub const NUMERIC_PINF: u16 = 0xD000;
pub const NUMERIC_NINF: u16 = 0xF000;
const MAX_DSCALE: usize = 0x3FFF;
/// Implicit zero-group threshold (32 base-10000 groups = 128 zeros) above which `Display`
/// emits O(1) scientific notation instead of materializing thousands of zero characters.
const SPARSE_ZERO_GROUPS: usize = 32;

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
}

impl FromStr for PgNumeric {
    type Err = IrError;

    fn from_str(raw: &str) -> Result<Self, Self::Err> {
        let err = |reason| IrError::InvalidNumeric {
            raw: raw.to_owned(),
            reason,
        };
        let s = raw.trim();
        if s.is_empty() {
            return Err(err("empty string"));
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
                    .map_err(|_| err("invalid exponent"))?;
                (&unsigned[..pos], e)
            }
            None => (unsigned, 0i64),
        };

        let (int_part, frac_part) = match mantissa.split_once('.') {
            Some((i, f)) => {
                if f.contains('.') {
                    return Err(err("multiple decimal points"));
                }
                (i, f)
            }
            None => (mantissa, ""),
        };

        if int_part.is_empty() && frac_part.is_empty() {
            return Err(err("no digits"));
        }
        if !int_part.bytes().all(|b| b.is_ascii_digit())
            || !frac_part.bytes().all(|b| b.is_ascii_digit())
        {
            return Err(err("invalid character"));
        }

        let dec_exp = exp
            .checked_sub(frac_part.len() as i64)
            .ok_or_else(|| err("exponent overflow"))?;
        let dscale_usize = if dec_exp < 0 {
            usize::try_from(-dec_exp).map_err(|_| err("scale overflow"))?
        } else {
            0
        };
        if dscale_usize > MAX_DSCALE {
            return Err(IrError::NumericScaleOverflow {
                actual: dscale_usize,
                max: MAX_DSCALE,
            });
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
            .ok_or_else(|| err("exponent overflow"))?;
        let weight_i64 = msd_pow10.div_euclid(4);
        let weight = i16::try_from(weight_i64)
            .map_err(|_| IrError::NumericWeightOutOfRange { weight: weight_i64 })?;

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
            } => format_finite_numeric(f, *negative, *weight, *dscale, digits),
        }
    }
}

fn format_finite_numeric(
    f: &mut fmt::Formatter<'_>,
    negative: bool,
    weight: i16,
    dscale: u16,
    digits: &[u16],
) -> fmt::Result {
    let scale = usize::from(dscale);
    if digits.is_empty() {
        if scale == 0 {
            return f.write_str("0");
        }
        if scale >= SPARSE_ZERO_GROUPS * 4 {
            return write!(f, "0E-{scale}");
        }
        f.write_str("0.")?;
        for _ in 0..scale {
            f.write_str("0")?;
        }
        return Ok(());
    }

    let int_groups = (i32::from(weight) + 1).max(0) as usize;
    if scale == 0 {
        let trailing_groups = int_groups.saturating_sub(digits.len());
        if trailing_groups >= SPARSE_ZERO_GROUPS {
            if negative {
                f.write_str("-")?;
            }
            for (i, &g) in digits.iter().enumerate() {
                if i == 0 {
                    write!(f, "{g}")?;
                } else {
                    write!(f, "{g:04}")?;
                }
            }
            return write!(f, "E+{}", trailing_groups * 4);
        }
    }

    if int_groups == 0 {
        let leading_zero_groups = (-i32::from(weight) - 1).max(0) as usize;
        if leading_zero_groups >= SPARSE_ZERO_GROUPS {
            return format_sparse_frac(f, negative, digits, leading_zero_groups * 4, scale);
        }
    }

    if negative {
        f.write_str("-")?;
    }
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

    if scale > 0 {
        f.write_str(".")?;
        f.write_str(&format_frac_digits(weight, digits, int_groups, scale))?;
    }
    Ok(())
}

fn format_sparse_frac(
    f: &mut fmt::Formatter<'_>,
    negative: bool,
    digits: &[u16],
    leading_zeros: usize,
    scale: usize,
) -> fmt::Result {
    if scale == 0 {
        return f.write_str("0");
    }
    if scale <= leading_zeros {
        return write!(f, "0E-{scale}");
    }
    let mut rem = scale - leading_zeros;
    let mut started = false;
    for &g in digits {
        if rem == 0 {
            break;
        }
        let buf = [
            b'0' + (g / 1000) as u8,
            b'0' + ((g / 100) % 10) as u8,
            b'0' + ((g / 10) % 10) as u8,
            b'0' + (g % 10) as u8,
        ];
        let take = rem.min(4);
        let slice = &buf[..take];
        if !started {
            if let Some(first_nz) = slice.iter().position(|&b| b != b'0') {
                if negative {
                    f.write_str("-")?;
                }
                started = true;
                let s = std::str::from_utf8(&slice[first_nz..]).unwrap_or("");
                f.write_str(s)?;
            }
        } else {
            let s = std::str::from_utf8(slice).unwrap_or("");
            f.write_str(s)?;
        }
        rem -= take;
    }
    if !started {
        return write!(f, "0E-{scale}");
    }
    for _ in 0..rem {
        f.write_str("0")?;
    }
    write!(f, "E-{scale}")
}

fn format_frac_digits(weight: i16, digits: &[u16], int_groups: usize, scale: usize) -> String {
    let mut frac = String::with_capacity(scale + 4);
    if weight < -1 {
        for _ in 0..((-i32::from(weight) - 1) as usize) {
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
    frac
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
        assert_eq!(PgNumeric::from_i64(-42).to_string(), "-42");
    }

    #[test]
    fn sparse_numeric_uses_o1_scientific_notation_above_threshold() {
        // Zero with huge scale (>= 128 zeros)
        let z_huge = PgNumeric::zero(16_383);
        assert_eq!(z_huge.to_string(), "0E-16383");
        assert_eq!("0E-16383".parse::<PgNumeric>().unwrap(), z_huge);

        // Zero just below threshold stays fixed
        let z_small = PgNumeric::zero(127);
        assert_eq!(z_small.to_string(), format!("0.{}", "0".repeat(127)));

        // Huge positive exponent (weight = 32767 -> 32767 trailing groups = 131068 zeros)
        let huge = PgNumeric::Finite {
            negative: false,
            weight: i16::MAX,
            dscale: 0,
            digits: vec![1],
        };
        assert_eq!(huge.to_string(), "1E+131068");
        assert_eq!("1E+131068".parse::<PgNumeric>().unwrap(), huge);

        let huge_neg = PgNumeric::Finite {
            negative: true,
            weight: 33,
            dscale: 0,
            digits: vec![12, 34],
        };
        assert_eq!(huge_neg.to_string(), "-120034E+128");
        assert_eq!("-120034E+128".parse::<PgNumeric>().unwrap(), huge_neg);

        // Tiny negative exponent (>= 32 leading zero groups)
        let tiny: PgNumeric = "1.2E-200".parse().unwrap();
        assert_eq!(tiny.to_string(), "12E-201");
        assert_eq!("12E-201".parse::<PgNumeric>().unwrap(), tiny);

        let tiny_exact: PgNumeric = "-1E-200".parse().unwrap();
        assert_eq!(tiny_exact.to_string(), "-1E-200");
        assert_eq!("-1E-200".parse::<PgNumeric>().unwrap(), tiny_exact);

        let tiny_trailing: PgNumeric = "123400E-202".parse().unwrap();
        assert_eq!(tiny_trailing.to_string(), "123400E-202");
        assert_eq!("123400E-202".parse::<PgNumeric>().unwrap(), tiny_trailing);
    }
}
