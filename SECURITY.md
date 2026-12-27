# Security Policy

## Supported Versions

During `0.x` pre-1.0 development, security fixes target the latest minor release on `main` (and any active `release/X.Y` maintenance branch once `1.0` ships).

| Requirement | Supported |
| :--- | :--- |
| `pgdorm` release | Latest `0.x` minor release (older `0.x` releases are not backported) |
| PostgreSQL | 18+ (19+ capability-gated) |
| Python | 3.14+ (standard & free-threaded `3.15t`) |

## Reporting a Vulnerability

Please **do not** disclose security vulnerabilities in public issues or Merge Requests.

Instead, report vulnerabilities privately via one of:

1. Opening a **Confidential Issue** at [`https://gitlab.com/wergstatt/pgdorm/-/issues/new`](https://gitlab.com/wergstatt/pgdorm/-/issues/new) (check **Turn on confidentiality**).
2. Emailing `jan.wergula@posteo.de` with `[SECURITY] pgdorm:` in the subject line.

Please include:

- A minimal reproduction (schema, query, or wire-protocol input),
- Affected `pgdorm.__version__`, Python version, and PostgreSQL version,
- Potential impact (e.g. SQL injection, RLS bypass, wire framing corruption, DoS).

### Response & Disclosure SLA

We aim to acknowledge reports within **72 hours**, complete initial triage within **5 business days**, and coordinate a fix and advisory before public disclosure.

## Security Architecture & Guarantees

`pgdorm` is engineered with structural SQL-injection resistance as a core invariant:

- **Zero Raw SQL Execution Surface**: Public raw SQL escape hatches (`query_raw`, `execute_raw`, `pgd.sql`, `pgd.raw`, `pgd.RunSql`) do not exist and are prohibited by AST lint gates.
- **Typed AST, PEP 750 SQL Templates & Parameterized Binary Wire Protocol**: Every query, expression, window frame offset, and DML statement is compiled from a typed pure-Python AST (`pgdorm.query._compile`, using `_sql_fmt.py` PEP 750 `t"..."` templates that reject untagged raw interpolations) and sent over `psycopg` / `libpq` PostgreSQL v3 extended query pipelines (`pgdorm.runtime._exec`) with strictly out-of-band `$1..$N` typed bind parameters.
- **Strict Lexical Validation & Identifier Quoting**:
  - Custom PostgreSQL type names (`pgd.CustomType`) and typmods are validated against a strict grammar (`validate_custom_pg_type`).
  - Custom infix operators (`InfixOp`) enforce PostgreSQL §4.1.3 lexical operator rules (`validate_pg_operator`), rejecting comment tokens (`--`, `/*`, `*/`), quotes, whitespace, and keywords.
  - Index storage parameters (`Index(..., with_=...)`) validate keys and scalar values (`validate_storage_param`) before DDL emission.
  - Identifiers are deterministically clamped to PostgreSQL's 63-byte `NAMEDATALEN - 1` limit (`clamp_pg_ident`) and double-quoted (`quote_ident`) whenever they are not safe lowercase unquoted identifiers.
- **Continuous Property-Based Fuzzing**: Three live-PostgreSQL Hypothesis property oracles (`tests/integration/query/test_expr_oracle_property.py`, `tests/integration/query/test_json_and_algebra_oracle_property.py`, `tests/integration/query/test_relational_oracle.py`) and unit property suites fuzz SQL expression/compiler semantics, JSON/algebra equivalence, identifier quoting/clamping, and wire codecs continuously.
