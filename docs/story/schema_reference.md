# Schema Reference

Every chapter in **The Elephant Dormitory** builds on the canonical 4-schema model in [`examples/schema/`](../../examples/schema/__init__.py) (`core`, `desk`, `ops`, `security`), alongside clearly labelled companion tables where a topic requires them (migration states, legacy schemas, and counter-examples). Instead of inventing toy `users` and `posts` tables per page, the entire story, cookbook, and feature guides grow cleanly out of this single schema.

Need every schema on one canvas? Open the stitched [full Dormitory ERD](../assets/erd/schema_full.svg) — or browse the focused per-schema diagrams and definitions below.

## Schema conventions

- **Singular `snake_case` table names** (`OrderItem` → `"order_item"`), derived strictly 1-to-1 from the Python class name.
- **Strict `<table_name>_id` primary keys** on every permanent table (including junction tables like `BookingGuest`), enabling automatic `JOIN … USING (...)`.
- **`TypeTable` lookups** (`INTEGER` PK + unique `code`) instead of free-text strings or PostgreSQL `ENUM` migrations.
- **Automatic foreign-key indexes** (`auto_index_fk = True`) with leftmost-prefix deduplication.
- **Zero raw SQL** — constraints, generated columns, partial indexes, temporal keys, views, routines, triggers, and partitions are all typed Python.

## Domain types & codecs

`Annotated` aliases pick exact PostgreSQL types (`NUMERIC(10, 2)`, `VARCHAR(2)`, `VARCHAR(8)`), while `LowerEmail` normalizes emails on both bind and hydration, and `StayPreferences` maps a frozen dataclass to typed `JSONB`:

<!-- dorm:schema LowerEmail, StayPreferences -->
```python title="examples/schema/ · LowerEmail, StayPreferences"
class LowerEmail(pg.TypeDecorator[str, str]):
    """Normalize guest email addresses to lowercase before binding and on hydration."""

    impl = "text"

    def process_bind_param(self, value: str) -> str:
        return value.strip().lower()

    def process_result_value(self, value: str) -> str:
        return value.lower()


@dataclass(frozen=True, kw_only=True, slots=True)
class StayPreferences:
    reinforced_floor: bool = False
    extra_peanuts: bool = False
    mud_bath_access: bool = False
    pillow: str | None = None
    dietary: tuple[str, ...] = ()
```
<!-- /dorm:schema -->

## `core` schema — Lookups, regions & dormitories

`CORE_TABLES` holds the eight controlled-vocabulary `TypeTable` lookups (every one backed by a Python `IntEnum` and seeded lookup rows) plus the `Region` hierarchy and `Dormitory` master table.

<!-- dorm:erd core -->
<!-- /dorm:erd -->

<!-- dorm:schema SpeciesType, RoomCategoryType, LoyaltyTierType, BookingStatusType, BookingChannelType, ChargeKindType, PaymentMethodType, TaskKindType -->
```python title="examples/schema/ · SpeciesType, RoomCategoryType, LoyaltyTierType, BookingStatusType, BookingChannelType, ChargeKindType, PaymentMethodType, TaskKindType"
class SpeciesType(pg.TypeTable, schema="core"):
    SAVANNA = 1
    FOREST = 2
    PYGMY = 3
    MAMMOTH = 4


class RoomCategoryType(pg.TypeTable, schema="core"):
    BUNK = 1
    POD = 2
    PRIVATE = 3
    PENTHOUSE = 4


class LoyaltyTierType(pg.TypeTable, schema="core"):
    CALF = 1
    SILVER = 2
    GOLD = 3
    MATRIARCH = 4


class BookingStatusType(pg.TypeTable, schema="core"):
    PENDING = 1
    CONFIRMED = 2
    CHECKED_IN = 3
    CHECKED_OUT = 4
    CANCELLED = 5


class BookingChannelType(pg.TypeTable, schema="core"):
    DIRECT = 1
    HERD_OTA = 2
    TRAVEL_DESK = 3


class ChargeKindType(pg.TypeTable, schema="core"):
    NIGHTLY_RATE = 1
    PEANUT_BAR = 2
    MUD_SPA = 3
    CITY_TAX = 4


class PaymentMethodType(pg.TypeTable, schema="core"):
    CARD = 1
    TRANSFER = 2
    VOUCHER = 3


class TaskKindType(pg.TypeTable, schema="core"):
    CLEANING = 1
    MAINTENANCE = 2
```
<!-- /dorm:schema -->

