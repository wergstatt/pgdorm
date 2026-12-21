use crate::dataset::{
    MergeDelta, StayDigestRow, make_bookings_and_charges, make_checkout_payload, make_events,
    make_feed_dataset,
};
use crate::measure_extended;
use crate::metrics::{MemoryStats, WorkStats, measure_memory, measure_work};
use crate::protocol::ScaleSpec;
use crate::scenarios::core;
use crate::schema;
use sea_orm::{ConnectionTrait, DatabaseConnection, DbBackend, Statement};
use serde::Serialize;
use serde_json::Value;
use std::cell::Cell;

#[derive(Serialize)]
pub struct MeasuredScenario {
    pub work: WorkStats,
    pub memory: MemoryStats,
}

pub async fn read_server_ms(stats_db: Option<&DatabaseConnection>) -> Option<f64> {
    let db = stats_db?;
    let sql = "SELECT COALESCE(SUM(total_exec_time), 0)::double precision AS ms \
               FROM pg_stat_statements \
               WHERE toplevel AND query NOT ILIKE '%pg_stat_statements%'";
    let row = db.query_one(Statement::from_string(DbBackend::Postgres, sql)).await.ok()??;
    row.try_get::<f64>("", "ms").ok()
}

pub fn verify_json_payload(payload: &[u8], expected_rows: usize) -> Result<(), String> {
    let parsed: Value = serde_json::from_slice(payload).map_err(|e| e.to_string())?;
    let arr = parsed.as_array().ok_or_else(|| "expected JSON array".to_string())?;
    if arr.len() != expected_rows {
        return Err(format!("expected {expected_rows} JSON rows, got {}", arr.len()));
    }
    let first = arr.first().ok_or_else(|| "empty JSON array".to_string())?;
    for key in ["category", "code", "amount", "active"] {
        if first.get(key).is_none() {
            return Err(format!("missing JSON key {key}"));
        }
    }
    Ok(())
}

pub fn verify_nested_json_payload(
    payload: &[u8],
    expected_parents: usize,
    expected_children: usize,
) -> Result<(), String> {
    let parsed: Value = serde_json::from_slice(payload).map_err(|e| e.to_string())?;
    let arr = parsed.as_array().ok_or_else(|| "expected JSON array".to_string())?;
    if arr.len() != expected_parents {
        return Err(format!("expected {expected_parents} JSON bookings, got {}", arr.len()));
    }
    let first = arr.first().ok_or_else(|| "empty JSON array".to_string())?;
    for key in ["reference_code", "guest_name", "charges"] {
        if first.get(key).is_none() {
            return Err(format!("missing nested JSON key {key}"));
        }
    }
    let charges = first["charges"].as_array().ok_or_else(|| "charges not array".to_string())?;
    if charges.len() != expected_children {
        return Err(format!("expected {expected_children} nested charges, got {}", charges.len()));
    }
    for key in ["description", "quantity", "unit_price"] {
        if charges[0].get(key).is_none() {
            return Err(format!("missing nested charge key {key}"));
        }
    }
    Ok(())
}

pub fn verify_merge_deltas(actual: &[MergeDelta], expected: &[MergeDelta]) -> Result<(), String> {
    let mut norm = actual.to_vec();
    norm.sort_by(|a, b| a.sku.cmp(&b.sku));
    if norm != expected {
        return Err(format!(
            "merge deltas mismatch: got {} rows, expected {}",
            norm.len(),
            expected.len()
        ));
    }
    Ok(())
}

pub fn verify_stay_digest(actual: &[StayDigestRow], expected: &[StayDigestRow]) -> Result<(), String> {
    let mut norm = actual.to_vec();
    norm.sort_by(|a, b| a.reference_code.cmp(&b.reference_code));
    if norm != expected {
        return Err(format!(
            "deep_join_graph mismatch: got {} stays, expected {}",
            norm.len(),
            expected.len()
        ));
    }
    Ok(())
}

