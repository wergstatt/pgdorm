//! Single-source metadata table for probe-safe PostgreSQL 18/19 built-in functions.
//!
//! Unifies volatility safety (`volatility.rs`), aggregate/SRF classification (`extract.rs`),
//! 3-valued nullability (`nullability.rs`), and Python-side built-in guardrails so none can drift.
//!
//! Deliberately excluded from `BUILTIN_FUNC_TABLE` (unsafe for shadow probes — marked `unprobeable`):
//! - `VOLATILE` functions (`random`, `random_normal`, `array_shuffle`, `array_sample`, `uuidv4`,
//!   `uuidv7`, `gen_random_uuid`, `clock_timestamp`, `timeofday`, `nextval`, `currval`, `setval`,
//!   `lastval`, `set_config`, `pg_notify`, `pg_sleep`, advisory locks, session mutators, etc.).
//! - `DECEPTIVE_STABLE_BUILTINS`: functions marked `STABLE` (or mixed `IMMUTABLE`/`VOLATILE`)
//!   in `pg_proc` that mutate state, allocate XIDs, advance between statements, or inspect
//!   probe-mutated session state.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BuiltinKind {
    Scalar,
    Aggregate,
    Window,
    SetReturning,
}

impl BuiltinKind {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Scalar => "scalar",
            Self::Aggregate => "aggregate",
            Self::Window => "window",
            Self::SetReturning => "set_returning",
        }
    }

    pub fn from_key(key: &str) -> Option<Self> {
        match key {
            "scalar" => Some(Self::Scalar),
            "aggregate" => Some(Self::Aggregate),
            "window" => Some(Self::Window),
            "set_returning" => Some(Self::SetReturning),
            _ => None,
        }
    }
}

/// 3-state volatility matching PostgreSQL `pg_proc.provolatile` across all non-internal overloads.
///
/// Every entry in `BUILTIN_FUNC_TABLE` has zero `VOLATILE` overloads. Distinguishing
/// `MixedImmutableStable` (e.g. `length(text)` vs `length(bytea, name)`, `to_tsvector(regconfig, text)`
/// vs `to_tsvector(text)`) avoids false rejections in `IMMUTABLE` routines while still rejecting
/// pure-`Stable` functions like `now()` or `current_setting()`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BuiltinVolatility {
    /// Every non-internal overload is `IMMUTABLE` (`provolatile = 'i'`).
    Immutable,
    /// Has both `IMMUTABLE` and `STABLE` overloads (zero `VOLATILE`).
    MixedImmutableStable,
    /// Every non-internal overload is `STABLE` (`provolatile = 's'`).
    Stable,
}

