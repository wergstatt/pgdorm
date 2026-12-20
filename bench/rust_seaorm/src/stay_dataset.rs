use crate::dataset::{
    LOYALTY_CALF, LOYALTY_GOLD, LOYALTY_MATRIARCH, LOYALTY_SILVER, PAYMENT_CARD,
    PAYMENT_TRANSFER, PAYMENT_VOUCHER, STATUS_CHECKED_OUT, STATUS_CONFIRMED,
    STATUS_ESCALATED_PRIORITY, STATUS_ESCALATED_STANDARD, TARGET_REGION_CODES, dec,
};
use rust_decimal::Decimal;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};

#[derive(Clone, Debug, Deserialize)]
pub struct StayRegionInput {
    pub code: String,
    pub name: String,
}

#[derive(Clone, Debug, Deserialize)]
pub struct StayDormitoryInput {
    pub region_idx: usize,
    pub name: String,
}

#[derive(Clone, Debug, Deserialize)]
pub struct StayRoomInput {
    pub dormitory_idx: usize,
    pub number: String,
    pub floor: i32,
}

#[derive(Clone, Debug, Deserialize)]
pub struct StayGuestInput {
    pub first_name: String,
    pub last_name: String,
    pub loyalty_tier_id: i32,
}

#[derive(Clone, Debug, Deserialize)]
pub struct StayRoomAssignmentInput {
    pub booking_idx: usize,
    pub room_idx: usize,
    pub assigned_label: String,
}

#[derive(Clone, Debug, Deserialize)]
pub struct StayBookingInput {
    pub guest_idx: usize,
    pub reference_code: String,
    pub status_id: i32,
    pub nights: i32,
}

#[derive(Clone, Debug, Deserialize)]
pub struct StayChargeInput {
    pub booking_idx: usize,
    pub description: String,
    pub amount: Decimal,
}

#[derive(Clone, Debug, Deserialize)]
pub struct StayPaymentInput {
    pub booking_idx: usize,
    pub payment_method_id: i32,
    pub amount: Decimal,
}

