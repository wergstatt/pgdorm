use crate::dataset::{
    STATUS_ESCALATED_PRIORITY, STATUS_ESCALATED_STANDARD, StayDigestRow, TARGET_REGION_CODES,
    expected_stay_graph_digest, make_bookings_and_charges, make_stay_graph_dataset,
    make_tenant_items,
};
use crate::measure::{MeasuredScenario, read_server_ms, verify_nested_json_payload, verify_stay_digest};
use crate::metrics::{measure_memory, measure_work};
use crate::protocol::ScaleSpec;
use crate::scenarios::{core, stay, workflow};
use crate::schema;
use rust_decimal::Decimal;
use sea_orm::DatabaseConnection;
use std::cell::Cell;
use std::str::FromStr;

fn dec(s: &str) -> Decimal {
    Decimal::from_str(s).expect("valid decimal literal")
}

async fn ensure_stay_seeded(db: &DatabaseConnection, scale: &ScaleSpec) -> Result<(), String> {
    let ds = make_stay_graph_dataset(
        scale.stay_regions,
        scale.stay_dorms,
        scale.stay_rooms,
        scale.stay_guests,
        scale.stay_bookings,
        scale.stay_charges_per_booking,
        scale.stay_payments_per_booking,
    );
    schema::clear_stay_graph(db).await?;
    schema::seed_stay_graph(db, &ds).await
}

pub async fn measure_rls_tenant_query(
    db: &DatabaseConnection,
    stats_db: Option<&DatabaseConnection>,
    scale: &ScaleSpec,
    server_pids: &[i32],
) -> Result<MeasuredScenario, String> {
    schema::clear_tenant_items(db).await?;
    schema::seed_tenant_items(db, &make_tenant_items(scale.rls_tenants, scale.rls_rows_per_tenant))
        .await?;
    let seq = Cell::new(0usize);
    let delta = dec("5.00");
    let min_bal = dec("100.00");
    let op = || async {
        let cur = seq.get();
        seq.set(cur + 1);
        let t = cur % scale.rls_tenants;
        let tenant_id = format!("TEN-{t:03}");
        let code = format!("T{t:03}-ITEM-000");
        core::rls_tenant_request(db, &tenant_id, &code, delta).await
    };
    let verify = |res: &(usize, Decimal)| {
        if res.0 != scale.rls_rows_per_tenant {
            return Err(format!(
                "RLS isolation failed: saw {}, expected {}",
                res.0, scale.rls_rows_per_tenant
            ));
        }
        if res.1 <= min_bal {
            return Err(format!("unexpected RLS updated balance: {}", res.1));
        }
        Ok(())
    };
    let work = measure_work(
        scale.warmup,
        scale.repeats,
        server_pids,
        || async { Ok(()) },
        op,
        verify,
        || read_server_ms(stats_db),
    )
    .await?;
    let memory = measure_memory(scale.rls_rows_per_tenant, || async { Ok(()) }, op, verify).await?;
    Ok(MeasuredScenario { work, memory })
}

pub async fn measure_nested_json_api(
    db: &DatabaseConnection,
    stats_db: Option<&DatabaseConnection>,
    scale: &ScaleSpec,
    server_pids: &[i32],
) -> Result<MeasuredScenario, String> {
    schema::clear_bookings(db).await?;
    let items = make_bookings_and_charges(scale.split_parents, scale.split_children_per_parent);
    schema::seed_bookings_with_charges(db, &items).await?;
    let total_rows = scale.split_parents * (1 + scale.split_children_per_parent);
    let verify = |payload: &Vec<u8>| {
        verify_nested_json_payload(payload, scale.split_parents, scale.split_children_per_parent)
    };
    let work = measure_work(
        scale.warmup,
        scale.repeats,
        server_pids,
        || async { Ok(()) },
        || core::nested_json_bookings(db),
        verify,
        || read_server_ms(stats_db),
    )
    .await?;
    let memory =
        measure_memory(total_rows, || async { Ok(()) }, || core::nested_json_bookings(db), verify)
            .await?;
    Ok(MeasuredScenario { work, memory })
}

pub async fn measure_deep_join_graph(
    db: &DatabaseConnection,
    stats_db: Option<&DatabaseConnection>,
    scale: &ScaleSpec,
    server_pids: &[i32],
) -> Result<MeasuredScenario, String> {
    let ds = make_stay_graph_dataset(
        scale.stay_regions,
        scale.stay_dorms,
        scale.stay_rooms,
        scale.stay_guests,
        scale.stay_bookings,
        scale.stay_charges_per_booking,
        scale.stay_payments_per_booking,
    );
    let region_codes: Vec<String> = TARGET_REGION_CODES.iter().map(|s| s.to_string()).collect();
    let expected = expected_stay_graph_digest(&ds, &region_codes);
    schema::clear_stay_graph(db).await?;
    schema::seed_stay_graph(db, &ds).await?;
    let verify = |stays: &Vec<stay::StayGraphRow>| {
        let actual: Vec<StayDigestRow> = stays.iter().map(|s| s.to_digest()).collect();
        verify_stay_digest(&actual, &expected)
    };
    let work = measure_work(
        scale.warmup,
        scale.repeats,
        server_pids,
        || async { Ok(()) },
        || stay::load_deep_stay_graph(db, &region_codes),
        verify,
        || read_server_ms(stats_db),
    )
    .await?;
    let memory = measure_memory(
        expected.len(),
        || async { Ok(()) },
        || stay::load_deep_stay_graph(db, &region_codes),
        verify,
    )
    .await?;
    Ok(MeasuredScenario { work, memory })
}

