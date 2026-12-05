# Act III — The Wi-Fi Era

<!-- dorm:comic scene=cafe -->
> *Month 2. The hostel is famous, the guest directory has thousands of rows, and Maya is debugging the morning dashboard from the harbour café over 15 ms Wi-Fi.*
>
> **👩‍💻 Maya (worried):** Every extra round trip feels like waiting for a ferry. And Management wants city revenue digests AND a region map by breakfast!
>
> **🦀 Ferris (smug):** Good. Latency makes bad queries honest. Time for keyset cursors, 1-RTT pipelines, SQL analytics, and recursive trees.

**Month 2 to Month 3.** Everything worked on ten rows on localhost. Now real scale and real network latency show up. In Act III you'll replace slow `OFFSET` pagination with index-backed keyset cursors, collapse whole transactions into a single network round trip, compute subtotals and top-N rankings inside PostgreSQL, and traverse hierarchical region trees with typed recursive CTEs.

Act III adds no new tables; every chapter works on the Act II schema ([view Act II ERD](../act2/index.md)).

## This act's shifts

<!-- dorm:chapters 3 -->
| Ch. | Shift | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 21 | [Views, Functions & Triggers](../21_programmable_postgres.md) | Views, CONCURRENTLY-refreshed materialized views, typed SQL functions with GIN trigram expression indexes, and PL/pgSQL triggers. | `pg.View / MaterializedView` `@pg.function BEGIN ATOMIC` `pg.plpgsql & pg.triggers.*` |
<!-- /dorm:chapters -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 8 · The 3 AM Task Board](../08_transactions_locks_queue.md) | [Chapter 9 · The Endless Guest List →](../09_keyset_pagination_plans.md) |
<!-- /dorm:nav -->
