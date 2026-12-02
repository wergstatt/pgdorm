# Stand on the Shoulders of Giants: Drop-In Python Backends, Enterprise Monoliths, and Cross-Ecosystem Schemas — Tested Live on PostgreSQL 18+

> [!NOTE]
> **Anyone can pass their own tutorial.** The Proving Grounds ask a harder question: *what happens when `pgdorm` meets a production PostgreSQL application somebody else wrote?*
>
> For `v0.6.0`, we hold Rung 7 (**Plug-and-Play Python Backends**) to a strict bar: every featured framework must **pass full assimilation**, **run upstream's own code unmodified** against live PostgreSQL 18+, and **concretely simplify and accelerate upstream's database code** with measurable 1-RTT wire wins. Beyond those 2 flagship Rung 7 backends, our adoption-ladder corpus tests 12 additional open-source PostgreSQL schemas — from 148-table Django monoliths to Zanzibar ReBAC graphs — with every gap tracked in `ladder.json`.

> **🦀 Ferris (smug):** Anyone can pass their own exam. Let's sit somebody else's.

## Track 1 — Plug-and-Play Rung 7 Python Backends (v0.6.0 Flagships)

Two fully assimilated, drop-in Python backends where upstream's own code runs unmodified on `pgdorm` — eliminating raw SQL strings, `AsyncSession`/`greenlet` ceremony, N+1 queries, and multi-RTT round trips:

<div class="dorm-mosaic" markdown="1">

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">AI Agent State · Python · MIT · <a href="https://github.com/langchain-ai/langgraph" target="_blank" rel="noopener"><img src="https://img.shields.io/github/stars/langchain-ai/langgraph?style=flat-square&label=%E2%98%85" alt="GitHub stars" style="vertical-align:middle;height:18px"></a></div>

### [LangGraph Checkpointer](langgraph.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">Full Assimilation · Rung 7 ✅</span><span class="dorm-pill dorm-pill--primary">1-RTT Pipeline · Zero N+1</span></div>

<p class="dorm-tile__blurb" markdown="span">Real compiled LangGraph `StateGraph` workflows running on `pgdorm` with composite PKs, 1-RTT fused `UNNEST` blob + checkpoint `aput`, and zero-N+1 `= ANY($1)` history loading.</p>

<div class="dorm-tile__cta" aria-hidden="true">See adapter code &amp; 1-RTT wire trace →</div>
</article>

<article class="dorm-tile" markdown="1">
<div class="dorm-tile__kicker">FastAPI Auth · Python · MIT · <a href="https://github.com/fastapi-users/fastapi-users" target="_blank" rel="noopener"><img src="https://img.shields.io/github/stars/fastapi-users/fastapi-users?style=flat-square&label=%E2%98%85" alt="GitHub stars" style="vertical-align:middle;height:18px"></a></div>

### [FastAPI-Users](fastapi-users.md){ .dorm-tile__link }

<div class="dorm-tile__pills"><span class="dorm-pill dorm-pill--ok">5 / 5 green · Rung 7 ✅</span><span class="dorm-pill dorm-pill--primary">8/8 BaseUserDatabase · 1-RTT OAuth2</span></div>

<p class="dorm-tile__blurb" markdown="span">All 8/8 `BaseUserDatabase` methods, JWT auth endpoints, and 1-RTT pipelined OAuth2 running directly on slot-backed `pgdorm` tables — zero SQLAlchemy, zero `greenlet`, zero `.unique()` traps.</p>

<div class="dorm-tile__cta" aria-hidden="true">See before/after &amp; 1-RTT wire trace →</div>
</article>

</div>

## The Adoption Ladder

Every case study is tested rung by rung in [`tests/cases/`](../../tests/cases/):

1. **Audit** the live upstream schema.
2. **Bind** typed `pgdorm` models to it with **zero DDL**.
3. **Fresh build** an empty database from those models alone.
4. **Replay** the project's own migration history and assert an empty re-plan.
5. **Assimilate** onto `pgdorm` conventions while keeping upstream views and functions working.
6. **Port** core data access to typed `pgdorm`, graded row-for-row against upstream SQL.
7. **Run upstream's own code** directly on `pgdorm`.

> [!TIP]
> **Continuous Upstream Conformance (`giants.lock.toml`)**
> Every upstream schema, migration sequence, and package version is pinned in `giants.lock.toml` and verified on CI against live PostgreSQL 18+. Check for upstream drift on demand with `uv run --no-sync python tools/upstream_refs.py check`.

## Why This Matters

Every gap these applications expose becomes a tracked issue labelled `proving-grounds` in `pgdorm`'s tracker, with a minimal reproduction. The ladders are how we measure closing them before every release.

---

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 10 · Reverse ETL DuckDB](../benchmarks/reverse-etl-duckdb.md) | [LangGraph Checkpointer →](langgraph.md) |
<!-- /dorm:nav -->
