use crate::dataset::{
    FeedItemInput, STATUS_CONFIRMED, dec, make_events, make_stay_graph_dataset,
};
use crate::entities::pg_native::{booking_companion, job_task, tariff_quote};
use crate::entities::stay::{booking, guest};
use crate::measure::{MeasuredScenario, read_server_ms};
use crate::metrics::{measure_memory, measure_work};
use crate::protocol::ScaleSpec;
use crate::scenarios::{core, pg_native};
use crate::schema;
use chrono::{DateTime, Duration, TimeZone, Utc};
use rust_decimal::Decimal;
use sea_orm::sea_query::Expr;
use sea_orm::{
    ActiveValue::Set, ColumnTrait, DatabaseConnection, EntityTrait, QueryFilter, QueryOrder,
    TransactionTrait,
};
use serde::Deserialize;

#[derive(Clone, Debug, Deserialize)]
pub struct JobTaskInput {
    pub queue_name: String,
    pub payload: String,
    pub state_code: i32,
}

#[derive(Clone, Debug, Deserialize)]
pub struct TariffQuoteInput {
    pub site_num: i32,
    pub effective_at: DateTime<Utc>,
    pub nightly_rate: Decimal,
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

pub fn make_job_tasks(n: usize) -> Vec<JobTaskInput> {
    (0..n)
        .map(|i| JobTaskInput {
            queue_name: "housekeeping".to_string(),
            payload: format!("clean-room-{:03}:shift-{i:05}", (i % 200) + 1),
            state_code: 0,
        })
        .collect()
}

pub fn make_latest_tariff_dataset(
    n_sites: usize,
    quotes_per_site: usize,
) -> (Vec<TariffQuoteInput>, Vec<(i32, Decimal)>) {
    let base_ts = Utc.with_ymd_and_hms(2026, 7, 1, 0, 0, 0).unwrap();
    let mut quotes = Vec::with_capacity(n_sites * quotes_per_site);
    let mut expected = Vec::with_capacity(n_sites);
    for d in 0..n_sites {
        let site_num = (d + 1) as i32;
        let mut last_rate = Decimal::ZERO;
        for q in 0..quotes_per_site {
            let ts = base_ts + Duration::minutes((q * 60 + d) as i64);
            let rate = dec(&format!("{}.{:02}", 80 + (d * 3 + q) % 120, (q * 13) % 100));
            quotes.push(TariffQuoteInput { site_num, effective_at: ts, nightly_rate: rate });
            last_rate = rate;
        }
        expected.push((site_num, last_rate));
    }
    (quotes, expected)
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

pub async fn clear_booking_companions(db: &DatabaseConnection) -> Result<(), String> {
    booking_companion::Entity::delete_many().exec(db).await.map_err(|e| e.to_string())?;
    Ok(())
}

pub async fn seed_booking_companions(
    db: &DatabaseConnection,
    companions_per_booking: usize,
) -> Result<(), String> {
    let bk_ids: Vec<i64> = booking::Entity::find()
        .order_by_asc(booking::Column::BookingId)
        .all(db)
        .await
        .map_err(|e| e.to_string())?
        .into_iter()
        .map(|b| b.booking_id)
        .collect();
    let guest_ids: Vec<i64> = guest::Entity::find()
        .order_by_asc(guest::Column::GuestId)
        .all(db)
        .await
        .map_err(|e| e.to_string())?
        .into_iter()
        .map(|g| g.guest_id)
        .collect();
    let mut models = Vec::with_capacity(bk_ids.len() * companions_per_booking);
    for (b_idx, &bid) in bk_ids.iter().enumerate() {
        for c in 0..companions_per_booking {
            let g_idx = (b_idx * 3 + c + 1) % guest_ids.len();
            models.push(booking_companion::ActiveModel {
                booking_id: Set(bid),
                guest_id: Set(guest_ids[g_idx]),
                ..Default::default()
            });
        }
    }
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    for chunk in models.chunks(5_000) {
        booking_companion::Entity::insert_many(chunk.to_vec())
            .exec(&txn)
            .await
            .map_err(|e| e.to_string())?;
    }
    txn.commit().await.map_err(|e| e.to_string())
}

pub async fn clear_tariff_data(db: &DatabaseConnection) -> Result<(), String> {
    tariff_quote::Entity::delete_many().exec(db).await.map_err(|e| e.to_string())?;
    Ok(())
}

pub async fn seed_tariff_quotes(
    db: &DatabaseConnection,
    quotes: &[TariffQuoteInput],
) -> Result<(), String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let q_models: Vec<tariff_quote::ActiveModel> = quotes
        .iter()
        .map(|q| tariff_quote::ActiveModel {
            site_num: Set(q.site_num),
            effective_at: Set(q.effective_at),
            nightly_rate: Set(q.nightly_rate),
            ..Default::default()
        })
        .collect();
    for chunk in q_models.chunks(10_000) {
        tariff_quote::Entity::insert_many(chunk.to_vec())
            .exec(&txn)
            .await
            .map_err(|e| e.to_string())?;
    }
    txn.commit().await.map_err(|e| e.to_string())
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
        "nested_m2m_api" => {
            let ds = make_stay_graph_dataset(
                scale.stay_regions,
                scale.stay_dorms,
                scale.stay_rooms,
                scale.stay_guests,
                scale.stay_bookings,
                scale.stay_charges_per_booking,
                scale.stay_payments_per_booking,
            );
            let expected = ds.bookings.iter().filter(|b| b.status_id == STATUS_CONFIRMED).count();
            clear_booking_companions(db).await?;
            schema::clear_stay_graph(db).await?;
            schema::seed_stay_graph(db, &ds).await?;
            seed_booking_companions(db, 2).await?;
            let verify = |rows: &Vec<pg_native::NestedM2mRow>| {
                if rows.len() != expected {
                    Err(format!("nested_m2m_api got {}, expected {expected}", rows.len()))
                } else {
                    Ok(())
                }
            };
            let work = measure_work(
                scale.warmup,
                scale.repeats,
                server_pids,
                || async { Ok(()) },
                || pg_native::load_nested_m2m_bookings(db),
                verify,
                || read_server_ms(stats_db),
            )
            .await?;
            let memory = measure_memory(
                expected,
                || async { Ok(()) },
                || pg_native::load_nested_m2m_bookings(db),
                verify,
            )
            .await?;
            Ok(MeasuredScenario { work, memory })
        }
        "distinct_on_latest" => {
            let (quotes, expected) =
                make_latest_tariff_dataset(scale.distinct_sites, scale.distinct_quotes_per_site);
            clear_tariff_data(db).await?;
            seed_tariff_quotes(db, &quotes).await?;
            let verify = |rows: &Vec<tariff_quote::Model>| {
                let got: Vec<(i32, Decimal)> =
                    rows.iter().map(|r| (r.site_num, r.nightly_rate)).collect();
                if got != expected {
                    Err(format!(
                        "distinct_on_latest mismatch: got {} vs {}",
                        got.len(),
                        expected.len()
                    ))
                } else {
                    Ok(())
                }
            };
            let work = measure_work(
                scale.warmup,
                scale.repeats,
                server_pids,
                || async { Ok(()) },
                || pg_native::query_latest_tariffs(db),
                verify,
                || read_server_ms(stats_db),
            )
            .await?;
            let memory = measure_memory(
                expected.len(),
                || async { Ok(()) },
                || pg_native::query_latest_tariffs(db),
                verify,
            )
            .await?;
            Ok(MeasuredScenario { work, memory })
        }
        other => Err(format!("unknown scenario: {other}")),
    }
}
