# 22 · 8-Query Dashboard Under Load (`dashboard_queries`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

Render an application dashboard requiring **8 small independent indexed queries** of distinct shapes across the Dormitory schema (`Guest` PK, latest 5 `Booking`s, `Charge` count/sum, `Payment` list, `RoomAssignment` + `Room`, `Dormitory` + `Region`, latest 5 `DoorEvent`s, and `RateFeed` by SKU). Measured over a **separate-process 1 ms delayed TCP proxy** at both **1 client** and **40 parallel clients sharing a 10-connection pool**.

For every async peer, we benchmark **both** sequential execution on 1 connection (`seq`, 8 RTTs) and `asyncio.gather` across the pool (`gather`, borrowing up to 8 connections per client) and publish the **higher-throughput** strategy per column. Synchronous **Django ORM** runs 1 OS thread + 1 persistent connection per client (`threaded_seq`).

## Throughput & latency (real 1 ms delay)

![8-query dashboard throughput chart](../assets/art/diagrams/bench-dashboard-queries.svg)

<!-- dorm:bench dashboard_queries -->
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
<!-- /dorm:nav -->