<!-- dorm:schema Region, Dormitory -->
```python title="examples/schema/ · Region, Dormitory"
class Region(CoreTable):
    region_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[Code] = pg.col(unique=True)
    name: Col[str]
    parent_region_id: Col[int | None] = pg.col(default=None)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.ForeignKey(
                local_refs=(cls.parent_region_id,),
                ref_cols=(cls.region_id,),
                on_delete=pg.enums.OnDelete.SET_NULL,
                deferrable=True,
                initially_deferred=True,
            ),
        )


class Dormitory(CoreTable):
    dormitory_id: Col[int] = pg.pk(default=pg.identity())
    region_id: Col[int | None] = pg.fk(Region, on_delete=pg.enums.OnDelete.SET_NULL, default=None)
    code: Col[Code] = pg.col(unique=True)
    name: Col[str]
    city: Col[str]
    country: Col[Country]
    timezone: Col[str]
    check_in: Col[time] = pg.col(default=time(15, 0))
    check_out: Col[time] = pg.col(default=time(11, 0))
    city_tax: Col[Money] = pg.col(default=Decimal("2.50"))
    opened_on: Col[date]
```
<!-- /dorm:schema -->

## `desk` schema — Guests, bookings, billing, views & routines

`DESK_TABLES` owns guest profiles, group bookings, temporal room assignments and rates, tenant-scoped rate plans and quotes, single-table inheritance payments (`CardPayment`, `BankTransfer`, `VoucherPayment`), guest reviews and append-only archives, plus typed views (`DormitoryHeadcount`, `DormitoryRevenue`) and SQL functions (`immutable_unaccent`, `nightly_price`).

<!-- dorm:erd desk -->
<!-- /dorm:erd -->