pub async fn run_measure_scenario(
    db: &DatabaseConnection,
    stats_db: Option<&DatabaseConnection>,
    scenario: &str,
    scale: &ScaleSpec,
    server_pids: &[i32],
) -> Result<MeasuredScenario, String> {
    match scenario {
        "pipeline_tx" => measure_pipeline_tx(db, stats_db, scale, server_pids).await,
        "bulk_insert" => measure_bulk_insert(db, stats_db, scale, server_pids).await,
        "bulk_read_oltp" => measure_bulk_read_oltp(db, stats_db, scale, server_pids).await,
        "api_json" => measure_api_json(db, stats_db, scale, server_pids).await,
        "split_load" => measure_split_load(db, stats_db, scale, server_pids).await,
        "staging_merge" => measure_staging_merge(db, stats_db, scale, server_pids).await,
        "rls_tenant_query" => {
            measure_extended::measure_rls_tenant_query(db, stats_db, scale, server_pids).await
        }
        "nested_json_api" => {
            measure_extended::measure_nested_json_api(db, stats_db, scale, server_pids).await
        }
        "deep_join_graph" => {
            measure_extended::measure_deep_join_graph(db, stats_db, scale, server_pids).await
        }
        "point_lookup" => {
            measure_extended::measure_point_lookup(db, stats_db, scale, server_pids).await
        }
        "workflow_checkin" => {
            measure_extended::measure_workflow_checkin(db, stats_db, scale, server_pids).await
        }
        "workflow_escalation" => {
            measure_extended::measure_workflow_escalation(db, stats_db, scale, server_pids).await
        }
        other => {
            crate::measure_pg_native::run_measure_pg_native(
                db,
                stats_db,
                other,
                scale,
                server_pids,
            )
            .await
        }
    }
}

