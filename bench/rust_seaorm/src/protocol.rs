use crate::dataset::{
    BookingInput, ChargeInput, EventInput, FeedItemInput, StayGraphDataset, TenantItemInput,
};
use crate::measure_pg_native::{JobTaskInput, TariffQuoteInput};
use rust_decimal::Decimal;
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Deserialize)]
pub struct ScaleSpec {
    pub oltp_rows: usize,
    pub json_rows: usize,
    pub split_parents: usize,
    pub split_children_per_parent: usize,
    pub merge_initial: usize,
    pub merge_updates: usize,
    pub merge_inserts: usize,
    pub rls_tenants: usize,
    pub rls_rows_per_tenant: usize,
    pub stay_regions: usize,
    pub stay_dorms: usize,
    pub stay_rooms: usize,
    pub stay_guests: usize,
    pub stay_bookings: usize,
    pub stay_charges_per_booking: usize,
    pub stay_payments_per_booking: usize,
    pub point_lookup_count: usize,
    #[serde(default)]
    pub copy_rows: usize,
    #[serde(default)]
    pub get_or_create_batch: usize,
    #[serde(default)]
    pub queue_tasks: usize,
    #[serde(default)]
    pub queue_claim_batch: usize,
    #[serde(default)]
    pub distinct_sites: usize,
    #[serde(default)]
    pub distinct_quotes_per_site: usize,
    pub warmup: usize,
    pub repeats: usize,
}

#[derive(Debug, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum Request {
    Version,
    Connect {
        dsn: String,
        schema: String,
    },
    SetupSchema,
    Close,
    ClearEvents,
    ClearBookings,
    ClearFeedItems,
    ClearTenantItems,
    ClearStayGraph,
    TxCheckout {
        booking: BookingInput,
        charges: Vec<ChargeInput>,
    },
    BulkInsertEvents {
        rows: Vec<EventInput>,
    },
    InLookupEvents {
        codes: Vec<i32>,
    },
    BulkReadEvents,
    ApiJsonEvents {
        limit: u64,
    },
    SeedBookingsWithCharges {
        items: Vec<(BookingInput, Vec<ChargeInput>)>,
    },
    LoadBookingsWithCharges,
    SeedFeedItems {
        rows: Vec<FeedItemInput>,
    },
    MergeFeedItems {
        feed: Vec<FeedItemInput>,
    },
    SeedTenantItems {
        rows: Vec<TenantItemInput>,
    },
    RlsTenantRequest {
        tenant_id: String,
        target_code: String,
        delta: Decimal,
    },
    NestedJsonBookings,
    SeedStayGraph {
        dataset: StayGraphDataset,
    },
    LoadDeepStayGraph {
        region_codes: Vec<String>,
    },
    ListStayGuestIds {
        limit: u64,
    },
    PointLookupGuests {
        ids: Vec<i64>,
    },
    ListStayWorkflowSeeds,
    WorkflowCheckin {
        guest_id: i64,
        assignment_id: i64,
        ref_code: String,
        nights: i32,
    },
    WorkflowEscalation {
        booking_id: i64,
    },
    GetOrCreateFeedItems {
        batch: Vec<FeedItemInput>,
    },
    ClearJobTasks,
    SeedJobTasks {
        tasks: Vec<JobTaskInput>,
    },
    ResetClaimedTasks,
    ClaimJobBatch {
        queue_name: String,
        worker_id: String,
        limit: u64,
    },
    ClearBookingCompanions,
    SeedBookingCompanions {
        companions_per_booking: usize,
    },
    LoadNestedM2mBookings,
    ClearTariffData,
    SeedTariffQuotes {
        quotes: Vec<TariffQuoteInput>,
    },
    QueryLatestTariffs,
    MeasureScenario {
        scenario: String,
        scale: ScaleSpec,
        #[serde(default)]
        server_pids: Vec<i32>,
    },
}

#[derive(Debug, Serialize)]
pub struct Response {
    pub ok: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub result: Option<serde_json::Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

impl Response {
    pub fn ok(val: serde_json::Value) -> Self {
        Self { ok: true, result: Some(val), error: None }
    }

    pub fn err(msg: impl Into<String>) -> Self {
        Self { ok: false, result: None, error: Some(msg.into()) }
    }
}