<!-- dorm:schema Guest, Booking, BookingGuest, Charge, RoomAssignment, Rate, RatePlan, StayQuote -->
```python title="examples/schema/ · Guest, Booking, BookingGuest, Charge, RoomAssignment, Rate, RatePlan, StayQuote"
class Guest(DeskTable, comment="Registered elephant guests across all dormitories."):
    guest_id: Col[int] = pg.pk(default=pg.identity())
    public_id: Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
    email: Col[Email] = pg.col(
        unique=True, comment="Primary contact email for booking confirmations."
    )
    first_name: Col[str]
    last_name: Col[str]
    full_name: Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
    species_type_id: Col[Species] = pg.col(default=Species.SAVANNA)
    phone: Col[str | None] = pg.col(default=None)
    country: Col[Country | None] = pg.col(default=None)
    birth_date: Col[date | None] = pg.col(default=None)
    loyalty_tier_type_id: Col[LoyaltyTier] = pg.col(default=LoyaltyTier.CALF)
    peanut_points: Col[int] = pg.col(default=0)
    preferences: Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
    marketing_opt_in: Col[bool] = pg.col(default=False)
    created_at: Col[datetime] = pg.created_at()

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Index(cls.last_name, cls.guest_id),
            pg.Index(
                immutable_unaccent(cls.last_name),
                using=pg.enums.IndexMethod.GIN,
                opclass="gin_trgm_ops",
            ),
        )


class Booking(DeskTable):
    booking_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    primary_guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.RESTRICT)
    booking_status_type_id: Col[BookingStatus] = pg.col(default=BookingStatus.CONFIRMED)
    booking_channel_type_id: Col[BookingChannel] = pg.col(default=BookingChannel.DIRECT)
    stay: Col[Range[date]]
    reference_code: Col[str] = pg.col(unique=True)
    created_at: Col[datetime] = pg.created_at()
    updated_at: Col[datetime] = pg.updated_at()

    @classmethod
    def __triggers__(cls) -> tuple[pg.Trigger, ...]:
        return (
            pg.triggers.immutable_columns(cls.reference_code, cls.created_at),
            pg.triggers.stamp(
                cls.updated_at,
                on=(pg.enums.TriggerEvent.INSERT, pg.enums.TriggerEvent.UPDATE),
            ),
        )


class BookingGuest(DeskTable):
    booking_guest_id: Col[int] = pg.pk(default=pg.identity())
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.RESTRICT)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.booking_id, cls.guest_id),)


class Charge(DeskTable):
    charge_id: Col[int] = pg.pk(default=pg.identity())
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    charge_kind_type_id: Col[ChargeKind]
    description: Col[str]
    quantity: Col[pg.Int2] = pg.col(default=1)
    unit_price: Col[Money]
    amount: Col[Money] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.amount, cls.quantity * cls.unit_price),)


class RoomAssignment(DeskTable):
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    stay: Col[Range[date]]
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalPrimaryKey(cls.room_id, cls.stay),)


class Rate(DeskTable):
    rate_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    room_category_type_id: Col[RoomCategory]
    valid_during: Col[Range[date]]
    nightly_price: Col[Money]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalUnique(cls.dormitory_id, cls.room_category_type_id, cls.valid_during),)


class RatePlan(DeskTable):
    """A dormitory's own named price plan; `(dormitory_id, rate_plan_id)` keys tenant-safe refs."""

    rate_plan_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    name: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.dormitory_id, cls.rate_plan_id),)


class StayQuote(DeskTable):
    """A price quoted to a guest; it can only cite its own dormitory's plans.

    Retiring a plan clears just `rate_plan_id` (`ON DELETE SET NULL (rate_plan_id)`), so the quote
    keeps its NOT NULL `dormitory_id` and never leaks across tenants.
    """

    stay_quote_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.CASCADE)
    rate_plan_id: Col[int | None] = pg.col(default=None)
    nightly_price: Col[Money]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.ForeignKey(
                local_refs=(cls.dormitory_id, cls.rate_plan_id),
                ref_cols=(RatePlan.dormitory_id, RatePlan.rate_plan_id),
                on_delete=pg.SetNull(cls.rate_plan_id),
            ),
        )
```
<!-- /dorm:schema -->

<!-- dorm:schema Payment, CardPayment, BankTransfer, VoucherPayment, GuestReview, GuestReviewArchive -->
```python title="examples/schema/ · Payment, CardPayment, BankTransfer, VoucherPayment, GuestReview, GuestReviewArchive"
class Payment(DeskTable):
    payment_id: Col[int] = pg.pk(default=pg.identity())
    payment_method_type_id: Col[PaymentMethodType] = pg.discriminator(PaymentMethodType)
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    amount: Col[Money]
    paid_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)


class CardPayment(Payment, variant=PaymentMethodType.CARD):
    card_last4: Col[str]


class BankTransfer(Payment, variant=PaymentMethodType.TRANSFER):
    iban: Col[str] = pg.col(secret=True)


class VoucherPayment(Payment, variant=PaymentMethodType.VOUCHER):
    voucher_code: Col[str]


class GuestReview(DeskTable):
    guest_review_id: Col[int] = pg.pk(default=pg.identity())
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.CASCADE)
    title: Col[str]
    body: Col[str]
    score: Col[Decimal]
    featured: Col[bool] = pg.col(default=False)
    meta: Col[pg.Jsonb[dict[str, object]]] = pg.col(default_factory=dict)
    created_at: Col[datetime] = pg.created_at()


class GuestReviewArchive(DeskTable):
    guest_review_archive_id: Col[int] = pg.pk(default=pg.identity())
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.CASCADE)
    title: Col[str]
    score: Col[Decimal]
    archived_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)

    @classmethod
    def __triggers__(cls) -> tuple[pg.Trigger, ...]:
        return (
            pg.triggers.forbid(
                pg.enums.TriggerEvent.UPDATE,
                pg.enums.TriggerEvent.DELETE,
                message="GuestReviewArchive is append-only",
            ),
        )
```
<!-- /dorm:schema -->

