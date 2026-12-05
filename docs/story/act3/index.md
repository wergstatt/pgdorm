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
| 9 | [The Endless Guest List](../09_keyset_pagination_plans.md) | Page 10,000 is as fast as page 1, and the planner's index choice is asserted in tests. | `pg.tuple_()` `keyset pagination` `explain()` |
| 10 | [Harbour Wi-Fi](../10_pipelining_prepared_stream.md) | BEGIN, two inserts and COMMIT in a single round trip, even over terrible Wi-Fi. | `pipeline()` `currval()` `pg.prepare()` |
| 11 | [The Morning Revenue Digest](../11_analytics_revenue_report.md) | Subtotals, grand totals and top-N per group without pulling a single row into Python. | `FILTER (WHERE …)` `ROLLUP` `grouping()` |
| 12 | [Mapping the Empire](../12_hierarchy_regions_cte.md) | Walk a whole tree in one typed recursive query, with cycle protection built in. | `Table.alias()` `recursive_cte()` `SEARCH DEPTH FIRST` |
<!-- /dorm:chapters -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 8 · The 3 AM Task Board](../08_transactions_locks_queue.md) | [Chapter 9 · The Endless Guest List →](../09_keyset_pagination_plans.md) |
<!-- /dorm:nav -->
