//! Unit and property tests for deterministic PostgreSQL constraint/index identifiers.

use super::auto::*;
use super::{ConstraintKind, PG_MAX_IDENT_BYTES};

fn split_hash_suffix(ident: &str) -> (&str, &str, &str) {
    let hash_start = ident.len() - AUTO_HASH_LEN;
    let hash = &ident[hash_start..];
    assert_eq!(hash.len(), AUTO_HASH_LEN);
    assert!(hash.bytes().all(|b| b.is_ascii_lowercase()));
    let before_hash = &ident[..hash_start];
    if let Some(prefix) = before_hash.strip_suffix("___") {
        (prefix, "___", hash)
    } else if let Some(prefix) = before_hash.strip_suffix("__") {
        (prefix, "__", hash)
    } else {
        panic!("auto ident missing __ or ___ delimiter before hash: {ident}");
    }
}

#[test]
fn auto_pg_ident_emits_readable_pk_uq_fk_names() {
    let pk_single = auto_pk_ident("room", &["room_id"]);
    assert_eq!(split_hash_suffix(&pk_single).0, "pk__room");
    assert_eq!(split_hash_suffix(&pk_single).1, "__");
    assert_ne!(pk_single, auto_pk_ident("room", &["other_id"]));

    let pk_comp = auto_pk_ident("room_tag", &["room_id", "tag_id"]);
    assert_eq!(
        split_hash_suffix(&pk_comp).0,
        "pk__room_tag__room_id__tag_id"
    );
    assert_eq!(split_hash_suffix(&pk_comp).1, "__");

    let uq = auto_uq_ident("account", &["email"]);
    assert_eq!(split_hash_suffix(&uq).0, "uq__account__email");
    assert_eq!(split_hash_suffix(&uq).1, "__");
    assert_eq!(uq, auto_uq_ident("account", &["email"]));
    assert_ne!(uq, auto_uq_ident("account", &["name"]));
    assert_ne!(uq, auto_pk_ident("account", &["email"]));

    let uq_multi = auto_uq_ident("room", &["dormitory_id", "number"]);
    assert_eq!(
        split_hash_suffix(&uq_multi).0,
        "uq__room__dormitory_id__number"
    );

    let fk = auto_fk_ident("order", &["account_id"], "account", &["account_id"]);
    assert_eq!(split_hash_suffix(&fk).0, "fk__order__account_id__account");
    assert_eq!(split_hash_suffix(&fk).1, "__");
    let fk_comp = auto_fk_ident(
        "stay",
        &["dorm_id", "room_no"],
        "room",
        &["dorm_id", "number"],
    );
    assert_eq!(
        split_hash_suffix(&fk_comp).0,
        "fk__stay__dorm_id__room_no__room"
    );
    let fk_other_ref_col = auto_fk_ident(
        "stay",
        &["dorm_id", "room_no"],
        "room",
        &["dorm_id", "code"],
    );
    assert_eq!(
        split_hash_suffix(&fk_comp).0,
        split_hash_suffix(&fk_other_ref_col).0
    );
    assert_ne!(fk_comp, fk_other_ref_col);
    let fk_fallback = auto_pg_ident(ConstraintKind::Fk, "order", &["account_id", "account"]);
    assert_eq!(
        split_hash_suffix(&fk_fallback).0,
        "fk__order__account_id__account"
    );
}