### `desk` views & SQL functions

<!-- dorm:schema DormitoryHeadcount, DormitoryRevenue, immutable_unaccent, nightly_price -->
```python title="examples/schema/ · DormitoryHeadcount, DormitoryRevenue, immutable_unaccent, nightly_price"
class DormitoryHeadcount(
    pg.View,
    schema="desk",
    comment="Active booking headcount per dormitory.",
):
    dormitory_id: Col[int]
    booking_count: Col[int]

    @classmethod
    def __query__(cls) -> pgt.Select[object]:
        return (
            pg.select(Booking)
            .columns(
                Booking.dormitory_id,
                pg.count(Booking.booking_id).alias("booking_count"),
            )
            .group_by(Booking.dormitory_id)
        )


class DormitoryRevenue(
    pg.MaterializedView,
    schema="desk",
    comment="Materialized payment revenue rollup per dormitory.",
):
    dormitory_id: Col[int]
    payment_count: Col[int]
    total_revenue: Col[Money]

    @classmethod
    def __query__(cls) -> pgt.Select[object]:
        return (
            pg.select(Booking)
            .join(Payment, via=Payment.booking_id)
            .columns(
                Booking.dormitory_id,
                pg.count(Payment.payment_id).alias("payment_count"),
                pg.sum(Payment.amount).alias("total_revenue"),
            )
            .group_by(Booking.dormitory_id)
        )

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.dormitory_id, unique=True),)


@pg.function(
    schema="desk",
    volatility=pg.enums.Volatility.IMMUTABLE,
    parallel=pg.enums.Parallel.SAFE,
    strict=True,
    volatility_override="unaccent dictionary is pinned to public.unaccent",
    extensions=("unaccent",),
)
def immutable_unaccent(value: pg.Arg[str]) -> str:
    return pg.func("public.unaccent", pg.lit("public.unaccent"), value, returns=str)  # ty: ignore[invalid-explicit-return]


@pg.function(
    schema="desk",
    volatility=pg.enums.Volatility.STABLE,
    parallel=pg.enums.Parallel.SAFE,
)
def nightly_price(dorm_id: pg.Arg[int], stay_date: pg.Arg[date]) -> Decimal | None:
    return pg.scalar(  # ty: ignore[invalid-explicit-return]
        pg.select(Rate)
        .columns(Rate.nightly_price)
        .where(pg.and_(Rate.dormitory_id == dorm_id, Rate.valid_during.contains(stay_date)))
        .limit(1)
    )
```
<!-- /dorm:schema -->

## `ops` schema — Rooms, tasks, notes & fixtures

`OPS_TABLES` models physical rooms, class-table inheritance tasks (`Task` → `CleaningTask`, `MaintenanceTask`), optimistically locked `FrontDeskNote`s, and open class-table inheritance room fixtures (`RoomFixture` → `Bath` → `MudBath`, `TrunkShower`).

<!-- dorm:erd ops -->
<!-- /dorm:erd -->

