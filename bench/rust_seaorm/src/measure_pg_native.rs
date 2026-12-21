use crate::dataset::{FeedItemInput, dec, make_events};
use crate::measure::{MeasuredScenario, read_server_ms};
use crate::metrics::{measure_memory, measure_work};
use crate::protocol::ScaleSpec;
use crate::scenarios::{core, pg_native};
use crate::schema;
use sea_orm::DatabaseConnection;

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
        other => Err(format!("unknown scenario: {other}")),
    }
}
