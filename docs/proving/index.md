# Proving Grounds — Drop-In Python Backends on Live PostgreSQL

> [!NOTE]
> **Anyone can pass their own tutorial.** The Proving Grounds hold every featured backend to **Rung 5** of the Adoption Ladder below: full schema assimilation, upstream's own runtime executing unmodified against live PostgreSQL, and a measurable **1-RTT wire win** verified by `pool.trace()`.

> **🦀 Ferris (smug):** Five real Python frameworks. Zero mocks. Every round trip counted on the wire.

## 1 · 1-RTT Pipelined State & Auth

Stateful AI agents and authentication backends suffer from multi-RTT chatter: saving blobs then checkpoints, or batching memory writes and reads one statement at a time. `pgdorm` fuses them into a single PostgreSQL v3 `Sync`:

<div class="dorm-mosaic" markdown="1">

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">AI Agent State · Python · MIT</div>

### [LangGraph Checkpointer](langgraph.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">Full Assimilation · Rung 5 ✅</span><span class="dorm-pill dorm-pill--primary">1-RTT aput · Zero N+1</span></div>

<p class="dorm-tile__blurb" markdown="span">Real compiled LangGraph `StateGraph` workflows with composite PKs, 1-RTT fused `UNNEST` blob + checkpoint `aput`, and zero-N+1 `= ANY($1)` history loading.</p>

<div class="dorm-tile__cta" aria-hidden="true">See before/after &amp; wire proof →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">AI Long-Term Memory · Python · MIT</div>

### [LangGraph Store](langgraph-store.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">Full Assimilation · Rung 5 ✅</span><span class="dorm-pill dorm-pill--primary">1-RTT Fused abatch</span></div>

<p class="dorm-tile__blurb" markdown="span">Drop-in `PgdormStore(BaseStore)` fusing `PutOp` (`UNNEST ... ON CONFLICT DO UPDATE`), `GetOp`, `SearchOp`, and `ListNamespacesOp` into **1 wire RTT** inside a live `StateGraph`.</p>

<div class="dorm-tile__cta" aria-hidden="true">See before/after &amp; wire proof →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">FastAPI Auth · Python · MIT</div>

### [FastAPI-Users](fastapi-users.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">Full Assimilation · Rung 5 ✅</span><span class="dorm-pill dorm-pill--primary">8/8 BaseUserDatabase · 1-RTT OAuth2</span></div>

<p class="dorm-tile__blurb" markdown="span">All 8/8 `BaseUserDatabase` methods, JWT auth endpoints, and 1-RTT pipelined OAuth2 running directly on slot-backed `pgdorm` tables — zero SQLAlchemy, zero `greenlet`.</p>

<div class="dorm-tile__cta" aria-hidden="true">See before/after &amp; wire proof →</div>
</article>

</div>

## 2 · Lock-Free Queues & Event Stores

Schedulers and event stores demand lock-free concurrency (`FOR UPDATE SKIP LOCKED`), atomic multi-statement commits, and push notifications (`LISTEN`/`NOTIFY`) without dragging in SQLAlchemy + `asyncpg` + `greenlet`:

<div class="dorm-mosaic" markdown="1">

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Async Scheduler · Python · MIT</div>

### [APScheduler 4](apscheduler.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">Full Assimilation · Rung 5 ✅</span><span class="dorm-pill dorm-pill--primary">1-RTT release_job · SKIP LOCKED</span></div>

<p class="dorm-tile__blurb" markdown="span">Live `AsyncScheduler` on `PgdormDataStore` + `PgdormEventBroker`: `TypeTable` enum assimilation, `FOR UPDATE SKIP LOCKED` leases, native `Pool.listen`/`notify`, and 1-RTT `tx.pipeline(commit=True)` `release_job`.</p>

<div class="dorm-tile__cta" aria-hidden="true">See before/after &amp; wire proof →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">Event Sourcing · Python · BSD-3-Clause</div>

### [Python eventsourcing](eventsourcing.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">Full Assimilation · Rung 5 ✅</span><span class="dorm-pill dorm-pill--primary">1-RTT UNNEST Append · 1-RTT Keyset</span></div>

<p class="dorm-tile__blurb" markdown="span">Real `eventsourcing.application.Application` aggregate lifecycle on `PgdormApplicationRecorder`: 1-RTT `UNNEST ... RETURNING` atomic append, `UniqueViolationError` optimistic concurrency, and 1-RTT keyset notification scans.</p>

<div class="dorm-tile__cta" aria-hidden="true">See before/after &amp; wire proof →</div>
</article>

</div>

## 3 · Zero-Downtime Online Assimilation

Every backend above starts from **upstream's unmodified SQL schema** and walks the Adoption Ladder in [`tests/cases/`](../../tests/cases/):

1. **Audit** (`audit_schema`) — classify every table, index, and constraint with zero DDL.
2. **Scaffold** (`scaffold_from_db()`) — generate opinionated `pgdorm` `Table` & `TypeTable` models plus an `AdoptionMap`.
3. **Fresh build** (`Pool.create_all`) — recreate an empty database from the models alone.
4. **Assimilate** (`plan_adoption`) — migrate plural tables, `SERIAL` PKs, and native PG enums onto idiomatic `pgdorm` `Table` & `TypeTable` models with **0 blockers and 0 residual ops**.
5. **Run upstream's own code** — execute the real framework unmodified against live PostgreSQL and assert `tr.rtts == 1` on the hot path.

> [!TIP]
> **Continuous Upstream Conformance (`giants.lock.toml`)**
> Every upstream repository and commit SHA is pinned in [`tests/cases/giants.lock.toml`](../../tests/cases/giants.lock.toml) and verified via `uv run --no-sync python tools/giants.py sync`.

---

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Package & Wheel Footprint](../benchmarks/package-footprint.md) | [LangGraph Checkpointer →](langgraph.md) |
<!-- /dorm:nav -->
