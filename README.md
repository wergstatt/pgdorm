# pgDormitory (`pgdorm`)

*The Python ORM that loves PostgreSQL just as much as we do and never wants to connect to another database.*

`pgdorm` is the pure-Python antidote to "rewrite everything in Rust" ORMs — weaving typed PostgreSQL schemas, 1-RTT pipelining, server-side JSON aggregation, and SQL branch verification into one transparent package.

**[Docs](https://pgdorm.wergstatt.eu/)** · **[Quickstart](https://pgdorm.wergstatt.eu/guide/first-shift/)** · **[The Story](https://pgdorm.wergstatt.eu/story/)** · **[Migrations](https://pgdorm.wergstatt.eu/migrations/)** · **[When NOT to Use](https://pgdorm.wergstatt.eu/guide/when-not-to-use/)**

Install with `uv add pgdorm` (Python 3.14+, PostgreSQL 18+).

## Core Philosophy

I think people who push back on ORMs in Python are often partially right. Once you've committed to a database, general-purpose ORMs rarely give you good enough ergonomics for its best features, so you end up dropping down to raw SQL strings — giving away most of the reason you reached for an ORM in the first place.

`pgdorm` sets out to close that gap. It leans all the way into PostgreSQL with schema guardrails that let you think in Python (lightweight models, no hidden session or identity map). As a cherry on top, it ships relational join sugar — *semi*, *anti*, *k-NN*, and *as-of* joins — patterns that are genuinely useful in production, yet easy to get subtly wrong by hand.

**Database latency was never bottlenecked on Python formatting SQL strings.** Once your database sits more than a millisecond away, what actually costs you is network round-trips, chatty queries, and doing work in Python that PostgreSQL can handle right on the server. `libpq` has supported pipelined execution for years, and it still feels wildly underrepresented — so we put pipelining and predictable query shapes at the heart of `pgdorm` instead of hiding behind a compiled native engine.

**Test coverage is an illusion once an application talks to a database.** Even 100% Python coverage stops at the driver boundary, and any raw SQL string is basically untyped and untested code. Keeping queries in typed Python instead of raw strings lets us complete the chain: static typing reaches all the way to your schema, and live [SQL branch verification](https://pgdorm.wergstatt.eu/guide/sql-branch-coverage/) proves the branches inside PostgreSQL actually ran.

## The Benefit of Being Late

Obviously, this is not the first Python ORM. Battle-tested general-purpose libraries have carried Python services for decades, and we compare against them openly in our [benchmarks](https://pgdorm.wergstatt.eu/benchmarks/) and [migration guides](https://pgdorm.wergstatt.eu/guide/coming-from-other-orms/). Still, the Python and PostgreSQL community feels large enough to deserve something unapologetically specialized — focusing relentlessly on one database for better ergonomics, and teaching it through a runnable [story](https://pgdorm.wergstatt.eu/story/) (*The Elephant Dormitory*).

PostgreSQL keeps moving fast, and general-purpose ORMs are forced to lag behind or send you back to raw SQL. Being late also lets us stand on modern, proven Python foundations — `psycopg` (`libpq`), `pydantic`, Python 3.14+, and PostgreSQL 18+ — keeping your stack traces readable and your debugger useful end to end. Alongside the **ORM**, the package includes a **migration toolkit** built to evolve schemas safely and coexist cleanly alongside existing databases.

## Building Trust in an Agent-Built Project

We're in the middle of a real shift in how software gets written. I certainly don't expect you to move a production database onto a pre-v1 ORM built heavily with coding agents on faith. At the same time, an ORM for a single database is a surprisingly bounded problem: PostgreSQL gives us a clear specification, and decades of prior art show us which growing pains to avoid up front.

Instead of asking you to take our word for it, we lean on mechanical verification: strict static typing, enforced architectural boundaries (see the [architecture docs](https://pgdorm.wergstatt.eu/backstage/architecture/)), and a zero-mock test suite running against live PostgreSQL — powered by the exact same testing and verification tools we ship for your own app.

My ask is simple: if this philosophy resonates, give it a test ride on a side project or isolated schema while we're still pre-v1 and [open an issue](https://gitlab.com/wergstatt/pgdorm/-/issues) wherever it stumbles. Feel free to point your own coding agent at our [Quickstart](https://pgdorm.wergstatt.eu/guide/first-shift/) or [`/llms.txt`](https://pgdorm.wergstatt.eu/llms.txt) — that feels like the most honest way to learn what real apps need, and I'm happy to burn tokens on my side to keep things moving forward.

## Where to Go Next

- **Start fast:** [Quickstart & 60s Sandbox](https://pgdorm.wergstatt.eu/guide/first-shift/) or [Why `pgdorm`?](https://pgdorm.wergstatt.eu/guide/why-pgdorm/)
- **Learn through a runnable story:** [The Elephant Dormitory](https://pgdorm.wergstatt.eu/story/) and [Online Migrations](https://pgdorm.wergstatt.eu/migrations/)
- **Weigh the trade-offs:** [When NOT to Use `pgdorm`](https://pgdorm.wergstatt.eu/guide/when-not-to-use/), [Benchmarks](https://pgdorm.wergstatt.eu/benchmarks/), and [Schema Coexistence](https://pgdorm.wergstatt.eu/assimilation/)
- **Reference & agent docs:** [API Reference](https://pgdorm.wergstatt.eu/reference/), [Cookbook](https://pgdorm.wergstatt.eu/cookbook/), and [`/llms.txt`](https://pgdorm.wergstatt.eu/llms.txt)
- **License:** [MIT](https://gitlab.com/wergstatt/pgdorm/-/blob/main/LICENSE)
