"""Reusable test fixtures for codec drift, schema verification, include(), and partitions."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel

import pgdorm as pgd
from pgdorm.enums import OnDelete

# ---------------------------------------------------------------------------
# Timestamp vs timestamptz and schema-drift fixtures
# ---------------------------------------------------------------------------


class NaiveEventTable(pgd.Table, schema="codecs_drift"):
    naive_event_table_id: pgd.Col[int] = pgd.pk()
    ts: pgd.Col[pgd.types.Timestamp]


def _make_naive_event_as_timestamptz() -> type[pgd.Table]:
    class NaiveEventTable(pgd.Table, schema="codecs_drift", read_only=True):
        naive_event_table_id: pgd.Col[int] = pgd.pk()
        ts: pgd.Col[datetime]

    return NaiveEventTable


NaiveEventAsTimestamptz = _make_naive_event_as_timestamptz()


class AwareEventTable(pgd.Table, schema="codecs_drift"):
    aware_event_table_id: pgd.Col[int] = pgd.pk()
    ts: pgd.Col[datetime]


def _make_aware_event_as_timestamp() -> type[pgd.Table]:
    class AwareEventTable(pgd.Table, schema="codecs_drift", read_only=True):
        aware_event_table_id: pgd.Col[int] = pgd.pk()
        ts: pgd.Col[pgd.types.Timestamp]

    return AwareEventTable


AwareEventAsTimestamp = _make_aware_event_as_timestamp()


class DriftLedgerTable(pgd.Table, schema="codecs_drift"):
    drift_ledger_table_id: pgd.Col[int] = pgd.pk()
    balance: pgd.Col[Decimal]
    label: pgd.Col[str]
    created_at: pgd.Col[pgd.types.Timestamp]


def _make_drift_ledger_wrong_int() -> type[pgd.Table]:
    class DriftLedgerTable(pgd.Table, schema="codecs_drift", read_only=True):
        drift_ledger_table_id: pgd.Col[int] = pgd.pk()
        balance: pgd.Col[int]
        label: pgd.Col[str]
        created_at: pgd.Col[pgd.types.Timestamp]

    return DriftLedgerTable


def _make_drift_ledger_wrong_text() -> type[pgd.Table]:
    class DriftLedgerTable(pgd.Table, schema="codecs_drift", read_only=True):
        drift_ledger_table_id: pgd.Col[int] = pgd.pk()
        balance: pgd.Col[Decimal]
        label: pgd.Col[int]
        created_at: pgd.Col[pgd.types.Timestamp]

    return DriftLedgerTable


def _make_drift_ledger_wrong_timestamptz() -> type[pgd.Table]:
    class DriftLedgerTable(pgd.Table, schema="codecs_drift", read_only=True):
        drift_ledger_table_id: pgd.Col[int] = pgd.pk()
        balance: pgd.Col[Decimal]
        label: pgd.Col[str]
        created_at: pgd.Col[datetime]

    return DriftLedgerTable


DriftLedgerWrongInt = _make_drift_ledger_wrong_int()
DriftLedgerWrongText = _make_drift_ledger_wrong_text()
DriftLedgerWrongTimestamptz = _make_drift_ledger_wrong_timestamptz()


# ---------------------------------------------------------------------------
# Custom-type include() fixtures (enum, citext, domain, and arrays of each)
# ---------------------------------------------------------------------------


class InvoiceStatus(StrEnum):
    OPEN = "open"
    PAID = "paid"


CITEXT_PUBLIC_EXT = pgd.Extension("citext")
type InvoiceStatusCol = Annotated[InvoiceStatus, pgd.types.CustomType("codecs_inc.invoice_status")]
type PublicCitextCol = Annotated[str, pgd.types.CustomType("citext", extension=CITEXT_PUBLIC_EXT)]
type EmailDomainCol = Annotated[str, pgd.types.CustomType("codecs_inc.email_domain")]


class CustomAccount(pgd.Table, schema="codecs_inc"):
    custom_account_id: pgd.Col[int] = pgd.pk()
    name: pgd.Col[str]


class CustomInvoice(pgd.Table, schema="codecs_inc"):
    custom_invoice_id: pgd.Col[int] = pgd.pk()
    custom_account_id: pgd.Col[int] = pgd.fk(CustomAccount, on_delete=OnDelete.CASCADE)
    status: pgd.Col[InvoiceStatusCol]
    statuses: pgd.Col[list[InvoiceStatusCol]]
    ci: pgd.Col[PublicCitextCol]
    cis: pgd.Col[list[PublicCitextCol]]
    email_dom: pgd.Col[EmailDomainCol]
    email_doms: pgd.Col[list[EmailDomainCol]]


@dataclass(frozen=True, kw_only=True, slots=True)
class InvoiceStatusOnly:
    status: InvoiceStatus


@dataclass(frozen=True, kw_only=True, slots=True)
class InvoiceStatusesOnly:
    statuses: list[InvoiceStatus]


@dataclass(frozen=True, kw_only=True, slots=True)
class InvoiceCiOnly:
    ci: str


@dataclass(frozen=True, kw_only=True, slots=True)
class InvoiceCisOnly:
    cis: list[str]


@dataclass(frozen=True, kw_only=True, slots=True)
class InvoiceDomOnly:
    email_dom: str


@dataclass(frozen=True, kw_only=True, slots=True)
class InvoiceDomsOnly:
    email_doms: list[str]


@dataclass(frozen=True, kw_only=True, slots=True)
class InvoiceAllCustom:
    status: InvoiceStatus
    statuses: list[InvoiceStatus]
    ci: str
    cis: list[str]
    email_dom: str
    email_doms: list[str]


@dataclass(frozen=True, kw_only=True, slots=True)
class AccountWithStatus:
    custom_account_id: int
    invoices: list[InvoiceStatusOnly]


@dataclass(frozen=True, kw_only=True, slots=True)
class AccountWithStatuses:
    custom_account_id: int
    invoices: list[InvoiceStatusesOnly]


@dataclass(frozen=True, kw_only=True, slots=True)
class AccountWithCi:
    custom_account_id: int
    invoices: list[InvoiceCiOnly]


@dataclass(frozen=True, kw_only=True, slots=True)
class AccountWithCis:
    custom_account_id: int
    invoices: list[InvoiceCisOnly]


@dataclass(frozen=True, kw_only=True, slots=True)
class AccountWithDom:
    custom_account_id: int
    invoices: list[InvoiceDomOnly]


@dataclass(frozen=True, kw_only=True, slots=True)
class AccountWithDoms:
    custom_account_id: int
    invoices: list[InvoiceDomsOnly]


@dataclass(frozen=True, kw_only=True, slots=True)
class AccountWithAllCustom:
    custom_account_id: int
    invoices: list[InvoiceAllCustom]


# ---------------------------------------------------------------------------
# Partition DDL fixtures (`time`, `interval`, concurrent scan table)
# ---------------------------------------------------------------------------


class PartTimeRangeTable(pgd.Table, schema="ddl_part"):
    part_time_range_table_id: pgd.Col[int] = pgd.pk()
    slot_time: pgd.Col[time] = pgd.partition_key(strategy=pgd.enums.PartitionStrategy.RANGE)


class PartIntervalRangeTable(pgd.Table, schema="ddl_part"):
    part_interval_range_table_id: pgd.Col[int] = pgd.pk()
    duration: pgd.Col[timedelta] = pgd.partition_key(strategy=pgd.enums.PartitionStrategy.RANGE)


class ScanPartitionTable(pgd.Table, schema="ddl_part"):
    scan_partition_table_id: pgd.Col[int] = pgd.pk()
    day: pgd.Col[int] = pgd.partition_key(strategy=pgd.enums.PartitionStrategy.RANGE)
    payload: pgd.Col[str]


# ---------------------------------------------------------------------------
# Non-text PostgreSQL domain fixtures (integer, nested domain, numeric, uuid)
# ---------------------------------------------------------------------------

type PosIntDomCol = Annotated[int, pgd.types.CustomType("codecs_dom.pos_int_dom")]
type NestedIntDomCol = Annotated[int, pgd.types.CustomType("codecs_dom.nested_int_dom")]
type PosNumDomCol = Annotated[Decimal, pgd.types.CustomType("codecs_dom.pos_num_dom")]
type UuidDomCol = Annotated[UUID, pgd.types.CustomType("codecs_dom.uuid_dom")]


class DomCatalog(pgd.Table, schema="codecs_dom"):
    dom_catalog_id: pgd.Col[int] = pgd.pk()
    title: pgd.Col[str]


class DomBundle(pgd.Table, schema="codecs_dom"):
    dom_bundle_id: pgd.Col[int] = pgd.pk()
    dom_catalog_id: pgd.Col[int] = pgd.fk(DomCatalog, on_delete=OnDelete.CASCADE)
    qty: pgd.Col[PosIntDomCol]
    qtys: pgd.Col[list[PosIntDomCol]]
    nested_qty: pgd.Col[NestedIntDomCol]
    nested_qtys: pgd.Col[list[NestedIntDomCol]]
    token: pgd.Col[UuidDomCol]
    tokens: pgd.Col[list[UuidDomCol]]


class DomLineItem(pgd.Table, schema="codecs_dom"):
    dom_line_item_id: pgd.Col[int] = pgd.pk()
    dom_bundle_id: pgd.Col[int] = pgd.fk(DomBundle, on_delete=OnDelete.CASCADE)
    units: pgd.Col[PosIntDomCol]
    unit_batches: pgd.Col[list[PosIntDomCol]]
    price: pgd.Col[PosNumDomCol]
    price_tiers: pgd.Col[list[PosNumDomCol]]


@dataclass(frozen=True, kw_only=True, slots=True)
class DomCatalogWithTables:
    dom_catalog_id: int
    title: str
    bundles: list[DomBundle]


@dataclass(frozen=True, kw_only=True, slots=True)
class DomBundleFlatDto:
    dom_bundle_id: int
    qty: int
    qtys: list[int]
    nested_qty: int
    nested_qtys: list[int]
    token: UUID
    tokens: list[UUID]


@dataclass(frozen=True, kw_only=True, slots=True)
class DomCatalogWithDtos:
    dom_catalog_id: int
    title: str
    bundles: list[DomBundleFlatDto]


class DomLineItemDto(BaseModel):
    dom_line_item_id: int
    units: PosIntDomCol
    unit_batches: list[PosIntDomCol]
    price: PosNumDomCol
    price_tiers: list[PosNumDomCol]


@dataclass(frozen=True, kw_only=True, slots=True)
class DomBundleTreeDto:
    dom_bundle_id: int
    qty: PosIntDomCol
    qtys: list[PosIntDomCol]
    token: UuidDomCol
    tokens: list[UuidDomCol]
    items: list[DomLineItemDto]


@dataclass(frozen=True, kw_only=True, slots=True)
class DomCatalogTreeDto:
    dom_catalog_id: int
    title: str
    bundles: list[DomBundleTreeDto]


class RichJsonRow(pgd.Table, schema="codecs_dom"):
    rich_json_row_id: pgd.Col[int] = pgd.pk()
    label: pgd.Col[str] = pgd.col()
    amount: pgd.Col[Decimal] = pgd.col()
    amounts: pgd.Col[list[Decimal]] = pgd.col()
    ts: pgd.Col[datetime] = pgd.col()
    dur: pgd.Col[timedelta] = pgd.col()
    span: pgd.Col[pgd.types.Range[datetime]] = pgd.col()
    num_span: pgd.Col[pgd.types.Range[Decimal]] = pgd.col()
    int_span: pgd.Col[pgd.types.Range[int]] = pgd.col()
    day: pgd.Col[date] = pgd.col()
    at_time: pgd.Col[time] = pgd.col()


class RichJsonChild(pgd.Table, schema="codecs_dom"):
    rich_json_child_id: pgd.Col[int] = pgd.pk()
    rich_json_row_id: pgd.Col[int] = pgd.fk(RichJsonRow, on_delete=OnDelete.CASCADE)
    fee: pgd.Col[Decimal] = pgd.col()
    at: pgd.Col[datetime] = pgd.col()
    interval_len: pgd.Col[timedelta] = pgd.col()
    slot: pgd.Col[pgd.types.Range[datetime]] = pgd.col()