<!-- dorm:schema Room, Task, CleaningTask, MaintenanceTask, FrontDeskNote, RoomFixture, Bath, MudBath, TrunkShower -->
```python title="examples/schema/ · Room, Task, CleaningTask, MaintenanceTask, FrontDeskNote, RoomFixture, Bath, MudBath, TrunkShower"
class Room(OpsTable):
    room_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    number: Col[Code]
    floor: Col[pg.Int2]
    room_category_type_id: Col[RoomCategory]
    max_weight_kg: Col[pg.Int4] = pg.col(default=6_000)
    max_guests: Col[pg.Int2]
    amenities: Col[list[str]] = pg.col(default_factory=list)
    out_of_service: Col[bool] = pg.col(default=False)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Check(cls.max_weight_kg >= 500),
            pg.Check(cls.max_guests.between(1, 8)),
            pg.Unique(cls.dormitory_id, cls.number),
            pg.Index(
                cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
            ),
        )


class Task(OpsTable):
    task_id: Col[int] = pg.pk(default=pg.identity())
    task_kind_type_id: Col[TaskKindType] = pg.discriminator(TaskKindType)
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    summary: Col[str]
    claimed_by: Col[str | None] = pg.col(default=None)
    done: Col[bool] = pg.col(default=False)


class CleaningTask(Task, joined=True, variant=TaskKindType.CLEANING):
    extra_towels: Col[pg.Int2] = pg.col(default=2)
    peanut_refill_kg: Col[pg.Int2] = pg.col(default=5)


class MaintenanceTask(Task, joined=True, variant=TaskKindType.MAINTENANCE):
    requires_welder: Col[bool] = pg.col(default=False)
    parts_cost: Col[Money] = pg.col(default=Decimal("0.00"))


class FrontDeskNote(OpsTable, optimistic_lock=True):
    front_desk_note_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    room_id: Col[int | None] = pg.fk(Room, on_delete=pg.enums.OnDelete.SET_NULL, default=None)
    message: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.dormitory_id, cls.room_id),)


class RoomFixture(OpsTable):
    """Open class-table inheritance: one fixture may play several roles (bath and shower)."""

    room_fixture_id: Col[int] = pg.pk(default=pg.identity())
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    installed_on: Col[date]


class Bath(RoomFixture, joined=True):
    capacity_liters: Col[pg.Int4]


class MudBath(Bath, joined=True):
    mud_temp_c: Col[pg.Int2]


class TrunkShower(RoomFixture, joined=True):
    nozzle_count: Col[pg.Int2]
```
<!-- /dorm:schema -->

## `security` schema — Partitioned telemetry, shifts & triggers

`SECURITY_TABLES` collects range-partitioned `DoorEvent` scans, `SecurityShift` windows guarded by the typed PL/pgSQL trigger function `closed_shift_guard` via the abstract `SecurityDeskLog` mixin, list-partitioned `SecurityAlert`s, and hash-partitioned `KeycardIssue` records.

<!-- dorm:erd security -->
<!-- /dorm:erd -->