impl BuiltinVolatility {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Immutable => "immutable",
            Self::MixedImmutableStable => "mixed_immutable_stable",
            Self::Stable => "stable",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum NullabilityRule {
    /// Never returns `NULL` (even on empty input or `NULL` arguments).
    NeverNull,
    /// Strict scalar/window: returns `NULL` iff any argument can be `NULL`.
    Strict,
    /// Ignores `NULL`s: returns `NULL` iff ALL arguments can be `NULL` (`coalesce`, `greatest`, `least`, `array_cat`).
    AllArgsNullable,
    /// Returns `NULL` iff the first argument can be `NULL` (`concat_ws`, `format`, `string_to_array`).
    FirstArgNullable,
    /// Can return `NULL` even when all arguments are `NOT NULL` (aggregates, empty-array inspectors, catalog lookups, etc.).
    AlwaysCanBeNull,
}

impl NullabilityRule {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::NeverNull => "never_null",
            Self::Strict => "strict",
            Self::AllArgsNullable => "all_args_nullable",
            Self::FirstArgNullable => "first_arg_nullable",
            Self::AlwaysCanBeNull => "always_can_be_null",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BuiltinFuncMeta {
    pub name: &'static str,
    pub kind: BuiltinKind,
    pub volatility: BuiltinVolatility,
    pub nullability: NullabilityRule,
}

const fn scalar(
    name: &'static str,
    volatility: BuiltinVolatility,
    nullability: NullabilityRule,
) -> BuiltinFuncMeta {
    BuiltinFuncMeta {
        name,
        kind: BuiltinKind::Scalar,
        volatility,
        nullability,
    }
}

const fn agg(
    name: &'static str,
    volatility: BuiltinVolatility,
    nullability: NullabilityRule,
) -> BuiltinFuncMeta {
    BuiltinFuncMeta {
        name,
        kind: BuiltinKind::Aggregate,
        volatility,
        nullability,
    }
}

const fn window(
    name: &'static str,
    volatility: BuiltinVolatility,
    nullability: NullabilityRule,
) -> BuiltinFuncMeta {
    BuiltinFuncMeta {
        name,
        kind: BuiltinKind::Window,
        volatility,
        nullability,
    }
}

const fn srf(name: &'static str, volatility: BuiltinVolatility) -> BuiltinFuncMeta {
    BuiltinFuncMeta {
        name,
        kind: BuiltinKind::SetReturning,
        volatility,
        nullability: NullabilityRule::AlwaysCanBeNull,
    }
}

/// Strictly sorted (`&str` ascending) PostgreSQL functions marked `STABLE` (or mixed `i`/`v`)
/// in `pg_proc` that are UNSAFE for shadow coverage probes because they mutate transaction state,
/// allocate XIDs, advance between statements, inspect probe-mutated session state, or have a
/// `VOLATILE` overload.
pub const DECEPTIVE_STABLE_BUILTINS: &[&str] = &[
    "pg_current_snapshot",
    "pg_current_xact_id",
    "pg_current_xact_id_if_assigned",
    "pg_cursor",
    "pg_prepared_statement",
    "statement_timestamp",
    "ts_rewrite",
    "txid_current",
    "txid_current_if_assigned",
    "txid_current_snapshot",
];

/// Strictly sorted (`&str` ascending) session-state-mutating functions forbidden in `pg.func()`
/// because pooled connections skip per-checkout `RESET ALL` / `DISCARD ALL`.
///
/// `is_session_mutating_builtin` also matches the `lo_` prefix (all large-object descriptors).
/// `set_config` is validated separately so transaction-local `set_config(k, v, true)` remains allowed.
pub const SESSION_MUTATING_BUILTINS: &[&str] = &[
    "dblink_connect",
    "dblink_connect_u",
    "dblink_disconnect",
    "loread",
    "lowrite",
    "pg_advisory_lock",
    "pg_advisory_lock_shared",
    "pg_advisory_unlock",
    "pg_advisory_unlock_all",
    "pg_advisory_unlock_shared",
    "pg_replication_origin_session_reset",
    "pg_replication_origin_session_setup",
    "pg_try_advisory_lock",
    "pg_try_advisory_lock_shared",
    "setseed",
];

/// Strictly sorted (`name` ascending) metadata table for side-effect-free PostgreSQL 18/19 built-ins.
mod table_a_l;
mod table_m_z;
#[cfg(test)]
mod tests;

use table_a_l::BUILTIN_TABLE_A_L;
use table_m_z::BUILTIN_TABLE_M_Z;

const BUILTIN_TABLE_LEN: usize = BUILTIN_TABLE_A_L.len() + BUILTIN_TABLE_M_Z.len();
const BUILTIN_TABLE_BUF: [BuiltinFuncMeta; BUILTIN_TABLE_LEN] = {
    let mut out = [BUILTIN_TABLE_A_L[0]; BUILTIN_TABLE_LEN];
    let mut i = 0;
    while i < BUILTIN_TABLE_A_L.len() {
        out[i] = BUILTIN_TABLE_A_L[i];
        i += 1;
    }
    let mut j = 0;
    while j < BUILTIN_TABLE_M_Z.len() {
        out[BUILTIN_TABLE_A_L.len() + j] = BUILTIN_TABLE_M_Z[j];
        j += 1;
    }
    out
};

/// Strictly sorted (`name` ascending) metadata table for side-effect-free PostgreSQL 18/19 built-ins.
pub const BUILTIN_FUNC_TABLE: &[BuiltinFuncMeta] = &BUILTIN_TABLE_BUF;

fn normalize_pg_catalog_name(raw_name: &str) -> Option<std::borrow::Cow<'_, str>> {
    let lower = if raw_name.bytes().any(|b| b.is_ascii_uppercase()) {
        std::borrow::Cow::Owned(raw_name.to_ascii_lowercase())
    } else {
        std::borrow::Cow::Borrowed(raw_name)
    };
    let stripped = match &lower {
        std::borrow::Cow::Borrowed(s) => {
            let base = s.strip_prefix("pg_catalog.").unwrap_or(s);
            if base.contains('.') {
                return None;
            }
            std::borrow::Cow::Borrowed(base)
        }
        std::borrow::Cow::Owned(s) => {
            let base = s.strip_prefix("pg_catalog.").unwrap_or(s.as_str());
            if base.contains('.') {
                return None;
            }
            std::borrow::Cow::Owned(base.to_owned())
        }
    };
    Some(stripped)
}

/// Binary-search `BUILTIN_FUNC_TABLE` for an unqualified or `pg_catalog.`-qualified built-in name.
pub fn lookup_builtin(raw_name: &str) -> Option<&'static BuiltinFuncMeta> {
    let base = normalize_pg_catalog_name(raw_name)?;
    BUILTIN_FUNC_TABLE
        .binary_search_by_key(&base.as_ref(), |m| m.name)
        .ok()
        .map(|idx| &BUILTIN_FUNC_TABLE[idx])
}

/// Returns `true` if `raw_name` is a deceptively `STABLE` (or mixed `i`/`v`) PG built-in trap.
pub fn is_deceptive_stable_builtin(raw_name: &str) -> bool {
    let Some(base) = normalize_pg_catalog_name(raw_name) else {
        return false;
    };
    DECEPTIVE_STABLE_BUILTINS
        .binary_search(&base.as_ref())
        .is_ok()
}

/// Returns `true` if `raw_name` mutates session state across pooled connections.
///
/// Matches the final bare identifier after any schema prefix (so contrib `public.dblink_connect`
/// or `extensions.dblink_connect` are caught) as well as all `lo_*` large-object descriptors.
pub fn is_session_mutating_builtin(raw_name: &str) -> bool {
    let base = raw_name
        .rsplit('.')
        .next()
        .unwrap_or(raw_name)
        .to_ascii_lowercase();
    base.starts_with("lo_")
        || SESSION_MUTATING_BUILTINS
            .binary_search(&base.as_str())
            .is_ok()
}
