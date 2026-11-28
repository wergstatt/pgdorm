# Act III · Chapter 10 — 1-RTT Pipelines, `pg.prepare()` & Row Streaming

The front-desk tablet runs over flaky harbor Wi-Fi — each network round trip to PostgreSQL costs 15 ms. Loading the check-in dashboard takes three queries, and creating a booking + opening folio charge inside a transaction normally costs four round trips (`BEGIN`, `INSERT booking`, `INSERT charge`, `COMMIT`).

`pgdorm`'s Rust v3 wire client fuses all of them into **one single `Sync` round trip**:

![1-RTT Wire Pipelining](../assets/pipeline_1rtt.svg)

## 1. Read Dashboard in 1 RTT (`pool.pipeline()`)

{{code: pipelining_prepared_stream#load_desk_in_one_rtt}}

## 2. Transactional `BEGIN` + Parent + `currval()` Child + `COMMIT` in 1 RTT

By referencing `pg.currval(Booking.booking_id)` on the child `Charge`, PostgreSQL resolves the parent's identity sequence server-side — eliminating the round-trip dependency between parent and child:

{{code: pipelining_prepared_stream#book_and_bill_in_one_rtt}}

## 3. Compile-Once `pg.prepare()` (E7), `ReadPool` & Incremental `stream()` (E6)

- **`pg.prepare(lambda ...)`** compiles the Python AST and Rust SQL template **once** at module import time; `.bind(...)` swaps parameters with zero AST/compiler overhead.
- **`pool.read_only()`** returns a `ReadPool` that enforces `BEGIN READ ONLY` at both the static type layer and the wire protocol (still in **1 RTT**!).
- **`ro.stream(stmt, batch_size=5)`** reads from a PostgreSQL portal in bounded batches — and breaking early cleanly closes the portal without poisoning the connection pool.

{{code: pipelining_prepared_stream#prepared_readonly_and_streaming}}

!!! note "Deep Dive"
    See `tests/pipelining/README.md`, `tests/readonly/README.md`, and `tests/wire/README.md` for wavefront pipelines, stale-plan auto-recovery, and streaming invariants.