<!-- dorm:schema DoorEvent, SecurityShift, closed_shift_guard, SecurityDeskLog, SecurityAlert, KeycardIssue -->
```python title="examples/schema/ · DoorEvent, SecurityShift, closed_shift_guard, SecurityDeskLog, SecurityAlert, KeycardIssue"
class DoorEvent(SecurityTable):
    door_event_id: Col[int] = pg.pk(default=pg.identity())
    scanned_at: Col[datetime] = pg.pk()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.RESTRICT)
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.RESTRICT)
    badge_code: Col[str]
    species_type_id: Col[Species]
    granted: Col[bool]
    weight_kg: Col[float]
    tariff_eur: Col[Money]
    tags: Col[list[str]] = pg.col(default_factory=list)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.PartitionBy.range(cls.scanned_at),)


class SecurityShift(SecurityTable):
    """A security-desk shift; once `closed_at` is set, desk logs cannot cite its `shift_code`."""

    security_shift_id: Col[int] = pg.pk(default=pg.identity())
    shift_code: Col[Code] = pg.col(unique=True)
    closed_at: Col[datetime | None] = pg.col(default=None)


@pg.trigger_function(schema="security")
def closed_shift_guard(tg: pg.TriggerContext[SecurityDeskLog]) -> pg.plpgsql.Body:
    closed_shift = pg.select(SecurityShift).where(
        (SecurityShift.shift_code == tg.new.shift_code) & SecurityShift.closed_at.is_not_null()
    )
    return pg.plpgsql.block(
        pg.plpgsql.if_(
            pg.exists(closed_shift),
            pg.plpgsql.raise_exception(
                "cannot log against a closed security shift",
                errcode="restrict_violation",
            ),
        ),
        pg.plpgsql.return_(tg.new),
    )


class SecurityDeskLog(SecurityTable, abstract=True):
    """Columns every security-desk table shares (an abstract mixin, never a table itself)."""

    logged_by: Col[str]
    shift_code: Col[Code]

    @classmethod
    def __triggers__(cls) -> tuple[pg.Trigger, ...]:
        return (
            pg.Trigger(
                fn=closed_shift_guard,
                timing=pg.enums.TriggerTiming.BEFORE,
                events=(pg.enums.TriggerEvent.INSERT, pg.enums.TriggerEvent.UPDATE),
                for_each=pg.enums.TriggerLevel.ROW,
            ),
        )


class SecurityAlert(SecurityDeskLog):
    security_alert_id: Col[int] = pg.pk(default=pg.identity())
    wing: Col[Code] = pg.pk()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    message: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.PartitionBy.list(cls.wing),)


class KeycardIssue(SecurityDeskLog):
    keycard_issue_id: Col[int] = pg.pk(default=pg.identity())
    guest_id: Col[int] = pg.pk()
    badge_code: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.PartitionBy.hash(cls.guest_id),
            pg.ForeignKey(
                local_refs=(cls.guest_id,),
                ref_cols=(Guest.guest_id,),
                on_delete=pg.enums.OnDelete.CASCADE,
            ),
        )
```
<!-- /dorm:schema -->

## Special tables — Ephemeral staging, unlogged cache & read-only partitions

Three specialized models live outside `ALL_TABLES` because PostgreSQL manages their lifecycle differently:

- **`StageGuestFeed` (`TEMP_TABLES`, `temp=True`, `ON COMMIT DROP`):** session-local `pg_temp` staging table for 1-RTT `MERGE` ingestion.
- **`RoomAvailability` (`UNLOGGED_TABLES`, `OpsTable, unlogged=True`):** WAL-free ephemeral availability cache for fast front-desk lookups.
- **`DoorEventDefault` (`READ_ONLY_TABLES`, `SecurityTable, read_only=True`):** read-only model targeting `DoorEvent`'s catch-all default partition.

<!-- dorm:schema StageGuestFeed, RoomAvailability, DoorEventDefault -->
```python title="examples/schema/ · StageGuestFeed, RoomAvailability, DoorEventDefault"
class StageGuestFeed(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    email: Col[str]
    first_name: Col[str]
    last_name: Col[str]
    species_type_id: Col[Species]
    country: Col[str | None] = pg.col(default=None)
    loyalty_tier_type_id: Col[LoyaltyTier] = pg.col(default=LoyaltyTier.CALF)
    peanut_points: Col[int] = pg.col(default=0)
    preferences: Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
    marketing_opt_in: Col[bool] = pg.col(default=False)


class RoomAvailability(OpsTable, unlogged=True):
    """Ephemeral unlogged cache of room availability for fast desk lookups."""

    room_availability_id: Col[int] = pg.pk(default=pg.identity())
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    available_on: Col[date]
    is_available: Col[bool] = pg.col(default=True)


class DoorEventDefault(SecurityTable, read_only=True):
    """The night auditor's read-only view of DoorEvent's catch-all partition (late scans)."""

    door_event_id: Col[int]
    scanned_at: Col[datetime]
    room_id: Col[int]
    badge_code: Col[str]
```
<!-- /dorm:schema -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Epilogue](epilogue.md) | [Cookbook →](../cookbook/index.md) |
<!-- /dorm:nav -->
