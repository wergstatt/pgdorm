# pgDormitory (`pgdorm`)

*The Python ORM that loves PostgreSQL just as much as we do and never wants to connect
to another database.*

**[Docs](https://pgdorm.wergstatt.eu/)** · **[First Shift (Quickstart)](https://pgdorm.wergstatt.eu/guide/first-shift/)** · **[The Story](https://pgdorm.wergstatt.eu/story/)** · **[Migrations](https://pgdorm.wergstatt.eu/migrations/)** · **[CodeGraph](https://pgdorm.wergstatt.eu/guide/codegraph/)** · **[SQL Branch Coverage](https://pgdorm.wergstatt.eu/guide/sql-branch-coverage/)** · **[Benchmarks](https://pgdorm.wergstatt.eu/benchmarks/)** · **[When NOT to Use](https://pgdorm.wergstatt.eu/guide/when-not-to-use/)**

```sh
uv add pgdorm   # requires Python 3.15+ and PostgreSQL 18+

# Or try the standalone 60-second sandbox (1-RTT pipeline, RETURNING OLD/NEW, SQL cov, EXPLAIN):
uv run https://gitlab.com/wergstatt/pgdorm/-/raw/main/examples/try_pgdorm.py
```

### Core Philosophy

People who push back on ORMs in Python are often partially right: once you've committed to
a database, general-purpose ORMs rarely give you good enough ergonomics for its best
features. Reaching for PostgreSQL-specific capabilities usually means dropping down to raw
SQL strings — which strips away the benefits of using an ORM in the first place.

`pgdorm` sets out to close that gap. It pairs a broad, 100%-PostgreSQL feature surface with
opinionated [schema guardrails](https://pgdorm.wergstatt.eu/reference/dormitory-schema/)
that let you think in Python (with lightweight `__slots__` models — no hidden `Session`, no
identity map, and no surprise lazy loads). As a cherry on top, it ships index-enforced
relational join sugar like
[semi and anti joins](https://pgdorm.wergstatt.eu/story/field_notes_semi_and_anti_joins/)
as well as
[k-NN and as-of joins](https://pgdorm.wergstatt.eu/story/field_notes_asof_and_knn_joins/)
— patterns that are genuinely useful in production, yet easy to get subtly wrong by hand.

Another core focus is minimizing network round-trips. PostgreSQL's wire protocol has
supported pipelined execution for years (and `libpq` even exposes it), yet it's still
wildly underused — even though it's a game-changer whenever your database sits more than a
single millisecond away. We built 1-RTT pipelining directly into our Rust PostgreSQL v3
binary wire client (alongside first-class `DualPool` PgBouncer transaction-pooling support and native binary `PGCOPY` streaming via `copy_in` / `stage`).

If you care about strict static typing and 100% test coverage, every raw SQL string is a
double blind spot: your type checker can't see inside it, and `coverage.py` stops at the
driver boundary. `pgdorm` closes both gaps. Every query compiles from a typed Rust AST,
and **[Structural SQL AST Branch Coverage](https://pgdorm.wergstatt.eu/guide/sql-branch-coverage/)**
(`pytest --pgdorm-sql-cov`) proves directly inside PostgreSQL that every
`WHERE`, `CASE WHEN`, `COALESCE`, `LEFT JOIN`, `ON CONFLICT`, and `MERGE` branch actually ran.

### The Benefit of Being Late

Obviously, this is not the first Python ORM. There are battle-tested general-purpose ORMs
that have carried Python web services for decades — along with many peers we compare
against in the [Benchmarks](https://pgdorm.wergstatt.eu/benchmarks/),
[Coming From Other ORMs](https://pgdorm.wergstatt.eu/guide/coming-from-other-orms/), and
[Schema Coexistence](https://pgdorm.wergstatt.eu/assimilation/) sections of our docs. Still,
it felt like the right time to build something unapologetically specialized for the huge
community that Python and PostgreSQL share. Database-specialized designs had the right
instinct when they focused relentlessly on one engine for better ergonomics — and we're
borrowing that focus here, along with the idea of teaching through a runnable
[Story](https://pgdorm.wergstatt.eu/story/) (*The Elephant Dormitory*).

Software moves faster every year, and so does PostgreSQL. With modern SQL:2023 and
PostgreSQL-native capabilities — from `RETURNING OLD/NEW`, `WITHOUT OVERLAPS` temporal
keys, and virtual generated columns today to upcoming Property Graph Queries (SQL/PGQ) —
general-purpose ORMs are forced to lag behind or punt you back to raw SQL. Our goal is to
bake these right into the core so new Python projects can actually enjoy them.

Being late also lets us stand on modern foundations:
[PyO3](https://github.com/PyO3/pyo3) + [maturin](https://github.com/PyO3/maturin) +
[Tokio](https://tokio.rs/) give us compiled Rust performance in a
[tiny Python wheel](https://pgdorm.wergstatt.eu/benchmarks/package-footprint/).

That is why we are all-in on **Python 3.15+** with free-threaded `abi3t` wheels
([PEP 803](https://peps.python.org/pep-0803/)) and **PostgreSQL 18+**. The package comes in
three parts (plus zero-mock `pgdorm.testing` built in): (i) the **ORM**, (ii) the
**[lock-safe migration](https://pgdorm.wergstatt.eu/migrations/) toolkit**, which evolves
schemas safely (`CONCURRENTLY`, `NOT VALID`, offline incremental rendering via `pgdorm plan --offline`,
frozen `SnapshotTables` / `historical_table` backfills, and drift checks) and runs cleanly alongside
existing services via [schema-isolated coexistence](https://pgdorm.wergstatt.eu/assimilation/),
and (iii) **`pgdorm[codegraph]`**, our dogfooded
**[PostgreSQL CodeGraph](https://pgdorm.wergstatt.eu/guide/codegraph/)** & 10-tool MCP server
with Copy-on-Write multi-workspace overlays tracing across Python, PyO3 FFI, Rust, live
PostgreSQL schema objects, and Markdown docs.
Because strong opinions always come with real trade-offs, we also keep a candid guide on
[When NOT to Use `pgdorm`](https://pgdorm.wergstatt.eu/guide/when-not-to-use/) (and
[where `pgdorm` does not win](https://pgdorm.wergstatt.eu/benchmarks/trade-offs/)).

### How to Build Trust in a Generated Project?

We're in the middle of a real transition in how software gets written. Honestly, I don't
expect you to move a mission-critical production database onto a pre-v1 ORM and migration
toolkit built largely with agents over a couple of weekends. At the same time, an ORM for
one database is a surprisingly finite problem: PostgreSQL defines a clear, well-specified
surface that we mirror in Python, and we've been able to learn from decades of Python and
non-Python frameworks to prevent classic growing pains up front. It's the usual *"standing
on the shoulders of giants"* — pulling together what already works well into one cohesive
tool.

To keep ourselves honest, we built a zero-mock PostgreSQL verification pyramid that has
become `pgdorm`'s core differentiator — both for humans reviewing code and for agents
iterating in tight loops:
[ty](https://github.com/astral-sh/ty) for strict static typing,
[import-linter](https://github.com/import-linter/import-linter), strict size & complexity
budgets (`<= 15` cognitive complexity, `<= 8` parameters via frozen option dataclasses,
`<= 450`-line source ceiling, 3-way Rust-stub-Python FFI parity), and `pgdorm[codegraph]`
(`pgdorm-codegraph audit` / `affected --diff`) to keep the codebase layered and legible (see the
[architecture docs](https://pgdorm.wergstatt.eu/backstage/architecture/)), and a thorough
[pre-commit and pre-push](https://gitlab.com/wergstatt/pgdorm/-/blob/main/.pre-commit-config.yaml?ref_type=heads)
suite covering **100% Python branch coverage**, **100% dogfooded SQL AST branch coverage**,
**5-crate cross-FFI Rust LLVM coverage**, **1-RTT wire & `EXPLAIN` index assertions**
against live PostgreSQL 18/19 & PgBouncer, and **live-diffed `__wire__/` + `__probes__/`
SQL transcripts**. Agents and contributors pay the verification cost while context is
fresh rather than pushing surprises into CI — and you get the exact same testing toolkit
for your own app.

We already stress-test `pgdorm` by pointing clean-room agents — armed only with the PyPI
wheel and our docs — at real open-source PostgreSQL projects. That keeps flushing out sharp
edges, though we don't pretend synthetic trials will get us all the way to what real
production apps hit. So my ask to you is simple: if this sounds like something you'd enjoy
using, give it a test ride on a side project or staging branch while we're pre-v1 and
[report back with an issue](https://gitlab.com/wergstatt/pgdorm/-/work_items). I don't want
to waste your time — feel free to point your own agent at our
[Quickstart](https://pgdorm.wergstatt.eu/guide/first-shift/),
[Coming From Other ORMs](https://pgdorm.wergstatt.eu/guide/coming-from-other-orms/), or
[`/llms.txt`](https://pgdorm.wergstatt.eu/llms.txt) and see where it stumbles. That feels
like the only honest, empirical way to learn what real-world apps need. Open an issue or
merge request anytime — I'm happy to burn my tokens on this side to keep things moving
forward together.

### A Quick Taste of What to Expect

The [Story](https://pgdorm.wergstatt.eu/story/) and the
[Full Dormitory Schema](https://pgdorm.wergstatt.eu/reference/dormitory-schema/) walk
through the complete feature set against live PostgreSQL. Here are two quick teasers.

#### 1. Pythonic Classes with Guardrails & 1-RTT `Select.include().into(BaseModel)`

Permanent `pg.Table` integer primary keys (`pg.pk()`) default to
`BIGINT GENERATED BY DEFAULT AS IDENTITY`, `pg.public_id()` emits PostgreSQL 18 `uuidv7()`,
`pg.TypeTable` subclasses `IntEnum` directly and wires `ON DELETE RESTRICT` lookup foreign
keys automatically, nullable unique columns choose explicit `UniqueNulls`, and
`Select.include()` hydrates nested collections in **1 RTT** straight into typed Pydantic or
`@dataclass` DTOs (see
[FastAPI Nested Endpoints](https://pgdorm.wergstatt.eu/cookbook/fastapi_nested_endpoints/)):

```python
from uuid import UUID
from pydantic import BaseModel
import pgdorm as pg


class TierType(pg.TypeTable, schema="desk"):
    STANDARD = 1
    VIP = 2


class Guest(pg.Table, schema="desk"):
    guest_id: pg.Col[int] = pg.pk()
    public_id: pg.Col[UUID] = pg.public_id()
    email: pg.Col[str] = pg.col(unique=True)
    tier_type_id: pg.Col[TierType] = pg.col(default=TierType.STANDARD)
    promo_code: pg.Col[str | None] = pg.col(
        default=None, unique=pg.enums.UniqueNulls.NOT_DISTINCT
    )


class Booking(pg.Table, schema="desk"):
    booking_id: pg.Col[int] = pg.pk()
    guest_id: pg.Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.CASCADE)
    reference_code: pg.Col[str] = pg.col(unique=True)


class GuestProfile(BaseModel):
    guest: Guest
    bookings: list[Booking]


async def fetch_profiles(pool: pg.Pool) -> list[GuestProfile]:
    return await pool.all(
        pg.select(Guest)
        .include(Booking, alias="bookings", order_by=Booking.booking_id.asc())
        .into(GuestProfile)
    )
```

#### 2. Structural SQL AST Branch Coverage, 1-RTT Wire Budget & `EXPLAIN` Proofs

Shipped inside the single `pgdorm` wheel — zero separate packages, zero mocks, and zero
production overhead. Run `pytest --pgdorm-sql-cov --pgdorm-sql-cov-fail-under=100` across
your suite or assert SQL branches, round-trip budgets, and index plans directly in tests
(see the [SQL Branch Coverage Guide](https://pgdorm.wergstatt.eu/guide/sql-branch-coverage/)
and [Ch. 20 · Testing Your App](https://pgdorm.wergstatt.eu/story/20_testing_your_app/)):

```python
import pgdorm as pg
import pgdorm.testing as pgt


async def verify_guest_lookup(pool: pg.Pool, email: str) -> None:
    query = pg.select(Guest).where(Guest.email == email)
    with pgt.sql_coverage() as cov:
        async with pool.trace() as tr:
            await pool.one_or_none(query)
        assert tr.rtts == 1

    pgt.assert_sql_cov(cov.report(), fail_under=100.0)
    plan = await pool.explain(query, pg.ExplainOptions(disable_seqscan=True))
    plan.assert_no_seq_scan()
```

### Where to Go Next

- **New to `pgdorm`?** Start with [First Shift (Quickstart & 60s Sandbox)](https://pgdorm.wergstatt.eu/guide/first-shift/) or follow the runnable chapters in [The Elephant Dormitory](https://pgdorm.wergstatt.eu/story/) and [Zero-Downtime Migrations](https://pgdorm.wergstatt.eu/migrations/).
- **Want to see a real multi-schema model in one place?** Browse the [Dormitory Schema (Full Example)](https://pgdorm.wergstatt.eu/reference/dormitory-schema/) with its full ERD and PostgreSQL 18 feature map.
- **Weighing trade-offs or coming from another ORM?** Read [When NOT to Use `pgdorm`](https://pgdorm.wergstatt.eu/guide/when-not-to-use/), [Coming From Other ORMs](https://pgdorm.wergstatt.eu/guide/coming-from-other-orms/), and [Schema Coexistence](https://pgdorm.wergstatt.eu/assimilation/).
- **Curious about numbers?** Dive into the [5-ORM Benchmarks](https://pgdorm.wergstatt.eu/benchmarks/), [Package Footprint](https://pgdorm.wergstatt.eu/benchmarks/package-footprint/), and [Where `pgdorm` Does Not Win](https://pgdorm.wergstatt.eu/benchmarks/trade-offs/).
- **Looking up an API or feeding an AI coding agent?** Check the [API Reference](https://pgdorm.wergstatt.eu/reference/), [Postgres CodeGraph](https://pgdorm.wergstatt.eu/guide/codegraph/), [`/llms.txt`](https://pgdorm.wergstatt.eu/llms.txt), and [`/llms-full.txt`](https://pgdorm.wergstatt.eu/llms-full.txt).
- **License:** [MIT](https://gitlab.com/wergstatt/pgdorm/-/blob/main/LICENSE).
