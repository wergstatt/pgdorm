//! Unit tests for built-in function metadata tables and lookups.

use super::{
    agg, is_deceptive_stable_builtin, is_session_mutating_builtin, lookup_builtin, scalar, srf,
    window, BuiltinKind, BuiltinVolatility, NullabilityRule, BUILTIN_FUNC_TABLE,
    DECEPTIVE_STABLE_BUILTINS, SESSION_MUTATING_BUILTINS,
};

#[test]
fn builtin_tables_are_strictly_sorted_disjoint_and_consistent() {
    // Exercise const constructors at runtime so llvm-cov instruments them.
    assert_eq!(
        scalar("abs", BuiltinVolatility::Immutable, NullabilityRule::Strict).kind,
        BuiltinKind::Scalar
    );
    assert_eq!(
        agg(
            "count",
            BuiltinVolatility::Immutable,
            NullabilityRule::NeverNull
        )
        .kind,
        BuiltinKind::Aggregate
    );
    assert_eq!(
        window(
            "ntile",
            BuiltinVolatility::Immutable,
            NullabilityRule::Strict
        )
        .kind,
        BuiltinKind::Window
    );
    assert_eq!(
        srf("unnest", BuiltinVolatility::Immutable).nullability,
        NullabilityRule::AlwaysCanBeNull
    );

    assert_eq!(BUILTIN_FUNC_TABLE.len(), 562);
    assert_eq!(DECEPTIVE_STABLE_BUILTINS.len(), 10);
    assert_eq!(SESSION_MUTATING_BUILTINS.len(), 15);

    for pair in BUILTIN_FUNC_TABLE.windows(2) {
        assert!(
            pair[0].name < pair[1].name,
            "BUILTIN_FUNC_TABLE out of order or duplicate: {:?} >= {:?}",
            pair[0].name,
            pair[1].name
        );
    }
    for pair in DECEPTIVE_STABLE_BUILTINS.windows(2) {
        assert!(
            pair[0] < pair[1],
            "DECEPTIVE_STABLE_BUILTINS out of order or duplicate: {:?} >= {:?}",
            pair[0],
            pair[1]
        );
    }
    for pair in SESSION_MUTATING_BUILTINS.windows(2) {
        assert!(
            pair[0] < pair[1],
            "SESSION_MUTATING_BUILTINS out of order or duplicate: {:?} >= {:?}",
            pair[0],
            pair[1]
        );
    }

    // Pairwise disjointness across all three tables.
    for &name in DECEPTIVE_STABLE_BUILTINS {
        assert!(
            lookup_builtin(name).is_none(),
            "deceptive stable `{name}` must not be in BUILTIN_FUNC_TABLE"
        );
        assert!(
            !is_session_mutating_builtin(name),
            "deceptive stable `{name}` must not be in SESSION_MUTATING_BUILTINS"
        );
    }
    for &name in SESSION_MUTATING_BUILTINS {
        assert!(
            lookup_builtin(name).is_none(),
            "session mutator `{name}` must not be in BUILTIN_FUNC_TABLE"
        );
        assert!(
            !is_deceptive_stable_builtin(name),
            "session mutator `{name}` must not be in DECEPTIVE_STABLE_BUILTINS"
        );
    }

    // Aggregate and SRF nullability invariants.
    for meta in BUILTIN_FUNC_TABLE {
        match meta.kind {
            BuiltinKind::Aggregate => assert!(
                matches!(
                    meta.nullability,
                    NullabilityRule::NeverNull | NullabilityRule::AlwaysCanBeNull
                ),
                "aggregate `{}` must be NeverNull or AlwaysCanBeNull",
                meta.name
            ),
            BuiltinKind::SetReturning => assert_eq!(
                meta.nullability,
                NullabilityRule::AlwaysCanBeNull,
                "SRF `{}` must be AlwaysCanBeNull",
                meta.name
            ),
            BuiltinKind::Scalar | BuiltinKind::Window => {}
        }
    }

    // `ntile` soundness fix (proisstrict = true, pronargs = 1).
    let ntile = lookup_builtin("ntile").unwrap();
    assert_eq!(ntile.kind, BuiltinKind::Window);
    assert_eq!(ntile.volatility, BuiltinVolatility::Immutable);
    assert_eq!(ntile.nullability, NullabilityRule::Strict);

    // Dead `isnan` stays excluded.
    assert!(lookup_builtin("isnan").is_none());
}

#[test]
fn lookup_and_classification_helpers_handle_schemas_case_and_as_str() {
    assert_eq!(BuiltinKind::Scalar.as_str(), "scalar");
    assert_eq!(BuiltinKind::Aggregate.as_str(), "aggregate");
    assert_eq!(BuiltinKind::Window.as_str(), "window");
    assert_eq!(BuiltinKind::SetReturning.as_str(), "set_returning");

    assert_eq!(BuiltinVolatility::Immutable.as_str(), "immutable");
    assert_eq!(
        BuiltinVolatility::MixedImmutableStable.as_str(),
        "mixed_immutable_stable"
    );
    assert_eq!(BuiltinVolatility::Stable.as_str(), "stable");

    assert_eq!(NullabilityRule::NeverNull.as_str(), "never_null");
    assert_eq!(NullabilityRule::Strict.as_str(), "strict");
    assert_eq!(
        NullabilityRule::AllArgsNullable.as_str(),
        "all_args_nullable"
    );
    assert_eq!(
        NullabilityRule::FirstArgNullable.as_str(),
        "first_arg_nullable"
    );
    assert_eq!(
        NullabilityRule::AlwaysCanBeNull.as_str(),
        "always_can_be_null"
    );

    assert!(lookup_builtin("PG_CATALOG.LOWER").is_some());
    assert!(lookup_builtin("has_database_privilege").is_some());
    assert!(lookup_builtin("other_schema.lower").is_none());

    assert!(is_deceptive_stable_builtin("statement_timestamp"));
    assert!(is_deceptive_stable_builtin(
        "PG_CATALOG.TXID_CURRENT_SNAPSHOT"
    ));
    assert!(!is_deceptive_stable_builtin("custom.statement_timestamp"));
    assert!(!is_deceptive_stable_builtin("now"));

    assert!(is_session_mutating_builtin("loread"));
    assert!(is_session_mutating_builtin("LOWRITE"));
    assert!(is_session_mutating_builtin("lo_open"));
    assert!(is_session_mutating_builtin("pg_catalog.lo_unlink"));
    assert!(is_session_mutating_builtin("public.dblink_connect"));
    assert!(is_session_mutating_builtin("extensions.dblink_connect_u"));
    assert!(is_session_mutating_builtin(
        "pg_replication_origin_session_setup"
    ));
    assert!(is_session_mutating_builtin("setseed"));
    assert!(!is_session_mutating_builtin("lower"));
    assert!(!is_session_mutating_builtin("set_config"));
}
