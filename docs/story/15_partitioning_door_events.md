# Act IV · Chapter 15 — Monthly Range Partitioning & Pruning

Before the Polar Bears and Ducks ever arrive for Arrow analytics in Chapters 16–17, Maya has to keep the `door_event` table fast as millions of trunk-keycard scans accumulate month after month.

Declaring `partition_by=pg.PartitionBy.range("scanned_at")` on `DoorEvent` lets PostgreSQL split storage into independent monthly partitions (plus a `default=True` catch-all partition so an unprovisioned month never crashes inserts at midnight on the 1st).

## Partitioned `DoorEvent` Model

{{schema: DoorEvent}}

## Creating Monthly & Default Partitions

{{code: partitioning_door_events#setup_partitions_and_events}}

## Verifying Partition Pruning in `EXPLAIN`

When reception queries June scans, PostgreSQL 18 prunes `door_event_2026_05` completely before execution — verified directly on `plan.summary()`:

{{code: partitioning_door_events#verify_partition_pruning}}

Next up: stream those exact partitioned scans zero-copy into **[Chapter 16 — Polar Bears Meet the Elephants (Arrow & Polars)](16_arrow_polars_analytics.md)**!

!!! note "Deep Dive"
    See `tests/models/partitioning/README.md` for partition pruning `EXPLAIN` snapshots.
