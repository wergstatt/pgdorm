# `pgdorm-wirecov`

PostgreSQL v3 wire-level structural SQL AST branch coverage proxy for [`pgdorm`](https://pgdorm.wergstatt.eu/).

`pgdorm-wirecov` provides a loopback PostgreSQL v3 wire proxy (`SqlCoverageProxy`), a standalone CLI (`pgdorm-wirecov`), and a `pgdorm sql-cov` CLI plugin that measure structural SQL branch coverage for any PostgreSQL client (`libpq`, DuckDB/DuckLake, Go `pgx`, Rust `sqlx`, Python `psycopg`, `psql`, etc.).

## Installation

```bash
uv add "pgdorm[wirecov]"
```

Or with CLI support:

```bash
uv add "pgdorm[cli,wirecov]"
```

## Quick Start

```bash
pgdorm sql-cov --dsn "$DATABASE_URL" --report term-missing -- ./run_tests.sh
```

```python
from pgdorm_wirecov import ProxyStats, SqlCoverageProxy

async with SqlCoverageProxy(dsn, capture_probe_sql=True) as proxy:
    # Point any PostgreSQL client at `proxy.dsn`
    ...
report = proxy.report()
```
