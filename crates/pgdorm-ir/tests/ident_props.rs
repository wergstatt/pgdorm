//! Property-based tests for PostgreSQL identifier quoting and deterministic 63-byte clamping.
#![allow(clippy::unwrap_used)]

use std::collections::HashSet;

use pgdorm_ir::{
    clamp_pg_ident, is_safe_unquoted_ident, push_quoted_ident, quote_ident, PG_MAX_IDENT_BYTES,
};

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

const CHAR_POOL: &[char] = &[
    'a', 'z', 'A', 'Z', '0', '9', '_', '-', '$', '.', ' ', '"', '\'', ';', '(', ')', '\\', '/',
    'ä', 'ö', 'ü', 'ß', 'é', 'ñ', 'Ω', 'Ж', '中', '文', '🐘', '🦀', '🔥', '✨',
];

fn random_ident(rng: &mut SplitMix64, min_chars: usize, max_chars: usize) -> String {
    let len = min_chars + rng.range(max_chars - min_chars + 1);
    let mut s = String::with_capacity(len * 2);
    for _ in 0..len {
        let ch = CHAR_POOL[rng.range(CHAR_POOL.len())];
        s.push(ch);
    }
    s
}

fn unquote_ident(quoted: &str) -> String {
    if !quoted.starts_with('"') {
        assert!(
            is_safe_unquoted_ident(quoted),
            "unquoted unsafe ident {quoted:?}"
        );
        return quoted.to_owned();
    }
    assert!(quoted.starts_with('"') && quoted.ends_with('"'));
    let inner = &quoted[1..quoted.len() - 1];
    let mut out = String::with_capacity(inner.len());
    let mut chars = inner.chars().peekable();
    while let Some(ch) = chars.next() {
        if ch == '"' {
            assert_eq!(chars.next(), Some('"'), "unescaped quote in {quoted:?}");
            out.push('"');
        } else {
            out.push(ch);
        }
    }
    out
}

#[test]
fn quote_and_push_quoted_ident_roundtrip_1500_cases() {
    let mut rng = SplitMix64::new(0x1de0_7001);
    for _ in 0..1_500 {
        let raw = random_ident(&mut rng, 0, 90);
        let quoted = quote_ident(&raw);

        let mut pushed = String::from("PREFIX:");
        push_quoted_ident(&mut pushed, &raw);
        assert_eq!(&pushed["PREFIX:".len()..], quoted);

        let expected_quotes = if is_safe_unquoted_ident(&raw) {
            0
        } else {
            2 + 2 * raw.chars().filter(|&c| c == '"').count()
        };
        assert_eq!(
            quoted.chars().filter(|&c| c == '"').count(),
            expected_quotes,
            "quote count mismatch for {raw:?}"
        );
        assert_eq!(unquote_ident(&quoted), raw);
    }
}

#[test]
fn clamp_pg_ident_enforces_63_byte_utf8_and_determinism_1500_cases() {
    let mut rng = SplitMix64::new(0xc1a0_6363);
    for _ in 0..1_500 {
        let raw = random_ident(&mut rng, 0, 120);
        let clamped = clamp_pg_ident(&raw);

        assert!(
            clamped.len() <= PG_MAX_IDENT_BYTES,
            "clamped {:?} is {} bytes (> {})",
            clamped,
            clamped.len(),
            PG_MAX_IDENT_BYTES
        );
        assert!(std::str::from_utf8(clamped.as_bytes()).is_ok());
        assert_eq!(clamped, clamp_pg_ident(&raw), "clamp must be deterministic");

        if raw.len() <= PG_MAX_IDENT_BYTES {
            assert_eq!(clamped, raw);
        } else {
            assert!(clamped.len() >= 9, "must include _<8hex> suffix");
            let suffix = &clamped[clamped.len() - 8..];
            assert!(
                suffix.bytes().all(|b| b.is_ascii_hexdigit()),
                "expected 8-hex suffix in {clamped:?}"
            );
            assert_eq!(clamped.as_bytes()[clamped.len() - 9], b'_');
        }

        // Clamped identifier must still quote cleanly.
        let quoted = quote_ident(&clamped);
        assert_eq!(unquote_ident(&quoted), clamped);
    }
}

#[test]
fn clamp_pg_ident_handles_multibyte_boundaries_and_collisions() {
    let mut rng = SplitMix64::new(0xbeef_cafe);
    let mut seen = HashSet::new();
    let base_prefix = "äöü🐘".repeat(5); // 5 * 10 = 50 bytes, right near byte 54 boundary

    for i in 0..500 {
        let tail = format!("{}_{}", random_ident(&mut rng, 10, 30), i);
        let candidate = format!("{base_prefix}{tail}");
        assert!(candidate.len() > PG_MAX_IDENT_BYTES);
        let clamped = clamp_pg_ident(&candidate);
        assert!(clamped.len() <= PG_MAX_IDENT_BYTES);
        assert!(
            seen.insert(clamped.clone()),
            "unexpected hash collision for {candidate:?} -> {clamped:?}"
        );
    }
}
