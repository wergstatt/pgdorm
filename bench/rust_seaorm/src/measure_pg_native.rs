use crate::dataset::{FeedItemInput, dec, make_events};
use crate::entities::pg_native::job_task;
use crate::measure::{MeasuredScenario, read_server_ms};
use crate::metrics::{measure_memory, measure_work};
use crate::protocol::ScaleSpec;
use crate::scenarios::{core, pg_native};
use crate::schema;
use sea_orm::sea_query::Expr;
use sea_orm::{
    ActiveValue::Set, ColumnTrait, DatabaseConnection, EntityTrait, QueryFilter, TransactionTrait,
};
use serde::Deserialize;

#[derive(Clone, Debug, Deserialize)]
pub struct JobTaskInput {
    pub queue_name: String,
    pub payload: String,
    pub state_code: i32,
}

pub fn make_job_tasks(n: usize) -> Vec<JobTaskInput> {
    (0..n)
        .map(|i| JobTaskInput {
            queue_name: "housekeeping".to_string(),
            payload: format!("clean-room-{:03}:shift-{i:05}", (i % 200) + 1),
            state_code: 0,
        })
        .collect()
}

pub async fn clear_job_tasks(db: &DatabaseConnection) -> Result<(), String> {
    job_task::Entity::delete_many().exec(db).await.map_err(|e| e.to_string())?;
    Ok(())
}

pub async fn seed_job_tasks(db: &DatabaseConnection, tasks: &[JobTaskInput]) -> Result<(), String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let models: Vec<job_task::ActiveModel> = tasks
        .iter()
        .map(|t| job_task::ActiveModel {
            queue_name: Set(t.queue_name.clone()),
            payload: Set(t.payload.clone()),
            state_code: Set(t.state_code),
            ..Default::default()
        })
        .collect();
    for chunk in models.chunks(5_000) {
        job_task::Entity::insert_many(chunk.to_vec())
            .exec(&txn)
            .await
            .map_err(|e| e.to_string())?;
    }
    txn.commit().await.map_err(|e| e.to_string())
}

pub async fn reset_claimed_tasks(db: &DatabaseConnection) -> Result<(), String> {
    job_task::Entity::update_many()
        .col_expr(job_task::Column::ClaimedBy, Expr::value(Option::<String>::None))
        .col_expr(job_task::Column::StateCode, Expr::value(0i32))
        .filter(job_task::Column::StateCode.ne(0))
        .exec(db)
        .await
        .map_err(|e| e.to_string())?;
    Ok(())
}

pub fn make_get_or_create_dataset(
    total_batch: usize,
) -> (Vec<FeedItemInput>, Vec<FeedItemInput>, Vec<String>) {
    let existing_count = (total_batch * 8) / 10;
    let seed: Vec<FeedItemInput> = (0..existing_count)
        .map(|i| FeedItemInput {
            sku: format!("GOC-{i:06}"),
            label: format!("Canonical SKU {i}"),
            rate: dec(&format!("{}.00", 60 + (i % 100))),
            active: true,
        })
        .collect();
    let batch: Vec<FeedItemInput> = (0..total_batch)
        .map(|i| FeedItemInput {
            sku: format!("GOC-{i:06}"),
            label: format!("Incoming SKU {i}"),
            rate: dec(&format!("{}.00", 60 + (i % 100))),
            active: true,
        })
        .collect();
    let expected = batch.iter().map(|r| r.sku.clone()).collect();
    (seed, batch, expected)
}

pub async fn run_measure_pg_native(
    db: &DatabaseConnection,
    stats_db: Option<&DatabaseConnection>,
    scenario: &str,
    scale: &ScaleSpec,
    server_pids: &[i32],
) -> Result<MeasuredScenario, String> {
    match scenario {
        "copy_ingest" => {
            let events = make_events(scale.copy_rows);
            let expected = scale.copy_rows;
            let verify = |n: &usize| {
                if *n != expected {
                    Err(format!("copy_ingest got {n}, expected {expected}"))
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
        "get_or_create_batch" => {
            let (seed, batch, expected) = make_get_or_create_dataset(scale.get_or_create_batch);
            let reset = || async {
                schema::clear_feed_items(db).await?;
                schema::seed_feed_items(db, &seed).await
            };
            let verify = |rows: &Vec<(i64, String)>| {
                let mut got: Vec<String> = rows.iter().map(|(_, s)| s.clone()).collect();
                got.sort();
                if got != expected {
                    Err(format!("get_or_create_batch mismatch: {} vs {}", got.len(), expected.len()))
                } else {
                    Ok(())
                }
            };
            let work = measure_work(
                scale.warmup,
                scale.repeats,
                server_pids,
                reset,
                || pg_native::get_or_create_feed_items(db, &batch),
                verify,
                || read_server_ms(stats_db),
            )
            .await?;
            let memory = measure_memory(
                batch.len(),
                reset,
                || pg_native::get_or_create_feed_items(db, &batch),
                verify,
            )
            .await?;
            Ok(MeasuredScenario { work, memory })
        }
        "work_queue_claim" => {
            clear_job_tasks(db).await?;
            seed_job_tasks(db, &make_job_tasks(scale.queue_tasks)).await?;
            let k = scale.queue_claim_batch;
            let verify = |rows: &Vec<(i64, String)>| {
                if rows.len() != k {
                    Err(format!("work_queue_claim got {}, expected {k}", rows.len()))
                } else {
                    Ok(())
                }
            };
            let work = measure_work(
                scale.warmup,
                scale.repeats,
                server_pids,
                || reset_claimed_tasks(db),
                || pg_native::claim_job_batch(db, "housekeeping", "worker-1", k as u64),
                verify,
                || read_server_ms(stats_db),
            )
            .await?;
            let memory = measure_memory(
                k,
                || reset_claimed_tasks(db),
                || pg_native::claim_job_batch(db, "housekeeping", "worker-1", k as u64),
                verify,
            )
            .await?;
            Ok(MeasuredScenario { work, memory })
        }
        other => Err(format!("unknown scenario: {other}")),
    }
}
