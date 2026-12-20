use chrono::{DateTime, Duration, TimeZone, Utc};
use rust_decimal::Decimal;
use serde::{Deserialize, Serialize};
use std::str::FromStr;

pub use crate::stay_dataset::{
    StayDigestRow, StayGraphDataset, compute_checkin_billing, compute_escalation_decision,
    expected_stay_graph_digest, make_stay_graph_dataset,
};

pub const RLS_ROLE: &str = "bench_rls_user";
pub const TARGET_REGION_CODES: [&str; 2] = ["REG-00", "REG-01"];

pub const LOYALTY_CALF: i32 = 1;
pub const LOYALTY_SILVER: i32 = 2;
pub const LOYALTY_GOLD: i32 = 3;
pub const LOYALTY_MATRIARCH: i32 = 4;

pub const STATUS_CONFIRMED: i32 = 2;
pub const STATUS_CHECKED_IN: i32 = 3;
pub const STATUS_CHECKED_OUT: i32 = 4;
pub const STATUS_ESCALATED_STANDARD: i32 = 6;
pub const STATUS_ESCALATED_PRIORITY: i32 = 7;

pub const PAYMENT_CARD: i32 = 1;
pub const PAYMENT_TRANSFER: i32 = 2;
pub const PAYMENT_VOUCHER: i32 = 3;

const CATEGORIES: [&str; 8] = [
    "checkin",
    "checkout",
    "door_scan",
    "spa_mud",
    "peanut_bar",
    "night_audit",
    "folio_post",
    "sensor_ping",
];

#[derive(Clone, Debug, Deserialize)]
pub struct EventInput {
    pub category: String,
    pub code: i32,
    pub amount: Decimal,
    pub active: bool,
    pub recorded_at: DateTime<Utc>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct BookingInput {
    pub reference_code: String,
    pub guest_name: String,
    pub nights: i32,
    pub total_eur: Decimal,
}

#[derive(Clone, Debug, Deserialize)]
pub struct ChargeInput {
    pub description: String,
    pub quantity: i32,
    pub unit_price: Decimal,
}

#[derive(Clone, Debug, Deserialize)]
pub struct FeedItemInput {
    pub sku: String,
    pub label: String,
    pub rate: Decimal,
    pub active: bool,
}

#[derive(Clone, Debug, Deserialize)]
pub struct TenantItemInput {
    pub tenant_id: String,
    pub code: String,
    pub balance: Decimal,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct MergeDelta {
    pub action: String,
    pub sku: String,
    pub old_rate: Option<Decimal>,
    pub new_rate: Decimal,
}

pub(crate) fn dec(s: &str) -> Decimal {
    Decimal::from_str(s).expect("valid decimal literal")
}

pub fn make_events(n: usize) -> Vec<EventInput> {
    let base_ts = Utc.with_ymd_and_hms(2026, 6, 1, 12, 0, 0).unwrap();
    (0..n)
        .map(|i| EventInput {
            category: CATEGORIES[i & 7].to_string(),
            code: i as i32,
            amount: dec(&format!("{}.{:02}", (i % 1000) + 1, (i * 7) % 100)),
            active: i % 5 != 0,
            recorded_at: base_ts + Duration::seconds(i as i64),
        })
        .collect()
}

pub fn make_checkout_payload(seq: usize) -> (BookingInput, Vec<ChargeInput>) {
    let booking = BookingInput {
        reference_code: format!("PIPE-{seq:06}"),
        guest_name: format!("Jumbo #{seq}"),
        nights: 3,
        total_eur: dec("375.00"),
    };
    let charges = vec![
        ChargeInput {
            description: "Savanna suite nightly rate".to_string(),
            quantity: 3,
            unit_price: dec("100.00"),
        },
        ChargeInput {
            description: "Mud spa evening pass".to_string(),
            quantity: 1,
            unit_price: dec("45.00"),
        },
        ChargeInput {
            description: "Roasted peanut platter".to_string(),
            quantity: 2,
            unit_price: dec("15.00"),
        },
    ];
    (booking, charges)
}

pub fn make_bookings_and_charges(
    n_parents: usize,
    n_children: usize,
) -> Vec<(BookingInput, Vec<ChargeInput>)> {
    (0..n_parents)
        .map(|p| {
            let booking = BookingInput {
                reference_code: format!("GRP-{p:05}"),
                guest_name: format!("Elephant Guest {p}"),
                nights: ((p % 7) + 1) as i32,
                total_eur: dec(&format!("{}.00", (p % 50) * 10 + 120)),
            };
            let charges = (0..n_children)
                .map(|c| ChargeInput {
                    description: format!("Folio line {c} for booking {p}"),
                    quantity: ((c % 3) + 1) as i32,
                    unit_price: dec(&format!("{}.50", 25 + c * 5)),
                })
                .collect();
            (booking, charges)
        })
        .collect()
}

pub fn make_feed_dataset(
    initial: usize,
    updates: usize,
    inserts: usize,
) -> (Vec<FeedItemInput>, Vec<FeedItemInput>, Vec<MergeDelta>) {
    let seed: Vec<FeedItemInput> = (0..initial)
        .map(|i| FeedItemInput {
            sku: format!("SKU-{i:06}"),
            label: format!("Savanna package {i}"),
            rate: dec(&format!("{}.00", 50 + (i % 200))),
            active: true,
        })
        .collect();
    let mut feed = Vec::with_capacity(updates + inserts);
    let mut expected = Vec::with_capacity(updates + inserts);
    let bump = dec("12.50");

    for (i, orig) in seed.iter().take(updates).enumerate() {
        let new_rate = orig.rate + bump;
        feed.push(FeedItemInput {
            sku: orig.sku.clone(),
            label: format!("Savanna package {i} (seasonal)"),
            rate: new_rate,
            active: true,
        });
        expected.push(MergeDelta {
            action: "UPDATE".to_string(),
            sku: orig.sku.clone(),
            old_rate: Some(orig.rate),
            new_rate,
        });
    }
    for j in 0..inserts {
        let idx = initial + j;
        let sku = format!("SKU-{idx:06}");
        let new_rate = dec(&format!("{}.00", 80 + (j % 150)));
        feed.push(FeedItemInput {
            sku: sku.clone(),
            label: format!("New partner package {idx}"),
            rate: new_rate,
            active: true,
        });
        expected.push(MergeDelta {
            action: "INSERT".to_string(),
            sku,
            old_rate: None,
            new_rate,
        });
    }
    expected.sort_by(|a, b| a.sku.cmp(&b.sku));
    (seed, feed, expected)
}

pub fn make_tenant_items(n_tenants: usize, rows_per_tenant: usize) -> Vec<TenantItemInput> {
    let mut out = Vec::with_capacity(n_tenants * rows_per_tenant);
    for t in 0..n_tenants {
        for i in 0..rows_per_tenant {
            out.push(TenantItemInput {
                tenant_id: format!("TEN-{t:03}"),
                code: format!("T{t:03}-ITEM-{i:03}"),
                balance: dec(&format!("{}.00", 100 + i)),
            });
        }
    }
    out
}
