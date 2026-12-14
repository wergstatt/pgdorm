# pgDormitory (`pgdorm`)

*The Python ORM that loves PostgreSQL just as much as we do and never wants to connect
to another database.*

**[Docs](https://pgdorm.wergstatt.eu/)** · **[First Shift (Quickstart)](https://pgdorm.wergstatt.eu/guide/first-shift/)** · **[The Story](https://pgdorm.wergstatt.eu/story/)** · **[SQL Branch Coverage](https://pgdorm.wergstatt.eu/guide/sql-branch-coverage/)** · **[Assimilation](https://pgdorm.wergstatt.eu/assimilation/)** · **[Benchmarks](https://pgdorm.wergstatt.eu/benchmarks/)**

```sh
uv add pgdorm   # requires Python 3.15+ and PostgreSQL 18+
```

### Core Philosophy

People who push back on ORMs in Python are often partially right: once you've committed to
a database, general-purpose ORMs rarely give you good enough ergonomics for its best
features. Reaching for PostgreSQL-specific capabilities usually means dropping down to raw
SQL strings — which strips away the benefits of using an ORM in the first place.

`pgdorm` sets out to close that gap. It pairs a broad, 100%-PostgreSQL feature surface with
opinionated schema guardrails that let you think in Python (with lightweight `__slots__`
models — no hidden `Session`, no identity map, and no surprise lazy loads). As a cherry on
top, it ships index-enforced relational join sugar like *semi*, *anti*, *k-NN*, and *as-of*
joins — patterns that are genuinely useful in production, yet easy to get subtly wrong by
hand.

Another core focus is minimizing network round-trips. PostgreSQL's wire protocol has
supported pipelined execution for years (and `libpq` even exposes it), yet it's still
wildly underused — even though it's a game-changer whenever your database sits more than a
single millisecond away. We built 1-RTT pipelining directly into our Rust PostgreSQL v3
binary wire client (alongside first-class PgBouncer transaction-pooling support).

If you care about strict static typing and 100% test coverage, every raw SQL string is a
double blind spot: your type checker can't see inside it, and `coverage.py` stops at the
driver boundary. `pgdorm` closes both gaps. Every query compiles from a typed Rust AST,
and **[Structural SQL AST Branch Coverage](https://pgdorm.wergstatt.eu/guide/sql-branch-coverage/)**
(`pytest --pgdorm-sql-cov`, plus built-in single-wheel wire coverage via `pytest --pgdorm-wirecov`
and `pgdorm sql-cov` for any PostgreSQL client) proves directly inside PostgreSQL that every
`WHERE`, `CASE WHEN`, `COALESCE`, `LEFT JOIN`, `ON CONFLICT`, and `MERGE` branch actually ran.

### The Benefit of Being Late

Obviously, this is not the first Python ORM. There are battle-tested general-purpose ORMs
that have carried Python web services for decades — along with many peers we compare
against in the [Benchmarks](https://pgdorm.wergstatt.eu/benchmarks/),
[Coming From Other ORMs](https://pgdorm.wergstatt.eu/guide/coming-from-other-orms/), and
[Assimilation](https://pgdorm.wergstatt.eu/assimilation/) sections of our docs. Still, it
felt like the right time to build something unapologetically specialized for the huge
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
[tiny Python wheel](https://pgdorm.wergstatt.eu/benchmarks/package-footprint/), while
zero-copy [Apache Arrow](https://github.com/apache/arrow) streams over `COPY BINARY` open
the floodgates into [Polars](https://github.com/pola-rs/polars) and
[DuckDB](https://github.com/duckdb/duckdb) for analytics and ETL.

That is why we are all-in on **Python 3.15+** with free-threaded `abi3t` wheels
([PEP 803](https://peps.python.org/pep-0803/)) and **PostgreSQL 18+**. The package comes in
two parts: (i) the **ORM** and (ii) the **lock-safe migration & assimilation framework**,
which helps you evolve schemas safely (`CONCURRENTLY`, `NOT VALID`, drift checks) and
gradually adopt existing databases onto `pgdorm`'s opinionated patterns.

### How to Build Trust in a Generated Project?

We're in the middle of a real transition in how software gets written. Honestly, I don't
expect you to move a mission-critical production database onto a pre-v1 ORM and migration
framework built largely with agents over a couple of weekends. At the same time, an ORM for
one database is a surprisingly finite problem: PostgreSQL defines a clear, well-specified
surface that we mirror in Python, and we've been able to learn from decades of Python and
non-Python frameworks to prevent classic growing pains up front. It's the usual *"standing
on the shoulders of giants"* — pulling together what already works well into one cohesive
tool.

To keep ourselves honest, we built a zero-mock PostgreSQL verification pyramid that has
become `pgdorm`'s core differentiator — both for humans reviewing code and for agents
iterating in tight loops:
[ty](https://github.com/astral-sh/ty) for strict static typing,
[import-linter](https://github.com/import-linter/import-linter) and complexity budgets to
keep the codebase layered and legible (see the
[architecture docs](https://pgdorm.wergstatt.eu/backstage/architecture/)), and a thorough
[pre-commit and pre-push](https://gitlab.com/wergstatt/pgdorm/-/blob/main/.pre-commit-config.yaml?ref_type=heads)
suite covering **100% Python branch coverage**, **100% dogfooded SQL AST branch coverage**,
**6-crate cross-FFI Rust LLVM coverage**, **1-RTT wire & `EXPLAIN` index assertions**
against live PostgreSQL 18/19 & PgBouncer, and **live-diffed `__wire__/` + `__probes__/`
SQL transcripts**. Agents and contributors pay the verification cost while context is
fresh rather than pushing surprises into CI — and you get the exact same testing toolkit
for your own app.

We already stress-test `pgdorm` by pointing clean-room agents — armed only with the PyPI
wheel and our docs — at real open-source PostgreSQL projects to assimilate them. That keeps
flushing out sharp edges, though we don't pretend synthetic trials will get us all the way
to what real production apps hit. So my ask to you is simple: if this sounds like something
you'd enjoy using, give it a test ride on a side project or staging branch while we're
pre-v1 and [report back with an issue](https://gitlab.com/wergstatt/pgdorm/-/work_items). I
don't want to waste your time — feel free to point your own agent at our
[Coming From Other ORMs](https://pgdorm.wergstatt.eu/guide/coming-from-other-orms/) and
[Assimilation](https://pgdorm.wergstatt.eu/assimilation/) guides and see where it stumbles.
That feels like the only honest, empirical way to learn what real-world apps need. Open an
issue or merge request anytime — I'm happy to burn my tokens on this side to keep things
moving forward together.

### Minimal Examples of What to Expect

The [Story](https://pgdorm.wergstatt.eu/story/) walks through the full feature set against
live PostgreSQL. Here are six quick teasers.

#### Classic Python Classes with Schema Guardrails

- Permanent `pg.Table` `Col[int]` primary keys (`pg.pk()`) default to
  `BIGINT GENERATED BY DEFAULT AS IDENTITY` — pass `pg.pk(manual=True)` for natural or
  legacy integer keys.
- `pg.TypeTable` subclasses `IntEnum` directly — zero extra boilerplate and safe enum values.
- Any `pg.TypeTable` column on a `pg.Table` automatically wires an `ON DELETE RESTRICT`
  foreign key so in-use lookup values can't be wiped out by accident.
- Guardrail: a `UNIQUE` constraint on a nullable column forces you to explicitly choose
  `NULL` behavior (`UniqueNulls.DISTINCT` vs. `UniqueNulls.NOT_DISTINCT`).
- Constraints use typed class attributes (`cls.col`) instead of fragile raw strings.

```python
from datetime import datetime
from decimal import Decimal
import pgdorm as pg

class RoomCategoryType(pg.TypeTable, schema="desk"):
    BUNK = 1
    SUITE = 2

class TariffQuote(pg.Table, schema="desk"):
    tariff_quote_id: pg.Col[int] = pg.pk()  # BIGINT GENERATED BY DEFAULT AS IDENTITY
    room_category_type_id: pg.Col[RoomCategoryType]  # auto ON DELETE RESTRICT FK
    effective_at: pg.Col[datetime]
    nightly_rate: pg.Col[Decimal]
    promo_code: pg.Col[str | None] = pg.col(
        default=None, unique=True, nulls=pg.enums.UniqueNulls.NOT_DISTINCT
    )

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.room_category_type_id, cls.effective_at),)
```

#### 1:N & M:N `Select.include(...)` + Nested `.into(BaseModel)`

- Hydrate 1:1 joins together with 1:N and M:N `through=` child collections in **1 RTT**
  via lateral positional `jsonb_agg(jsonb_build_array(...))` — zero parent-row Cartesian
  multiplication, straight into typed `pydantic.BaseModel` or `@dataclass` DTOs (see
  [FastAPI Nested Endpoints](https://pgdorm.wergstatt.eu/cookbook/fastapi_nested_endpoints/)).

```python
from pydantic import BaseModel

class BookingDetail(BaseModel):
    booking: Booking
    dormitory: Dormitory
    companions: list[Guest]
    payments: list[Payment]

details = await pool.all(
    pg.select(Booking)
    .join(Dormitory)
    .include(Guest, through=BookingGuest, alias="companions", order_by=Guest.first_name.asc())
    .include(Payment, alias="payments", order_by=Payment.payment_id.asc())
    .into(BookingDetail)
)
```

#### Relational Join Sugar (the Cherry on Top)

- Built-in index discipline: `JoinLintError` catches unindexed foreign keys and missing
  composite B-tree prefixes at compile time so queries don't quietly fall back to bad plans
  — and when a scan *is* intentional, `.allow_seq_scan(reason="...")` makes the exception
  explicit, visible in code review, and lintable.
- See the exact compiled, unquoted SQL and live `EXPLAIN` plans in
  [Field Note 8 (Semi & Anti Joins)](https://pgdorm.wergstatt.eu/story/field_notes_semi_and_anti_joins/)
  and [Field Note 9 (ASOF & k-NN Joins)](https://pgdorm.wergstatt.eu/story/field_notes_asof_and_knn_joins/).

```python
from datetime import timedelta

# Point-in-time tariff at booking creation — 1 B-tree seek, zero Sort.
# Raises JoinLintError at compile time if (room_category_type_id, effective_at) isn't indexed!
rates = await pool.all(
    pg.select(Booking)
    .asof_join(
        TariffQuote,
        by=(Booking.room_category_type_id, TariffQuote.room_category_type_id),
        on_at=(Booking.created_at, TariffQuote.effective_at),
        tolerance=timedelta(days=30),
    )
    .columns(Booking.reference_code, TariffQuote.nightly_rate)
)

# Bidirectional closest-2 quotes around check-in (2-way B-tree UNION ALL, zero extensions)
nearest = await pool.all(
    pg.select(Booking)
    .knn_join(
        TariffQuote,
        by=(Booking.room_category_type_id, TariffQuote.room_category_type_id),
        on_at=(Booking.created_at, TariffQuote.effective_at),
        k=2,
    )
    .columns(Booking.reference_code, TariffQuote.nightly_rate)
)

# NULL-safe exclusion (compiles to NOT EXISTS -> native Anti Join)
unbooked_guests = await pool.all(pg.select(Guest).anti_join(Booking))
```

#### Modern PostgreSQL 18+ Writes & 1-RTT Pipelining

```python
# Atomic delta with PostgreSQL 18 RETURNING OLD / NEW (typed tuple, zero read-before-write race)
old_pts, new_pts = await pool.one(
    pg.update(Guest)
    .set(peanut_points=Guest.peanut_points + 50)
    .where(Guest.guest_id == guest_id)
    .returning(pg.old(Guest.peanut_points), pg.new(Guest.peanut_points))
)

# Parent + child INSERT + COMMIT fused into 1 network round-trip (zero Python await in between)
async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
    h_dorm = pipe.add(pg.insert(Dormitory).values(new_dorm).returning(Dormitory))
    h_room = pipe.add(
        pg.insert(Room)
        .values(Room(dormitory_id=pg.currval(Dormitory.dormitory_id), ...))
        .returning(Room)
    )
dorm, room = h_dorm.one(), h_room.one()
```

#### `O(batch)` Streaming Arrow into Polars, DuckDB & `pg_temp`

- Stream PostgreSQL `COPY BINARY` straight into Rust Arrow batches (`pool.copy_to_arrow(...)`)
  and stage Arrow streams back into `pg_temp` via `tx.stage_arrow(...)` for set-oriented
  `MERGE` / `UPDATE ... FROM` — keeping Python heap allocation `O(batch)` with zero row
  objects (see the [Arrow / Polars Benchmark](https://pgdorm.wergstatt.eu/benchmarks/arrow-polars/)).

```python
import polars as pl

# PostgreSQL COPY BINARY -> Rust Arrow RecordBatches -> Polars (zero Python row objects)
df = pl.DataFrame(await pool.copy_to_arrow(Booking))

# Reverse ETL: O(batch) streaming Arrow COPY into pg_temp + set-oriented MERGE
async with pool.transaction() as tx:
    await tx.stage_arrow(StageGuestFeed, df, index_on=(StageGuestFeed.email,))
    await tx.execute(
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(last_name=StageGuestFeed.last_name)
        .when_not_matched_insert(by_name=True)
    )
```

#### Structural SQL AST Branch Coverage, Built-In Wire Proxy & Planner Proofs

- Shipped inside the single `pgdorm` wheel — zero separate packages, zero mocks, zero
  production overhead, and zero interference with `pool.trace()` RTT budgets or
  prepared-statement caches. Measure native `pgdorm` queries with `pytest --pgdorm-sql-cov`
  or **any** PostgreSQL client over the wire with `pytest --pgdorm-wirecov` /
  `pgdorm sql-cov` (see the
  [SQL Branch Coverage Guide](https://pgdorm.wergstatt.eu/guide/sql-branch-coverage/) and
  [Ch. 20 · Moby's Test Lab](https://pgdorm.wergstatt.eu/story/20_testing_your_app/)).

```sh
# Native pgdorm SQL AST branch coverage (zero-overhead pytest plugin)
pytest --pgdorm-sql-cov --pgdorm-sql-cov-fail-under=100

# Language-agnostic PostgreSQL wire proxy (built into the single pgdorm wheel)
pytest --pgdorm-wirecov --wirecov-dsn="$DATABASE_URL" --wirecov-fail-under=90
pgdorm sql-cov --dsn "$DATABASE_URL" --report term-missing -- ./run_tests.sh
```

```python
from pgdorm.testing import sql_coverage

# Prove SQL branches inside PostgreSQL while enforcing a strict 1-RTT wire budget
with sql_coverage() as cov:
    async with pool.trace() as tr:
        rows = await pool.all(guest_summary_q)
    assert tr.rtts == 1

cov.report().assert_min_coverage(100.0)

# Fail CI if PostgreSQL silently drops your index for a sequential scan
plan = await pool.explain(dir_q, disable_seqscan=True)
plan.assert_no_seq_scan()
plan.assert_uses_index(dir_idx)
```

### Where to Go Next

- **New to `pgdorm`?** Start with [First Shift](https://pgdorm.wergstatt.eu/guide/first-shift/) or follow [The Elephant Dormitory](https://pgdorm.wergstatt.eu/story/).
- **Coming from another ORM or raw SQL?** Check [Coming From Other ORMs](https://pgdorm.wergstatt.eu/guide/coming-from-other-orms/) and [Schema Assimilation](https://pgdorm.wergstatt.eu/assimilation/).
- **Curious about numbers?** Browse the [8-ORM Benchmarks](https://pgdorm.wergstatt.eu/benchmarks/).
- **License:** MIT.
