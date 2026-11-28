# Act V · Chapter 20 — Testing Your App (With Moby the Whale)

Six months after that chaotic Friday midnight shift, **The Elephant Dormitory** runs smoothly across Iberia — with Polar Bears and Ducks streaming Arrow analytics, housekeepers claiming tasks via `SKIP LOCKED`, and zero double-booked penthouses.

Maya's final upgrade ensures it *stays* that way forever: a fast, parallel test suite powered by **Moby the Whale (Docker / `testcontainers`)** and PostgreSQL schema isolation.

## The Four Pillars of `pgdorm` Testing

1. **One shared PostgreSQL 18 container, isolated `t_<hex>` schemas:** Spin up **one** container across `pytest -n 4` workers (coordinated by a `FileLock`), giving every test its own ephemeral schema so real `COMMIT`, `SAVEPOINT`, `LISTEN/NOTIFY`, and connection pools work identically to production.
2. **Explicit RTT budgets:** Assert `tr.rtts == 1` with `pool.trace()` so N+1 regressions never slip into PRs.
3. **Live planner assertions:** Call `pool.explain(stmt, disable_seqscan=True)` and assert `plan.assert_no_seq_scan()` + `plan.assert_uses_index(...)`.
4. **Living documentation (`# =>` Pythonic `sqllogictest` & pure-Rust SVGs):** Notice that **every single chapter in this book** — all 20 runnable scripts in `examples/` — is executed live against PostgreSQL 18 by `tests/test_examples.py` on every commit, diffing stdout against inline `# =>` comments!

{{code: testing_your_app#verify_app_invariants}}

!!! success "Congratulations — Shift Complete!"
    You've walked through every layer of `pgdorm` — from a 83-line CRUD script to PG 18 `WITHOUT OVERLAPS` temporal keys, 1-RTT pipelines, RLS, zero-copy Arrow/DuckDB/Polars streams, FastAPI DTOs, and zero-downtime online migrations. Explore the full model in the **[Schema Reference](schema_reference.md)** or dive into `tests/README.md` for exhaustive edge-case specs.
