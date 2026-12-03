"""Shared serialization, RLS DDL, row-dict, and DuckDB helpers for benchmark ORM adapters."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

import duckdb
import polars as pl
from pydantic import BaseModel, ConfigDict, TypeAdapter

from bench.base import RLS_ROLE
from bench.dataset import (
    BookingInput,
    ChargeInput,
    EventInput,
    FeedItemInput,
    SummaryInput,
    TenantItemInput,
    reverse_etl_duckdb_sql,
)


def json_default(obj: Any) -> str:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    raise TypeError(f"Unserializable type: {type(obj)}")


def rls_setup_ddl(schema: str) -> tuple[str, ...]:
    """Return the PostgreSQL GRANT + RLS policy DDL statements for a benchmark schema."""
    return (
        f'GRANT USAGE ON SCHEMA "{schema}" TO {RLS_ROLE}',
        f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "{schema}" TO {RLS_ROLE}',
        f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA "{schema}" TO {RLS_ROLE}',
        f'ALTER TABLE "{schema}"."front_desk_note" ENABLE ROW LEVEL SECURITY',
        f'ALTER TABLE "{schema}"."front_desk_note" FORCE ROW LEVEL SECURITY',
        (
            f'CREATE POLICY tenant_isolation ON "{schema}"."front_desk_note" '
            "USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        ),
    )


def duckdb_aggregate_dicts(events_df: pl.DataFrame, buckets_per_cat: int) -> list[dict[str, Any]]:
    """Run the benchmark Reverse ETL DuckDB aggregation over a Polars DataFrame."""
    con = duckdb.connect()
    try:
        events_rel = con.from_arrow(events_df.to_arrow())
        _ = events_rel
        return con.sql(reverse_etl_duckdb_sql(buckets_per_cat)).pl().to_dicts()
    finally:
        con.close()


def event_dicts(rows: list[EventInput]) -> list[dict[str, Any]]:
    return [
        {
            "category": r.category,
            "code": r.code,
            "amount": r.amount,
            "active": r.active,
            "recorded_at": r.recorded_at,
        }
        for r in rows
    ]


def booking_dicts(items: list[tuple[BookingInput, list[ChargeInput]]]) -> list[dict[str, Any]]:
    return [
        {
            "reference_code": b.reference_code,
            "guest_name": b.guest_name,
            "nights": b.nights,
            "total_eur": b.total_eur,
        }
        for b, _ in items
    ]


def charge_dicts(
    ids: Sequence[int],
    items: list[tuple[BookingInput, list[ChargeInput]]],
    *,
    fk_key: str = "checkout_booking_id",
) -> list[dict[str, Any]]:
    return [
        {
            fk_key: bid,
            "description": c.description,
            "quantity": c.quantity,
            "unit_price": c.unit_price,
        }
        for bid, (_, charges) in zip(ids, items, strict=True)
        for c in charges
    ]


def feed_item_dicts(rows: list[FeedItemInput]) -> list[dict[str, Any]]:
    return [{"sku": r.sku, "label": r.label, "rate": r.rate, "active": r.active} for r in rows]


def tenant_item_dicts(rows: list[TenantItemInput]) -> list[dict[str, Any]]:
    return [{"tenant_id": r.tenant_id, "code": r.code, "balance": r.balance} for r in rows]


def summary_dicts(rows: list[SummaryInput]) -> list[dict[str, Any]]:
    return [
        {
            "bucket_key": r.bucket_key,
            "event_count": r.event_count,
            "total_amount": r.total_amount,
            "avg_amount": r.avg_amount,
        }
        for r in rows
    ]


class ChargeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    checkout_charge_id: int
    description: str
    quantity: int
    unit_price: Decimal


class BookingNestedOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    checkout_booking_id: int
    reference_code: str
    guest_name: str
    nights: int
    total_eur: Decimal
    charges: list[ChargeOut]


TA_BOOKINGS_NESTED = TypeAdapter(list[BookingNestedOut])