pub async fn measure_point_lookup(
    db: &DatabaseConnection,
    stats_db: Option<&DatabaseConnection>,
    scale: &ScaleSpec,
    server_pids: &[i32],
) -> Result<MeasuredScenario, String> {
    let mut ids = stay::list_stay_guest_ids(db, scale.point_lookup_count as u64).await?;
    if ids.len() < scale.point_lookup_count {
        ensure_stay_seeded(db, scale).await?;
        ids = stay::list_stay_guest_ids(db, scale.point_lookup_count as u64).await?;
    }
    let expected = ids.len();
    let verify = |names: &Vec<String>| {
        if names.len() != expected || names.iter().any(|s| s.is_empty()) {
            Err(format!("point_lookup expected {expected} names, got {}", names.len()))
        } else {
            Ok(())
        }
    };
    let work = measure_work(
        scale.warmup,
        scale.repeats,
        server_pids,
        || async { Ok(()) },
        || stay::point_lookup_guests(db, &ids),
        verify,
        || read_server_ms(stats_db),
    )
    .await?;
    let memory = measure_memory(
        expected,
        || async { Ok(()) },
        || stay::point_lookup_guests(db, &ids),
        verify,
    )
    .await?;
    Ok(MeasuredScenario { work, memory })
}

pub async fn measure_identity_map_read(
    db: &DatabaseConnection,
    stats_db: Option<&DatabaseConnection>,
    scale: &ScaleSpec,
    server_pids: &[i32],
) -> Result<MeasuredScenario, String> {
    let mut ids = stay::list_stay_guest_ids(db, scale.identity_map_ids as u64).await?;
    if ids.len() < scale.identity_map_ids {
        ensure_stay_seeded(db, scale).await?;
        ids = stay::list_stay_guest_ids(db, scale.identity_map_ids as u64).await?;
    }
    let expected = ids.len() * 3;
    let verify = |names: &Vec<String>| {
        if names.len() != expected || names.iter().any(|s| s.is_empty()) {
            Err(format!("identity_map_read expected {expected} names, got {}", names.len()))
        } else {
            Ok(())
        }
    };
    let work = measure_work(
        scale.warmup,
        scale.repeats,
        server_pids,
        || async { Ok(()) },
        || stay::repeated_pk_service_reads(db, &ids),
        verify,
        || read_server_ms(stats_db),
    )
    .await?;
    let memory = measure_memory(
        expected,
        || async { Ok(()) },
        || stay::repeated_pk_service_reads(db, &ids),
        verify,
    )
    .await?;
    Ok(MeasuredScenario { work, memory })
}

async fn ensure_stay_seeds(db: &DatabaseConnection, scale: &ScaleSpec) -> Result<(i64, i64, i64), String> {
    if let Ok(seeds) = workflow::list_stay_workflow_seeds(db).await {
        return Ok(seeds);
    }
    ensure_stay_seeded(db, scale).await?;
    workflow::list_stay_workflow_seeds(db).await
}

pub async fn measure_workflow_checkin(
    db: &DatabaseConnection,
    stats_db: Option<&DatabaseConnection>,
    scale: &ScaleSpec,
    server_pids: &[i32],
) -> Result<MeasuredScenario, String> {
    let (guest_id, assignment_id, _) = ensure_stay_seeds(db, scale).await?;
    let seq = Cell::new(0usize);
    let op = || async {
        let next = seq.get() + 1;
        seq.set(next);
        let ref_code = format!("WF-CHK-N-{next:06}");
        workflow::workflow_checkin(db, guest_id, assignment_id, &ref_code, 3).await
    };
    let verify = |res: &(i64, Decimal)| {
        if res.0 <= 0 || res.1 <= Decimal::ZERO {
            Err(format!("bad workflow_checkin result: {res:?}"))
        } else {
            Ok(())
        }
    };
    let work = measure_work(
        scale.warmup,
        scale.repeats,
        server_pids,
        || async { Ok(()) },
        op,
        verify,
        || read_server_ms(stats_db),
    )
    .await?;
    let memory = measure_memory(6, || async { Ok(()) }, op, verify).await?;
    Ok(MeasuredScenario { work, memory })
}

pub async fn measure_workflow_escalation(
    db: &DatabaseConnection,
    stats_db: Option<&DatabaseConnection>,
    scale: &ScaleSpec,
    server_pids: &[i32],
) -> Result<MeasuredScenario, String> {
    let (_, _, booking_id) = ensure_stay_seeds(db, scale).await?;
    let verify = |res: &(i64, Decimal, i32)| {
        let valid = res.2 == STATUS_ESCALATED_STANDARD || res.2 == STATUS_ESCALATED_PRIORITY;
        if res.0 <= 0 || res.1 <= Decimal::ZERO || !valid {
            Err(format!("bad workflow_escalation result: {res:?}"))
        } else {
            Ok(())
        }
    };
    let work = measure_work(
        scale.warmup,
        scale.repeats,
        server_pids,
        || async { Ok(()) },
        || workflow::workflow_escalation(db, booking_id),
        verify,
        || read_server_ms(stats_db),
    )
    .await?;
    let memory = measure_memory(6, || async { Ok(()) }, || workflow::workflow_escalation(db, booking_id), verify)
        .await?;
    Ok(MeasuredScenario { work, memory })
}