#[test]
fn auto_pg_ident_emits_readable_ck_temporal_nn_names() {
    let ck = auto_ck_ident("room", "max_guests > 0");
    assert_eq!(split_hash_suffix(&ck).0, "ck__room__max_guests_0");
    assert_eq!(split_hash_suffix(&ck).1, "__");
    let ck_complex = auto_ck_ident("room", "  ___LENGTH(Code) >= 1 AND code != ''___  ");
    assert_eq!(
        split_hash_suffix(&ck_complex).0,
        "ck__room__length_code_1_and_code"
    );
    let ck_empty_slug = auto_ck_ident("room", "  >= != () ");
    assert_eq!(split_hash_suffix(&ck_empty_slug).0, "ck__room");
    assert_eq!(split_hash_suffix(&ck_empty_slug).1, "__");
    assert_ne!(
        auto_ck_ident("room", "max_guests > 0"),
        auto_ck_ident("room", "max_guests < 0")
    );

    let tp = auto_temporal_ident("stay", &["room_id"], "during", true);
    assert_eq!(split_hash_suffix(&tp).0, "tp__stay__room_id__during");
    let tu = auto_temporal_ident("stay", &["room_id"], "during", false);
    assert_eq!(split_hash_suffix(&tu).0, "tu__stay__room_id__during");
    let tu_multi = auto_temporal_ident("stay", &["dorm_id", "room_id"], "during", false);
    assert_eq!(
        split_hash_suffix(&tu_multi).0,
        "tu__stay__dorm_id__room_id__during"
    );
    let tu_no_eq = auto_temporal_ident("stay", &[], "during", false);
    assert_eq!(split_hash_suffix(&tu_no_eq).0, "tu__stay__during");
    assert_ne!(tp, tu);

    let nn = auto_nn_ident("room", "code");
    assert_eq!(split_hash_suffix(&nn).0, "nn__room__code");
    assert_eq!(split_hash_suffix(&nn).1, "__");

    assert_eq!(ConstraintKind::Ex.prefix(), "ex");
    assert_eq!("ex".parse::<ConstraintKind>(), Ok(ConstraintKind::Ex));
    assert_eq!(" EX ".parse::<ConstraintKind>(), Ok(ConstraintKind::Ex));
    let ex = auto_pg_ident(ConstraintKind::Ex, "booking", &["room_id", "during"]);
    assert_eq!(split_hash_suffix(&ex).0, "ex__booking__room_id__during");
    assert_eq!(split_hash_suffix(&ex).1, "__");
}

#[test]
fn auto_ix_ident_keeps_options_in_hash_and_columns_in_prefix() {
    let base_ix = auto_ix_ident("order", &["account_id"], &[], false, None, None, None);
    assert_eq!(split_hash_suffix(&base_ix).0, "ix__order__account_id");
    assert_eq!(
        base_ix,
        auto_ix_ident(
            "order",
            &["account_id"],
            &[],
            false,
            None,
            Some("btree"),
            None
        )
    );
    assert_eq!(
        base_ix,
        auto_ix_ident(
            "order",
            &["account_id"],
            &[],
            false,
            None,
            Some("BTREE"),
            Some("")
        )
    );
    let desc_ix = auto_ix_ident("order", &["account_id"], &["DESC"], false, None, None, None);
    let uniq_ix = auto_ix_ident("order", &["account_id"], &[], true, None, None, None);
    let partial_ix = auto_ix_ident(
        "order",
        &["account_id"],
        &[],
        false,
        Some("deleted_at IS NULL"),
        None,
        None,
    );
    let gist_ix = auto_ix_ident(
        "order",
        &["account_id"],
        &[],
        false,
        None,
        Some("gist"),
        None,
    );
    let oc_ix = auto_ix_ident(
        "order",
        &["account_id"],
        &[],
        false,
        None,
        None,
        Some("varchar_pattern_ops"),
    );

    let variants = [base_ix, desc_ix, uniq_ix, partial_ix, gist_ix, oc_ix];
    for v in &variants {
        assert_eq!(split_hash_suffix(v).0, "ix__order__account_id");
        assert_eq!(split_hash_suffix(v).1, "__");
    }
    let unique_set: std::collections::HashSet<&str> = variants.iter().map(String::as_str).collect();
    assert_eq!(unique_set.len(), variants.len());

    let multi_ix = auto_ix_ident(
        "guest",
        &["last_name", "expr_1a2b3c4d"],
        &["DESC", "ASC"],
        true,
        Some("active"),
        Some("gin"),
        Some("gin_trgm_ops"),
    );
    assert_eq!(
        split_hash_suffix(&multi_ix).0,
        "ix__guest__last_name__expr_1a2b3c4d"
    );
}

