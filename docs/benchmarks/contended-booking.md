# 21 · Contended Row Lock (`contended_booking`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

**16 concurrent clients** sharing an **8-connection pool** compete to update the **same hot `room_stock` row** (`SELECT ... FOR UPDATE`, compute price + 19% VAT + resort fee in Python, decrement `free = free - 1`, insert 1 booking + 3 charges, and `COMMIT`), measured over a **separate-process delayed TCP proxy** (`bench/proxy_proc.py`) at both **0 ms** and **1 ms** real network delay. After every window, we assert `initial_free - final_free == successful_txs`, `bookings == successful_txs`, and `charges == 3 × successful_txs` (zero lost updates).

## Throughput & latency (real network delay)

![Contended row lock throughput chart](../assets/art/diagrams/bench-contended-booking.svg)

<!-- dorm:bench contended_booking -->
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Why lock-held RTTs set the hard throughput ceiling**
>
> Under `SELECT ... FOR UPDATE` contention on one hot row, PostgreSQL serializes transactions for the entire duration the row lock is held. Once RTT 1 acquires the lock and returns the stock price, `pgdorm` fuses the `UPDATE room_stock`, `INSERT checkout_booking`, three `INSERT checkout_charge` statements (`currval`), and `COMMIT` into **1 single lock-held RTT** (`tx.pipeline(commit=True)` — **2.00 total RTTs/op**). Multi-RTT peers hold the row lock for `2–6+` network round trips before `COMMIT` arrives, directly cutting maximum sustainable `ops/s` under real network delay.

## Everyday ORM vs hand-tuned peer code

<!-- dorm:bench-everyday contended_booking -->
<!-- /dorm:bench-everyday -->

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code contended_booking -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
<!-- /dorm:nav -->
