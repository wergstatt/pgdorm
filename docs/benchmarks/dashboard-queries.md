# 22 · 8-Query Dashboard Under Load (`dashboard_queries`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

Render an application dashboard requiring **8 small independent indexed queries** of distinct shapes across the Dormitory schema (`Guest` PK, latest 5 `Booking`s, `Charge` count/sum, `Payment` list, `RoomAssignment` + `Room`, `Dormitory` + `Region`, latest 5 `DoorEvent`s, and `RateFeed` by SKU). Measured over a **separate-process 1 ms delayed TCP proxy** at both **1 client** and **40 parallel clients sharing a 10-connection pool**.

For every async peer, we benchmark **both** sequential execution on 1 connection (`seq`, 8 RTTs) and `asyncio.gather` across the pool (`gather`, borrowing up to 8 connections per client) and publish the **higher-throughput** strategy per column. Synchronous **Django ORM** runs 1 OS thread + 1 persistent connection per client (`threaded_seq`).

## Throughput & latency (real 1 ms delay)

![8-query dashboard throughput chart](../assets/art/diagrams/bench-dashboard-queries.svg)

<!-- dorm:bench dashboard_queries -->
| ORM | Strategy (Loaded) | 1-Client @ 1 ms | Loaded @ 1 ms | Loaded p50 / p95 | RTTs/op | Measured Ping |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | `pipeline` | 228 ops/s | **1,773 ops/s** | 22.46 / 24.22 ms | **1.00** | 1.65 ms |
| SQLAlchemy 2 | `seq` | 274 ops/s | **607 ops/s** | 65.22 / 70.17 ms | **8.00** | 1.85 ms |
| Iceaxe | `seq` | 196 ops/s | **579 ops/s** | 68.67 / 118.05 ms | **9.00** | 1.74 ms |
| SQLModel | `seq` | 248 ops/s | **558 ops/s** | 70.24 / 129.49 ms | **8.00** | 1.78 ms |
| SQLDataclass | `seq` | 246 ops/s | **556 ops/s** | 71.44 / 129.32 ms | **8.00** | 1.79 ms |
| Oxyde | `seq` | 288 ops/s | **370 ops/s** | 108.03 / 112.04 ms | **16.00** | 1.69 ms |
| Django ORM | `threaded_seq` | 28 ops/s | **363 ops/s** | 106.97 / 145.89 ms | **8.04** | 1.76 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Pipelining on 1 connection beats `asyncio.gather` under pool pressure**
>
> `asyncio.gather` hides network latency for a single client by fanning out across 8 pool connections at once — but when **40 clients share a 10-connection pool**, fanning out starves the pool and adds checkout queueing delay. `pgdorm`'s `pool.pipeline()` executes all 8 prepared queries in **1 single wire RTT on 1 single connection**, achieving both single-client latency parity and multiplicative throughput under pool contention.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code dashboard_queries -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 21 · Contended Lock](contended-booking.md) | [Trade-Offs & Design Choices →](trade-offs.md) |
<!-- /dorm:nav -->
