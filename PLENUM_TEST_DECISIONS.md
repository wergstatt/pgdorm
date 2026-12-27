# Plenum Test Decisions — Pure-Python `pgdorm` Clean-Slate Rewrite

Every test flagged as Rust/Cargo/Maturin/PyO3-FFI-coupled, misleading, or redundant follows the mandatory 4-step Plenum protocol:

1. `[plenum-proposal]` posted on the swarm board with exact `file:line` and rationale.
2. Explicit `[plenum-agree]` from both `@arch-lead` and `@verifier-bench`.
3. Non-duplicate GitLab issue filed on `wergstatt/pgdorm` (`#353`: https://gitlab.com/wergstatt/pgdorm/-/work_items/353).
4. Logged here with its dedicated `jj` commit SHA.

**Zero behavioral PostgreSQL/ORM tests were removed.** Only Rust/Cargo/Maturin/PyO3-only mechanics (`A1`–`A4`, `R1`–`R2`) were removed or re-targeted to `hatchling`; all 24 behavioral test files in Bucket B (`M1`, `Q1`–`Q3`, `S1`, `MG1`, `R3`) were adapted to pure-Python public/internal facades preserving 100% of behavioral assertions.

---

## Applied Bucket A Decisions (`tests/architecture/`)

| ID | File & Scope | Decision | Rationale | Board Refs | GitLab Issue | Commit |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **A1** | `tests/architecture/test_ci_parity.py` (`test_cargo_members_inherit_workspace_metadata_and_deps`, `maturin sdist` line, `test_ci_and_pre_push_rust_cov_parity`, `test_ci_and_pre_push_dual_abi_wheel_parity`) | **REMOVE / ADAPT** (keep all Python typecheck, PgBouncer, SQL-cov, hermeticity, and lockfile checks) | Pure-Python rewrite has no `Cargo.toml`, `maturin`, Rust coverage, or dual PyO3 ABI wheels | `#124`, `#131`, `#133` | `#353` | `znvlolnm` (`fe4fd4eb`) |
| **A2** | `tests/architecture/test_invariants.py` (`test_ffi_call_arity_cap`, `test_no_dead_rust_tests_in_excluded_pgdorm_py`, `test_no_rust_coverage_suppression_attributes`, `test_rust_py_import_targets_exist`, and `pgdorm._pgdorm` lines in `test_zero_raw_sql_api_and_internal_discipline`) | **REMOVE / ADAPT** (keep 100% of Python zero-raw-SQL, dataclass, zero-mock, read/write boundary, timeless-naming, and non-narrowing-assert checks) | Pure-Python rewrite has no `crates/` or `_pgdorm` Rust extension | `#124`, `#131`, `#133` | `#353` | `znvlolnm` (`fe4fd4eb`) |
| **A3** | `tests/architecture/test_typing_invariants.py` (6 `_pgdorm.pyi` / Rust `FromPyObject` parity tests) | **REMOVE** (preserve PEP 561 `py.typed` check + 100% of `cast`/`Any`/`TypedDict`/`# type: ignore`/`__all__`/pure-typing-facade checks) | Pure-Python rewrite has no `_pgdorm.pyi` extension stub or Rust `FromPyObject` structs | `#124`, `#131`, `#133` | `#353` | `znvlolnm` (`fe4fd4eb`) |
| **A4** | `tests/architecture/test_packaging.py` (`test_bundled_agent_skills_present_and_included_in_wheel_package` `[tool.maturin]` -> `[tool.hatch.build.targets.wheel]`) | **ADAPT** (keep skills presence, `[all]` extra, and `dependencies == []` untouched) | Pure-Python rewrite packages with `hatchling` (`dependencies = []` preserved via Option C native wire engine) | `#124`, `#131`, `#133` | `#353` | `znvlolnm` (`fe4fd4eb`) |

---

## Applied Narrow Removals (Rust/PyO3-Only Mechanics)

| ID | File & Lines | Decision | Rationale | Board Refs | GitLab Issue | Commit |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **R1** | `tests/unit/runtime/test_wire_decode_fastpaths.py:14-18` (`test_is_debug_build_returns_bool`) + `bench/metrics.py` graceful fallback | **REMOVE** (keep L21+, adapt L41–60 validators to `pgdorm.model`) | Tests Rust Cargo debug/release profile check (`pgdorm._pgdorm.is_debug_build`), which does not exist in pure Python | `#129`, `#130`, `#131` | `#353` | `nmqqtxvq` (`10ac6a46`) |
| **R2** | `tests/unit/runtime/test_encoder_matrix_ffi.py:444,500` (2 PyO3 `OnceLock` `sys.modules`-reload tests) | **REMOVE** (keep 100% of Sections 1, 3, 4 adapted to pure-Python `model`/`query._internal`/`runtime`) | Tests PyO3 `OnceLock` C-extension pointer survival across `sys.modules` reload; no native extension pointers exist in pure Python | `#129`, `#130`, `#131` | `#353` | `nmqqtxvq` (`10ac6a46`) |

---

## Applied Bucket B Decisions (Adapt-Only — 0 Behavioral Tests Dropped)

| ID | Files | Decision | Board Refs | GitLab Issue | Commit |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **M1** | `tests/unit/model/{test_ddl_expr,test_comments,test_schema_rules,test_column_and_temporal_ergonomics,test_jsonb_and_arith_exprs,test_setting_and_closed_world,test_fts_and_trigram,test_geom_case_xmax_and_options,test_interval_and_expr_guards}.py` | **ADAPT** `._rust.to_ddl_sql()` -> `.to_ddl_sql()`, `RustCompiledDdl` -> pure-Python `CompiledDdl`, `._rust_col()` -> `._as_expr_node()`, `._rust_for_search_path(...)` -> `pgd.compile(..., search_path=...)` | `#126`, `#127`, `#131` | `#353` | `nmqqtxvq` (`10ac6a46`) |
| **Q1** | `tests/unit/query/test_shape_hash_custom_types.py:67-204` | **ADAPT** 3 validation functions to pure-Python `CompiledDdl`/`PgType`/`Expr`/`WindowFrame` validation (keep 100% of SQL-injection/validation guards) | `#121`, `#127`, `#131` | `#353` | `nmqqtxvq` (`10ac6a46`) |
| **Q2** | `tests/unit/query/test_range_contains_and_bind_errors.py:73-76,97-108` & `tests/unit/query/test_row_lock_validation.py:60-65` | **ADAPT** `RustExpr` lines (`uuid[]` array coercion, `_BadBytes`, unary negation precedence, `contains_aggregate`/`contains_window`) to public pure-Python `Expr`/`compile` | `#121`, `#124`, `#127`, `#131` | `#353` | `nmqqtxvq` (`10ac6a46`) |
| **Q3** | `tests/unit/query/test_query_compile_exprs.py:112-116` | **ADAPT** `.rust_pg_type.{sql,canonical,oid}` -> `Col.pg_type_info.{sql,canonical,oid}` | `#121`, `#127`, `#128`, `#131` | `#353` | `nmqqtxvq` (`10ac6a46`) |
| **Q4** | `tests/unit/query/test_prepared_bind_and_system_cols.py:100` | **ADAPT** PyO3 `Vec<String>` `["BIGINT", "TEXT"]` -> `("BIGINT", "TEXT")` matching `CompiledQuery.param_types: tuple[str, ...]` | `#201`, `#202`, `#205` | `#353` | `konltklx` (`9b23d443`) |
| **S1** | `tests/unit/testing/test_sql_cov_assertions.py:328-343`, `tests/integration/testing/test_pg_catalog_builtins_parity.py` | **ADAPT** `pgdorm._pgdorm.PgdormError` -> `pgd.PgdormError` and Rust builtin catalog -> `pgdorm.model` builtin catalog (`BuiltinFunc`, preserving 100% live PG 19 `pg_proc` parity) | `#123`, `#127`, `#131` | `#353` | `nmqqtxvq` (`10ac6a46`) |
| **MG1** | `tests/unit/migrate/{test_policy_cmd_and_typed_ops,test_role_introspection_and_batch_flush}.py`, `tests/integration/migrations/{test_migration_sql_coverage,test_rls_drift_and_ordering}.py` | **ADAPT** `RustCompiledDdl` / `._rust.execute_ddl` / `expr._rust.*` -> pure-Python `CompiledDdl` / `pgdm.apply_ddl` / `pgdm.execute_step` / `Expr` methods | `#122`, `#127`, `#131`, `#205` | `#353` | `nmqqtxvq`, `ulxwvzrm`, `konltklx` |
| **R3** | `tests/integration/runtime/wire/{test_resilience_and_ergonomics,test_wire_ffi_edge_cases}.py`, `tests/unit/runtime/{test_shortcuts_and_pipelines,test_role_scoping_and_rbac_bootstrap}.py`, `tests/integration/{runtime/test_rbac_runtime_and_bootstrap,crud/test_into_nested_tables_live,codecs/test_codec_boundary_invariants}.py` | **ADAPT** `_rust` internal handles -> pure-Python `_engine` / `_execute_compiled` / `TraceRecorder` / `CompiledDdl` / `.to_ddl_sql()` (0 behavioral drops) | `#129`, `#130`, `#131` | `#353` | `nmqqtxvq` (`10ac6a46`) |
