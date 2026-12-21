use crate::dataset::make_events;
use crate::measure::{MeasuredScenario, read_server_ms};
use crate::metrics::{measure_memory, measure_work};
use crate::protocol::ScaleSpec;
use crate::scenarios::core;
use crate::schema;
use sea_orm::DatabaseConnection;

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
        other => Err(format!("unknown scenario: {other}")),
    }
}
