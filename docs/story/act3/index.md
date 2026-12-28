# Act III — High-Throughput Wire, Queries & Analytics

<!-- dorm:comic scene=cafe -->
> *Month 2 to Month 6. The hostel is famous, Porto has opened its doors, nightly partner feeds arrive at midnight, and Maya is debugging the morning dashboard from the harbour café over 15 ms Wi-Fi.*
>
> **👩‍💻 Maya (worried):** Every extra round trip feels like waiting for a ferry. Management wants city revenue digests, a region map, isolated Lisbon and Porto tenants, AND a million door scans by breakfast!
>
> **🦛 Otis (smug):** Good. Scale makes bad queries honest. Time for keyset cursors, 1-RTT pipelines, SQL analytics, recursive trees, `pg_temp` `MERGE`, PgBouncer-safe RLS, and monthly partitioning.

**Month 2 to Month 6.** Everything worked on ten rows on localhost. Now real scale, real network latency, and multi-city operations arrive. In Act III you'll replace slow `OFFSET` pagination with index-backed keyset cursors, collapse whole transactions into a single network round trip, compute subtotals and top-N rankings inside PostgreSQL, traverse hierarchical region trees with typed recursive CTEs, ingest nightly feeds via `pg_temp` staging + `MERGE … RETURNING` in 1 RTT, isolate tenants behind PgBouncer with Row-Level Security, and partition door scans by month with proven pruning.

## This act's shifts

<!-- dorm:chapters 3 -->
| Ch. | Shift | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 9 | [The Endless Guest List](../09_keyset_pagination_plans.md) | Page 10,000 is as fast as page 1, and the planner's index choice is asserted in tests. | `seek_after()` `keyset pagination` `explain()` |
| 10 | [Harbour Wi-Fi](../10_pipelining_prepared_stream.md) | BEGIN, two inserts and COMMIT in a single round trip, even over terrible Wi-Fi. | `pipeline()` `currval()` `pgd.prepare()` |
| 11 | [The Morning Revenue Digest](../11_analytics_revenue_report.md) | Subtotals, grand totals and top-N per group without pulling a single row into Python. | `FILTER (WHERE …)` `ROLLUP` `grouping()` |
| 12 | [Mapping the Empire](../12_hierarchy_regions_cte.md) | Walk a whole tree in one typed recursive query, with cycle protection built in. | `Table.alias()` `recursive_cte()` `SEARCH DEPTH FIRST` |
| 13 | [The Nightly Feed](../13_staging_and_merge_import.md) | Stage a whole partner feed and MERGE it with full OLD/NEW reporting in one round trip. | `temp=OnCommit.DROP tables` `pipe.stage()` `pgd.merge()` |
| 14 | [Lisbon Can't See Porto](../14_multitenancy_rls.md) | Tenant isolation enforced by PostgreSQL itself, and still one round trip behind PgBouncer. | `enable_rls()` `create_policy()` `TxOptions(local_settings=...)` |
| 15 | [A Million Door Scans](../15_partitioning_door_events.md) | Monthly partitions with a safety-net default, and EXPLAIN proof that old months are skipped. | `PartitionBy.range()` `create_partition()` `default partition` |
<!-- /dorm:chapters -->

## The Act III schema additions

Act III introduces the monthly range-partitioned `DoorEvent` telemetry table (alongside `SecurityShift`, `SecurityAlert`, `KeycardIssue`, `GuestReview`, and ephemeral `temp=pgd.enums.OnCommit.DROP` staging tables) from [`examples/schema/__init__.py`](../../../examples/schema/__init__.py):

<!-- dorm:schema DoorEvent -->
<!-- /dorm:schema -->

Below is the combined Act III/IV schema ERD (`schema_act4.svg`) rendered directly from the Python table definitions:

<!-- dorm:erd act4 -->
<!-- /dorm:erd -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 8 · The 3 AM Task Board](../08_transactions_locks_queue.md) | [Chapter 9 · The Endless Guest List →](../09_keyset_pagination_plans.md) |
<!-- /dorm:nav -->
