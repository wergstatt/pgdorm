# pgDormitory  / pgdorm

*The Python ORM that loves PostgreSQL just as much as we do and never wants to connect
to another database.*

### Core Philosophy

I feel like people opposing an ORM for Python projects are partially right, as the
ergonomics are often not good enough once you've committed to a database. Using specific
features of a database might be hard to do without using raw SQL which strips away the
benefits of using an ORM in the first place.

Thus, *pgdorm* sets out to fill this gap, with a broad set of features specifically
tailored to PostgreSQL, while adding guardrails to your schema modeling that let you
think in Python. As a cherry on top, it implements some syntactical sugar like *semi*,
*anti*, *knn*, or *as-of* joins, which are helpful, but sometimes hard to write.

Another focus is to minimize query round-trips. The libpq package got pipelined
execution, which feels completely underrepresented to me, but is a huge game changer for
every application that talks to a remote server with more than a single second of
latency. We put this at the core of our package.

For projects with 100% test coverage goals and good typing habits, any usage of raw SQL
is for me basically untyped and untested code. Thus, we set out to help out on that
completing the gap in your typing chain between your application and your database.

### The benefit of being late

Obviously, this is not the first Python ORM. There are champions like
[SQLAlchemy](https://github.com/sqlalchemy/sqlalchemy) or
[Django](https://github.com/django/django) or many others that we'll pick up in the
[benchmark](https://pgdorm.wergstatt.eu/benchmarks/) and the
[assimilation](https://pgdorm.wergstatt.eu/assimilation/) section of our docs. However,
I felt like the time has come to build more specialized software for the broad userbase
that Python and PostgreSQL got. I felt like the people writing
[gel](https://github.com/geldata/gel) had a point in their idea to focus on a single
database and optimize the hell out of it for better ergonomics (sadly, they might have
been a bit too early). We're borrowing this idea of relentless focus here (and also the
idea of using a [Story](https://pgdorm.wergstatt.eu/story/) for the tutorials).

From here on, every software project will move faster, and so will PostgreSQL. With the
coming features like the property graph queries, you'd be forced to miss out on them
when committing to a general-purpose ORM. The goal of this project is to bake this into
our core, such that it becomes accessible for new python projects.

Being late also allows us to use newer capabilities like
[PyO3/maturin](https://github.com/PyO3/maturin) to maximize performance while staying [a
small python wheel](https://pgdorm.wergstatt.eu/benchmarks/package-footprint/) and
opening the floodgates into efficient analytics and ETL with
[duckdb](https://github.com/duckdb/duckdb) and
[polars](https://github.com/pola-rs/polars) emitting
[arrow](https://github.com/apache/arrow) tables.

Thus, we are all-in on **Python 3.15+** with free-threaded abi3t
([PEP803](https://peps.python.org/pep-0803/)) and **PostgreSQL 18+**. The package comes
with two parts: (i) the **ORM**, (ii) the **migration framework**. The latter is
optimized to help you convert an existing code base into one that is compatible with our
opinionated approach here, which is meant to help you implement a common pattern.

### How to build Trust into a purely generated project?

We're in a transition right now on how code is generated. Surely, I don't want you to
move your production database onto a pre-v1 ORM and migration framework that is
generated in two weekends. Basically, it's a finite product though: PostgreSQL got the
features we mirror in python, and we've been able to learn from the myriad of existing
frameworks (Python and non-Python) in order to cure growing pains before they emerge.
It's the classical "on the shoulders of giants" thing from my point of view, where we
need to pull together what is already there.

At the same time, we rely on packages like [ty](https://github.com/astral-sh/ty) to
commit to static typing, and
[import-linter](https://github.com/import-linter/import-linter) to reduce code
complexity and force a structured design as presented in our [architecture
docs](https://pgdorm.wergstatt.eu/backstage/architecture/). On top of that, we rely on a
massive [pre-commit and
pre-push](https://gitlab.com/wergstatt/pgdorm/-/blob/main/.pre-commit-config.yaml?ref_type=heads)
to put the burden to our agents while the context is fresh instead of into the CI
pipeline.

My request to you would be to give it a test ride on your project while we are still
pre-v1 and [report back with an
issue](https://gitlab.com/wergstatt/pgdorm/-/work_items). Obviously, I don't want to
waste your time, but would rather ask you to let your agent work through the
[guide](https://pgdorm.wergstatt.eu/guide/coming-from-other-orms/) and
[assimilaion](https://pgdorm.wergstatt.eu/assimilation/) sections of our docs, such that
we can build this together. It feel like the only empirical way to get a feel for the
applications that are out there. I'm eagerly inviting you to propose Issues or Merge
Request, and I'll let my tokens burn on my side to get us moving.

### Minimal examples of what to expect

The [docs](https://pgdorm.wergstatt.eu/story/) give insights into the broad line-up of
features we've got. Let's have the minimal teasers here.

#### Classic Python classes for table definitions
- `pg.TypeTable` inherits from `IntEnum` to give zero-overhead and safe types.
- A column of `pg.TypeTable` in a `pg.Table` will set up the Foreign Key automatically
  with `ON DELETE RESTRICT` to avoid inconsistent states in your database.
- Guardrail: A unique on a nullable column, forces you to choose behavior for `NULL`
- Constraints expressed class attributes to minimize the usage of `str` in the
  definitions.

```py
from datetime import datetime
from decimal import Decimal
import pgdorm as pg

class RoomCategoryType(pg.TypeTable):
    BUNK = 1
    SUITE = 2

class TariffQuote(pg.Table):
    tariff_quote_id: pg.Col[int] = pg.pk(default=pg.identity())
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

#### Syntactical Sugar (the cherry on top) 
- Did I mention yet, that the framework takes care of the indexes and helps you write
  queries that don't end up in bad query plans?
- You can see the full emitted SQL in the according [Story in our
  docs](https://pgdorm.wergstatt.eu/story/field_notes_asof_and_knn_joins)
```py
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

#### Moder PostgreSQL 18+ Features

```py
# Atomic delta with PostgreSQL 18 RETURNING OLD / NEW (typed tuple, zero read-before-write race)
old_pts, new_pts = await pool.one(
    pg.update(Guest)
    .set(peanut_points=Guest.peanut_points + 50)
    .where(Guest.guest_id == guest_id)
    .returning(pg.old(Guest.peanut_points), pg.new(Guest.peanut_points))
)

# Parent + child INSERT + COMMIT fused into 1 network round-trip (zero Python await between them)
async with pool.transaction() as tx:
    dorm, room = await tx.pipeline(
        pg.insert(Dormitory).values(new_dorm).returning(Dormitory),
        pg.insert(Room).values(Room(dormitory_id=pg.currval(Dormitory.dormitory_id), ...)).returning(Room),
        commit=True,
    )
```

#### Zero-Copy Arrow into Polars / DuckDB
- Everyone can do it, but we do it fast: [Arrow
  Benchmark](https://pgdorm.wergstatt.eu/benchmarks/arrow-polars/)
```py
import polars as pl

# PostgreSQL COPY BINARY -> Rust Arrow RecordBatches -> Polars (zero Python row objects)
df = pl.DataFrame(await pool.copy_to_arrow(Booking))
```