#[test]
fn auto_ix_ident_with_opclasses_distinguishes_positions_and_preserves_scalar() {
    let scalar = auto_ix_ident(
        "guest",
        &["first_name", "last_name"],
        &[],
        false,
        None,
        None,
        Some("text_pattern_ops"),
    );
    let first_only = auto_ix_ident_with_opclasses(
        "guest",
        &["first_name", "last_name"],
        &[],
        false,
        None,
        None,
        &[Some("text_pattern_ops"), None],
    );
    let second_only = auto_ix_ident_with_opclasses(
        "guest",
        &["first_name", "last_name"],
        &[],
        false,
        None,
        None,
        &[None, Some("text_pattern_ops")],
    );
    let both_same = auto_ix_ident_with_opclasses(
        "guest",
        &["first_name", "last_name"],
        &[],
        false,
        None,
        None,
        &[Some("text_pattern_ops"), Some("text_pattern_ops")],
    );
    let both_swapped = auto_ix_ident_with_opclasses(
        "guest",
        &["first_name", "last_name"],
        &[],
        false,
        None,
        None,
        &[Some("text_pattern_ops"), Some("varchar_pattern_ops")],
    );
    let both_reversed = auto_ix_ident_with_opclasses(
        "guest",
        &["first_name", "last_name"],
        &[],
        false,
        None,
        None,
        &[Some("varchar_pattern_ops"), Some("text_pattern_ops")],
    );
    let none_all = auto_ix_ident_with_opclasses(
        "guest",
        &["first_name", "last_name"],
        &[],
        false,
        None,
        None,
        &[None, Some("   ")],
    );
    let base = auto_ix_ident(
        "guest",
        &["first_name", "last_name"],
        &[],
        false,
        None,
        None,
        None,
    );
    assert_eq!(scalar, first_only);
    assert_eq!(base, none_all);
    let distinct: std::collections::HashSet<&str> = [
        base.as_str(),
        first_only.as_str(),
        second_only.as_str(),
        both_same.as_str(),
        both_swapped.as_str(),
        both_reversed.as_str(),
    ]
    .into_iter()
    .collect();
    assert_eq!(distinct.len(), 6);
}

#[test]
fn auto_pg_ident_clamps_at_63_bytes_with_triple_underscore_and_utf8_safety() {
    // Exactly 63 bytes: "pk__" (4) + 51-byte table + "__" (2) + 6-byte hash = 63
    let exact_table = "a".repeat(51);
    let exact = auto_pk_ident(&exact_table, &["id"]);
    assert_eq!(exact.len(), PG_MAX_IDENT_BYTES);
    let (exact_prefix, exact_sep, _) = split_hash_suffix(&exact);
    assert_eq!(exact_sep, "__");
    assert_eq!(exact_prefix, format!("pk__{exact_table}"));

    // 64 bytes unclamped -> truncated to 54 bytes + "___" + 6-byte hash = 63
    let over_table = "a".repeat(52);
    let over = auto_pk_ident(&over_table, &["id"]);
    assert_eq!(over.len(), PG_MAX_IDENT_BYTES);
    let (over_prefix, over_sep, _) = split_hash_suffix(&over);
    assert_eq!(over_sep, "___");
    assert_eq!(over_prefix.len(), 54);
    assert_eq!(over_prefix, format!("pk__{}", "a".repeat(50)));

    // Truncation landing on `__` trims trailing underscores before `___<h6`
    let boundary_table = "t".repeat(48); // "uq__" (4) + 48 = 52, then "__col" puts "__" at 52..54
    let boundary = auto_uq_ident(&boundary_table, &["col_name"]);
    assert!(boundary.len() <= PG_MAX_IDENT_BYTES);
    let (boundary_prefix, boundary_sep, _) = split_hash_suffix(&boundary);
    assert_eq!(boundary_sep, "___");
    assert!(!boundary_prefix.ends_with('_'));
    assert_eq!(boundary_prefix, format!("uq__{boundary_table}"));

    // Multi-byte UTF-8 character straddling byte 54 backs up to a char boundary
    let emoji_table = format!("{}{}", "🐘".repeat(13), "tail");
    let utf8_clamped = auto_pk_ident(&emoji_table, &["id"]);
    assert!(utf8_clamped.len() <= PG_MAX_IDENT_BYTES);
    let (utf8_prefix, utf8_sep, _) = split_hash_suffix(&utf8_clamped);
    assert_eq!(utf8_sep, "___");
    assert_eq!(utf8_prefix, format!("pk__{}", "🐘".repeat(12)));
    assert_eq!(utf8_clamped.len(), 4 + 48 + 3 + 6);

    // Distinct long inputs sharing a 54-byte prefix produce distinct hashes
    let long_a = auto_uq_ident(&"x".repeat(52), &["col_alpha"]);
    let long_b = auto_uq_ident(&"x".repeat(52), &["col_beta"]);
    assert_eq!(split_hash_suffix(&long_a).0, split_hash_suffix(&long_b).0);
    assert_ne!(long_a, long_b);
}