async fn measure_pipeline_tx(
    db: &DatabaseConnection,
    stats_db: Option<&DatabaseConnection>,
    scale: &ScaleSpec,
    server_pids: &[i32],
) -> Result<MeasuredScenario, String> {
    schema::clear_bookings(db).await?;
    let seq = Cell::new(0usize);
    let op = || async {
        let next = seq.get() + 1;
        seq.set(next);
        let (booking, charges) = make_checkout_payload(next);
        core::tx_checkout(db, &booking, &charges).await
    };
    let verify = |res: &(i64, usize)| {
        if res.0 <= 0 || res.1 != 3 {
            Err(format!("bad checkout result: {res:?}"))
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
    let memory = measure_memory(4, || async { Ok(()) }, op, verify).await?;
    Ok(MeasuredScenario { work, memory })
}

async fn measure_bulk_insert(
    db: &DatabaseConnection,
    stats_db: Option<&DatabaseConnection>,
    scale: &ScaleSpec,
    server_pids: &[i32],
) -> Result<MeasuredScenario, String> {
    let events = make_events(scale.oltp_rows);
    let expected = scale.oltp_rows;
    let verify = |n: &usize| {
        if *n != expected {
            Err(format!("inserted {n}, expected {expected}"))
        } else {
            Ok(())
        }
    };
    let work = measure_work(
        scale.warmup,
        scale.repeats,
        server_pids,
        || schema::clear_events(db),
        || core::bulk_insert_events(db, &events),
        verify,
        || read_server_ms(stats_db),
    )
    .await?;
    let memory = measure_memory(
        expected,
        || schema::clear_events(db),
        || core::bulk_insert_events(db, &events),
        verify,
    )
    .await?;
    Ok(MeasuredScenario { work, memory })
}

async fn measure_bulk_read_oltp(
    db: &DatabaseConnection,
    stats_db: Option<&DatabaseConnection>,
    scale: &ScaleSpec,
    server_pids: &[i32],
) -> Result<MeasuredScenario, String> {
    schema::clear_events(db).await?;
    core::bulk_insert_events(db, &make_events(scale.oltp_rows)).await?;
    let expected = scale.oltp_rows;
    let verify = |rows: &Vec<_>| {
        if rows.len() != expected {
            Err(format!("read {}, expected {expected}", rows.len()))
        } else {
            Ok(())
        }
    };
    let work = measure_work(
        scale.warmup,
        scale.repeats,
        server_pids,
        || async { Ok(()) },
        || core::bulk_read_events(db),
        verify,
        || read_server_ms(stats_db),
    )
    .await?;
    let memory =
        measure_memory(expected, || async { Ok(()) }, || core::bulk_read_events(db), verify)
            .await?;
    Ok(MeasuredScenario { work, memory })
}

async fn measure_api_json(
    db: &DatabaseConnection,
    stats_db: Option<&DatabaseConnection>,
    scale: &ScaleSpec,
    server_pids: &[i32],
) -> Result<MeasuredScenario, String> {
    schema::clear_events(db).await?;
    core::bulk_insert_events(db, &make_events(scale.json_rows)).await?;
    let expected = scale.json_rows;
    let verify = |payload: &Vec<u8>| verify_json_payload(payload, expected);
    let work = measure_work(
        scale.warmup,
        scale.repeats,
        server_pids,
        || async { Ok(()) },
        || core::api_json_events(db, expected as u64),
        verify,
        || read_server_ms(stats_db),
    )
    .await?;
    let memory = measure_memory(
        expected,
        || async { Ok(()) },
        || core::api_json_events(db, expected as u64),
        verify,
    )
    .await?;
    Ok(MeasuredScenario { work, memory })
}

async fn measure_split_load(
    db: &DatabaseConnection,
    stats_db: Option<&DatabaseConnection>,
    scale: &ScaleSpec,
    server_pids: &[i32],
) -> Result<MeasuredScenario, String> {
    schema::clear_bookings(db).await?;
    let items = make_bookings_and_charges(scale.split_parents, scale.split_children_per_parent);
    schema::seed_bookings_with_charges(db, &items).await?;
    let total_rows = scale.split_parents * (1 + scale.split_children_per_parent);
    let verify = |res: &Vec<(String, usize)>| {
        if res.len() != scale.split_parents {
            return Err(format!("got {} parents, expected {}", res.len(), scale.split_parents));
        }
        for (_, ch_len) in res {
            if *ch_len != scale.split_children_per_parent {
                return Err(format!(
                    "expected {} charges, got {ch_len}",
                    scale.split_children_per_parent
                ));
            }
        }
        Ok(())
    };
    let work = measure_work(
        scale.warmup,
        scale.repeats,
        server_pids,
        || async { Ok(()) },
        || core::load_bookings_with_charges(db),
        verify,
        || read_server_ms(stats_db),
    )
    .await?;
    let memory = measure_memory(
        total_rows,
        || async { Ok(()) },
        || core::load_bookings_with_charges(db),
        verify,
    )
    .await?;
    Ok(MeasuredScenario { work, memory })
}

async fn measure_staging_merge(
    db: &DatabaseConnection,
    stats_db: Option<&DatabaseConnection>,
    scale: &ScaleSpec,
    server_pids: &[i32],
) -> Result<MeasuredScenario, String> {
    let (seed, feed, expected) =
        make_feed_dataset(scale.merge_initial, scale.merge_updates, scale.merge_inserts);
    let reset = || async {
        schema::clear_feed_items(db).await?;
        schema::seed_feed_items(db, &seed).await
    };
    let verify = |deltas: &Vec<MergeDelta>| verify_merge_deltas(deltas, &expected);
    let work = measure_work(
        scale.warmup,
        scale.repeats,
        server_pids,
        reset,
        || core::merge_feed_items(db, &feed),
        verify,
        || read_server_ms(stats_db),
    )
    .await?;
    let memory =
        measure_memory(feed.len(), reset, || core::merge_feed_items(db, &feed), verify).await?;
    Ok(MeasuredScenario { work, memory })
}