#[derive(Clone, Debug, Deserialize)]
pub struct StayGraphDataset {
    pub regions: Vec<StayRegionInput>,
    pub dormitories: Vec<StayDormitoryInput>,
    pub rooms: Vec<StayRoomInput>,
    pub guests: Vec<StayGuestInput>,
    pub assignments: Vec<StayRoomAssignmentInput>,
    pub bookings: Vec<StayBookingInput>,
    pub charges: Vec<StayChargeInput>,
    pub payments: Vec<StayPaymentInput>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct StayDigestRow {
    pub reference_code: String,
    pub guest_name: String,
    pub room_number: String,
    pub dorm_name: String,
    pub region_code: String,
    pub charge_count: usize,
    pub charge_total: Decimal,
    pub payment_count: usize,
    pub payment_total: Decimal,
}

pub fn make_stay_graph_dataset(
    n_regions: usize,
    n_dorms: usize,
    n_rooms: usize,
    n_guests: usize,
    n_bookings: usize,
    charges_per_booking: usize,
    payments_per_booking: usize,
) -> StayGraphDataset {
    let regions = (0..n_regions)
        .map(|i| StayRegionInput {
            code: format!("REG-{i:02}"),
            name: format!("Savanna Sector {i}"),
        })
        .collect();
    let dormitories = (0..n_dorms)
        .map(|i| StayDormitoryInput {
            region_idx: i % n_regions,
            name: format!("Dormitory {i:02}"),
        })
        .collect();
    let rooms: Vec<StayRoomInput> = (0..n_rooms)
        .map(|i| StayRoomInput {
            dormitory_idx: i % n_dorms,
            number: format!("R{i:03}"),
            floor: ((i % 4) + 1) as i32,
        })
        .collect();
    let tiers = [LOYALTY_CALF, LOYALTY_SILVER, LOYALTY_GOLD, LOYALTY_MATRIARCH];
    let guests = (0..n_guests)
        .map(|i| StayGuestInput {
            first_name: "Elephant".to_string(),
            last_name: format!("Guest {i:03}"),
            loyalty_tier_id: tiers[i % tiers.len()],
        })
        .collect();
    let bookings = (0..n_bookings)
        .map(|i| {
            let status_id = if i % 2 == 0 || (rooms[i % n_rooms].dormitory_idx % n_regions) < 2 {
                STATUS_CONFIRMED
            } else {
                STATUS_CHECKED_OUT
            };
            StayBookingInput {
                guest_idx: i % n_guests,
                reference_code: format!("STAY-{i:05}"),
                status_id,
                nights: ((i % 7) + 1) as i32,
            }
        })
        .collect();
    let assignments = (0..n_bookings)
        .map(|i| StayRoomAssignmentInput {
            booking_idx: i,
            room_idx: i % n_rooms,
            assigned_label: format!("ASN-{i:04}"),
        })
        .collect();
    let mut charges = Vec::with_capacity(n_bookings * charges_per_booking);
    for b in 0..n_bookings {
        for c in 0..charges_per_booking {
            charges.push(StayChargeInput {
                booking_idx: b,
                description: format!("Stay line {c} for {b}"),
                amount: dec(&format!("{}.50", 20 + c * 7)),
            });
        }
    }
    let methods = [PAYMENT_CARD, PAYMENT_TRANSFER, PAYMENT_VOUCHER];
    let mut payments = Vec::with_capacity(n_bookings * payments_per_booking);
    for b in 0..n_bookings {
        for p in 0..payments_per_booking {
            payments.push(StayPaymentInput {
                booking_idx: b,
                payment_method_id: methods[(b + p) % methods.len()],
                amount: dec(&format!("{}.00", 100 + (b % 50) * 5)),
            });
        }
    }
    StayGraphDataset {
        regions,
        dormitories,
        rooms,
        guests,
        assignments,
        bookings,
        charges,
        payments,
    }
}

pub fn expected_stay_graph_digest(
    dataset: &StayGraphDataset,
    region_codes: &[String],
) -> Vec<StayDigestRow> {
    let allowed: HashSet<&str> = region_codes.iter().map(String::as_str).collect();
    let mut charge_totals: HashMap<usize, (usize, Decimal)> = HashMap::new();
    for ch in &dataset.charges {
        let entry = charge_totals.entry(ch.booking_idx).or_insert((0, Decimal::ZERO));
        entry.0 += 1;
        entry.1 += ch.amount;
    }
    let mut payment_totals: HashMap<usize, (usize, Decimal)> = HashMap::new();
    for pm in &dataset.payments {
        let entry = payment_totals.entry(pm.booking_idx).or_insert((0, Decimal::ZERO));
        entry.0 += 1;
        entry.1 += pm.amount;
    }
    let asn_by_bk: HashMap<usize, &StayRoomAssignmentInput> =
        dataset.assignments.iter().map(|a| (a.booking_idx, a)).collect();

    let mut rows = Vec::new();
    for (idx, bk) in dataset.bookings.iter().enumerate() {
        if bk.status_id != STATUS_CONFIRMED {
            continue;
        }
        let asn = asn_by_bk[&idx];
        let room = &dataset.rooms[asn.room_idx];
        let dorm = &dataset.dormitories[room.dormitory_idx];
        let region = &dataset.regions[dorm.region_idx];
        if !allowed.contains(region.code.as_str()) {
            continue;
        }
        let guest = &dataset.guests[bk.guest_idx];
        let (c_cnt, c_tot) = charge_totals.get(&idx).copied().unwrap_or((0, Decimal::ZERO));
        let (p_cnt, p_tot) = payment_totals.get(&idx).copied().unwrap_or((0, Decimal::ZERO));
        rows.push(StayDigestRow {
            reference_code: bk.reference_code.clone(),
            guest_name: format!("{} {}", guest.first_name, guest.last_name),
            room_number: room.number.clone(),
            dorm_name: dorm.name.clone(),
            region_code: region.code.clone(),
            charge_count: c_cnt,
            charge_total: c_tot.round_dp(2),
            payment_count: p_cnt,
            payment_total: p_tot.round_dp(2),
        });
    }
    rows.sort_by(|a, b| a.reference_code.cmp(&b.reference_code));
    rows
}

pub fn compute_checkin_billing(
    floor: i32,
    room_number: &str,
    loyalty_tier_id: i32,
    prior_count: usize,
    nights: i32,
) -> (Vec<(String, Decimal)>, Decimal, i32) {
    let nightly = dec("80.00") + dec("15.00") * Decimal::from(floor);
    let rate_mult = match loyalty_tier_id {
        LOYALTY_MATRIARCH => dec("0.80"),
        LOYALTY_GOLD => dec("0.90"),
        LOYALTY_SILVER => dec("0.95"),
        _ => dec("1.00"),
    };
    let room_total = (nightly * Decimal::from(nights) * rate_mult).round_dp(2);
    let city_tax = (dec("3.50") * Decimal::from(nights)).round_dp(2);
    let service_fee = if prior_count > 0 { dec("7.50") } else { dec("12.50") };
    let charges = vec![
        (format!("nightly:{room_number}"), room_total),
        ("city_tax".to_string(), city_tax),
        ("service_fee".to_string(), service_fee),
    ];
    let total = room_total + city_tax + service_fee;
    let new_tier = if prior_count >= 3 {
        LOYALTY_MATRIARCH
    } else if prior_count >= 1 {
        LOYALTY_GOLD
    } else {
        loyalty_tier_id
    };
    (charges, total, new_tier)
}

pub fn compute_escalation_decision(region_code: &str, floor: i32, nights: i32) -> (Decimal, i32) {
    let high_priority = TARGET_REGION_CODES.contains(&region_code) || floor >= 3;
    let surcharge = if high_priority {
        (dec("12.50") * Decimal::from(nights)).round_dp(2)
    } else {
        dec("15.00")
    };
    let new_status = if high_priority {
        STATUS_ESCALATED_PRIORITY
    } else {
        STATUS_ESCALATED_STANDARD
    };
    (surcharge, new_status)
}