mod prop {
    use proptest::prelude::*;

    use super::{
        auto_ck_ident, auto_pg_ident, build_readable_prefix, ck_expr_slug, ConstraintKind,
        AUTO_HASH_LEN, PG_MAX_IDENT_BYTES,
    };

    fn arb_kind() -> impl Strategy<Value = ConstraintKind> {
        prop_oneof![
            Just(ConstraintKind::Pk),
            Just(ConstraintKind::Uq),
            Just(ConstraintKind::Fk),
            Just(ConstraintKind::Ix),
            Just(ConstraintKind::Ck),
            Just(ConstraintKind::Tp),
            Just(ConstraintKind::Tu),
            Just(ConstraintKind::Nn),
            Just(ConstraintKind::Ex),
        ]
    }

    proptest! {
        #[test]
        fn auto_pg_ident_respects_63_byte_limit_utf8_delimiter_and_determinism(
            kind in arb_kind(),
            table in "\\PC{0,100}",
            parts in prop::collection::vec("\\PC{0,60}", 0..6),
        ) {
            let part_refs: Vec<&str> = parts.iter().map(String::as_str).collect();
            let ident = auto_pg_ident(kind, &table, &part_refs);
            prop_assert!(ident.len() <= PG_MAX_IDENT_BYTES);
            prop_assert!(ident.starts_with(kind.prefix()));
            prop_assert_eq!(&ident, &auto_pg_ident(kind, &table, &part_refs));

            let hash_start = ident.len() - AUTO_HASH_LEN;
            let hash = &ident[hash_start..];
            prop_assert!(hash.bytes().all(|b| b.is_ascii_lowercase()));

            let readable = build_readable_prefix(kind, &table, &part_refs);
            if readable.len() + 2 + AUTO_HASH_LEN <= PG_MAX_IDENT_BYTES {
                let expected = format!("{readable}__{hash}");
                prop_assert_eq!(&ident, &expected);
            } else {
                let before_hash = &ident[..hash_start];
                prop_assert!(before_hash.ends_with("___"));
                let trimmed_prefix = &before_hash[..before_hash.len() - 3];
                prop_assert!(!trimmed_prefix.ends_with('_'));
                prop_assert!(trimmed_prefix.len() <= PG_MAX_IDENT_BYTES - 9);
                prop_assert!(readable.starts_with(trimmed_prefix));
            }
        }

        #[test]
        fn auto_pg_ident_separates_distinct_snake_inputs(
            kind in arb_kind(),
            table in "[a-z][a-z0-9_]{0,30}",
            col_a in "[a-z][a-z0-9_]{0,20}",
            col_b in "[a-z][a-z0-9_]{0,20}",
        ) {
            prop_assume!(col_a != col_b);
            let id_a = auto_pg_ident(kind, &table, &[col_a.as_str()]);
            let id_b = auto_pg_ident(kind, &table, &[col_b.as_str()]);
            prop_assert_ne!(id_a, id_b);
        }

        #[test]
        fn auto_ck_ident_slug_is_clean_ascii_snake(
            table in "[a-z][a-z0-9_]{0,20}",
            expr in "\\PC{0,120}",
        ) {
            let slug = ck_expr_slug(&expr);
            prop_assert!(slug.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_'));
            prop_assert!(!slug.starts_with('_'));
            prop_assert!(!slug.ends_with('_'));
            prop_assert!(!slug.contains("__"));

            let ident = auto_ck_ident(&table, &expr);
            let expected_prefix = format!("ck__{table}");
            prop_assert!(ident.len() <= PG_MAX_IDENT_BYTES);
            prop_assert!(ident.starts_with(&expected_prefix));
        }
    }
}
