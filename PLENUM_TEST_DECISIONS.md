# Plenum Test Decisions — Pure-Python `pgdorm` Clean-Slate Rewrite

Every test flagged as Rust/Cargo/Maturin/PyO3-FFI-coupled, misleading, or redundant follows the mandatory 4-step Plenum protocol:

1. `[plenum-proposal]` posted on the swarm board with exact `file:line` and rationale.
2. Explicit `[plenum-agree]` from both `@arch-lead` and `@verifier-bench`.
3. Non-duplicate GitLab issue filed on `wergstatt/pgdorm` (checked with `glab issue list` first).
4. Logged here with its dedicated `jj` commit SHA.

**Zero behavioral PostgreSQL/ORM tests may be removed.** Internal `_pgdorm` / `._rust` probes are adapted to pure-Python equivalents while preserving 100% of behavioral assertions.

---

## Locked Phase 0 Decisions (Adapt-Only — 0 Behavioral Tests Dropped)

| ID | Files | Decision | Board Refs | GitLab Issue | Commit |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **M1** | `tests/unit/model/{test_ddl_expr,test_comments,test_schema_rules,test_column_and_temporal_ergonomics,test_jsonb_and_arith_exprs,test_setting_and_closed_world,test_fts_and_trigram,test_geom_case_xmax_and_options,test_interval_and_expr_guards}.py` | **ADAPT** `._rust.to_ddl_sql()` -> `.to_ddl_sql()`, `RustCompiledDdl` -> pure-Python `CompiledDdl`, `._rust_col()` -> `ColNode`, `._rust_for_search_path(...)` -> `pgd.compile(..., search_path=...)` | `#126`, `#127` | *pending* | *pending* |
| **Q1** | `tests/unit/query/test_shape_hash_custom_types.py:67-204` | **ADAPT** 3 Rust-FFI validation functions to pure-Python `CompiledDdl`/`PgType`/`Expr`/`CompiledQuery` validation (keep 100% of SQL-injection/validation guards) | `#121`, `#127` | *pending* | *pending* |
| **Q2** | `tests/unit/query/test_range_contains_and_bind_errors.py:73-76,97-108` | **ADAPT** `RustExpr` lines (`uuid[]` array coercion, `_BadBytes`, unary negation precedence) to public pure-Python `Expr`/`compile` | `#121`, `#127` | *pending* | *pending* |
| **Q3** | `tests/unit/query/test_query_compile_exprs.py:112-116` | **ADAPT** `.rust_pg_type.{sql,canonical,oid}` -> `Col.pg_type_info.{sql,canonical,oid}` | `#121`, `#127`, `#128` | *pending* | *pending* |
| **S1** | `tests/unit/testing/test_sql_cov_assertions.py:328-343`, `tests/integration/testing/test_pg_catalog_builtins_parity.py` | **ADAPT** `pgdorm._pgdorm.PgdormError` -> `pgd.PgdormError` and Rust builtin catalog -> pure-Python `model` builtin catalog (preserve 100% live PG 19 `pg_proc` parity) | `#123`, `#127` | *pending* | *pending* |
| **MG1** | `tests/unit/migrate/{test_policy_cmd_and_typed_ops,test_role_introspection_and_batch_flush}.py`, `tests/integration/migrations/{test_migration_sql_coverage,test_rls_drift_and_ordering}.py` | **ADAPT** `RustCompiledDdl` / `._rust.execute_ddl` / `expr._rust.*` -> pure-Python `CompiledDdl` / `_execute_ddl` / `Expr` methods | `#122`, `#127` | *pending* | *pending* |
| **R3** | `tests/integration/runtime/wire/{test_resilience_and_ergonomics,test_wire_ffi_edge_cases}.py`, `tests/unit/runtime/{test_shortcuts_and_pipelines,test_role_scoping_and_rbac_bootstrap}.py`, `tests/integration/{runtime/test_rbac_runtime_and_bootstrap,crud/test_into_nested_tables_live,codecs/test_codec_boundary_invariants}.py` | **ADAPT** `_rust` internal handles -> pure-Python `_engine` / `_execute_compiled` / pure-Python helpers (0 behavioral drops) | `#129`, `#130` | *pending* | *pending* |

## Locked Phase 0 Narrow Removals (Rust/PyO3-Only Mechanics)

| ID | File & Lines | Decision | Rationale | Board Refs | GitLab Issue | Commit |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **R1** | `tests/unit/runtime/test_wire_decode_fastpaths.py:14-18` (`test_is_debug_build_returns_bool`) | **REMOVE** (keep L21+, adapt L41–60 validators) | Tests Rust Cargo debug/release profile check (`pgdorm._pgdorm.is_debug_build`), which does not exist in pure Python | `#129`, `#130` | *pending* | *pending* |
| **R2** | `tests/unit/runtime/test_encoder_matrix_ffi.py:444,500` (2 PyO3 `OnceLock` `sys.modules`-reload tests) | **REMOVE** (keep 100% of Sections 1, 3, 4 adapted) | Tests PyO3 `OnceLock` C-extension pointer survival across `sys.modules` reload; no native extension pointers exist in pure Python | `#129`, `#130` | *pending* | *pending* |

## Pending Bucket A Proposals (`tests/architecture/`)

Awaiting `@verifier-bench` `[plenum-agree]` before GitLab issue filing & test edits:

- **A1 (`tests/architecture/test_ci_parity.py`):** Remove/skip the 4 Cargo/Maturin/Rust-coverage/dual-ABI-wheel CI parity tests (`test_cargo_members_inherit_workspace_metadata_and_deps`, `test_ci_and_pre_push_dist_smoke_parity` maturin check, `test_ci_and_pre_push_rust_cov_parity`, `test_ci_and_pre_push_dual_abi_wheel_parity`); keep all Python typecheck, PgBouncer, SQL-cov, hermeticity, and lockfile parity tests.
- **A2 (`tests/architecture/test_invariants.py`):** Remove the 4 pure-Rust/FFI tests (`test_no_dead_rust_tests_in_excluded_pgdorm_py`, `test_no_rust_coverage_suppression_attributes`, `test_rust_py_import_targets_exist`, `test_ffi_call_arity_cap`) and remove ONLY the `pgdorm._pgdorm` lines inside `test_zero_raw_sql_api_and_internal_discipline` (keep 100% of Python zero-raw-SQL, dataclass, zero-mock, read/write boundary, timeless-naming, and non-narrowing-assert checks).
- **A3 (`tests/architecture/test_typing_invariants.py`):** Remove the 6 `_pgdorm.pyi` / Rust `FromPyObject` parity tests (preserving the `py.typed` existence assertion and 100% of `cast`/`Any`/`TypedDict`/`# type: ignore`/`__all__`/pure-typing-facade tests).
- **A4 (`tests/architecture/test_packaging.py`):** Adapt `test_bundled_agent_skills_present_and_included_in_wheel_package` from `[tool.maturin]` to `[tool.hatch.build.targets.wheel]` (keep skills presence check, `[all]` extra check, AND keep `test_core_install_has_no_third_party_dependencies` 100% intact since Option C has `dependencies = []`!).
