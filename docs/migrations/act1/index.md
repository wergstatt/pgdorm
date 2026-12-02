# Act I — Blueprints & Guardrails

<!-- dorm:comic scene=office -->
> *Year 2 · Spring. Before knocking down a single wall, Maya checks what PostgreSQL actually built.*
>
> **👩‍💻 Maya (neutral):** Wait — how does `pgdorm.migrate` know what's in the database without scanning a folder of old SQL files?
>
> **🦀 Ferris (smug):** It queries PostgreSQL's own `pg_catalog` through typed read-only ORM models, diffs snapshots, and classifies every lock and hazard before a single byte of DDL crosses the wire.

**Spring, Year 2.** Two chapters that lay the foundation for zero-downtime schema evolution: introspecting `pg_catalog`, running declarative syncs with `_pgdorm` ledger tracking and three-way drift checks, and expanding dangerous DDL into PostgreSQL 18+ lock-safe online choreography (`CONCURRENTLY`, `NOT VALID` + `VALIDATE`, safe widenings, and view-dependency preflight guards).

## Act I renovations

<!-- dorm:chapters migrations 1 -->
| Ch. | Renovation | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
<!-- /dorm:chapters -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Renovations Map](../index.md) | [Act II · Planned Renovations →](../act2/index.md) |
<!-- /dorm:nav -->
