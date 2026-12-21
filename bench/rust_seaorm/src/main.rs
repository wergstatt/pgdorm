mod dataset;
mod entities;
mod measure;
mod measure_extended;
mod measure_pg_native;
mod metrics;
mod protocol;
mod scenarios;
mod schema;
mod stay_dataset;

use protocol::{Request, Response};
use scenarios::{core, pg_native, stay, workflow};
use sea_orm::{ConnectOptions, Database, DatabaseConnection};
use serde_json::{Value, json};
use std::io::{self, BufRead, Write};
use std::time::Duration;

const LOCKFILE: &str = include_str!("../Cargo.lock");

fn seaorm_version() -> &'static str {
    let mut lines = LOCKFILE.lines();
    while let Some(line) = lines.next() {
        if line.trim() == "name = \"sea-orm\""
            && let Some(ver_line) = lines.next()
            && let Some(rest) = ver_line.trim().strip_prefix("version = \"")
            && let Some(ver) = rest.strip_suffix('"')
        {
            return ver;
        }
    }
    "1.1"
}

struct ServerState {
    db: Option<DatabaseConnection>,
    stats_db: Option<DatabaseConnection>,
    schema: String,
    dsn: String,
}

impl ServerState {
    fn new() -> Self {
        Self { db: None, stats_db: None, schema: String::new(), dsn: String::new() }
    }

    fn db(&self) -> Result<&DatabaseConnection, String> {
        self.db.as_ref().ok_or_else(|| "not connected".to_string())
    }
}

async fn connect_stats(dsn: &str) -> Option<DatabaseConnection> {
    let mut opt = ConnectOptions::new(dsn.to_string());
    opt.max_connections(1)
        .min_connections(1)
        .connect_timeout(Duration::from_secs(5))
        .sqlx_logging(false);
    let conn = Database::connect(opt).await.ok()?;
    // Probe pg_stat_statements once so non-extension servers skip the query during measurement.
    let probe = sea_orm::Statement::from_string(
        sea_orm::DbBackend::Postgres,
        "SELECT COALESCE(SUM(total_exec_time), 0) FROM pg_stat_statements",
    );
    sea_orm::ConnectionTrait::query_one(&conn, probe).await.ok()?;
    Some(conn)
}

async fn dispatch(state: &mut ServerState, req: Request) -> Result<Value, String> {
    match req {
        Request::Version => Ok(json!(seaorm_version())),
        Request::Connect { dsn, schema } => {
            if let Some(old) = state.db.take() {
                let _ = old.close().await;
            }
            let conn = schema::connect_pool(&dsn, &schema).await?;
            if state.dsn != dsn {
                if let Some(old_stats) = state.stats_db.take() {
                    let _ = old_stats.close().await;
                }
                state.stats_db = connect_stats(&dsn).await;
                state.dsn = dsn;
            }
            state.schema = schema;
            state.db = Some(conn);
            Ok(json!({ "connected": true }))
        }
        Request::SetupSchema => {
            schema::setup_schema(state.db()?, &state.schema).await?;
            Ok(json!({ "ok": true }))
        }
        Request::Close => {
            if let Some(old) = state.db.take() {
                let _ = old.close().await;
            }
            Ok(json!({ "closed": true }))
        }
        Request::ClearEvents => {
            schema::clear_events(state.db()?).await?;
            Ok(json!({ "ok": true }))
        }
        Request::ClearBookings => {
            schema::clear_bookings(state.db()?).await?;
            Ok(json!({ "ok": true }))
        }
        Request::ClearFeedItems => {
            schema::clear_feed_items(state.db()?).await?;
            Ok(json!({ "ok": true }))
        }
        Request::ClearTenantItems => {
            schema::clear_tenant_items(state.db()?).await?;
            Ok(json!({ "ok": true }))
        }
        Request::ClearStayGraph => {
            schema::clear_stay_graph(state.db()?).await?;
            Ok(json!({ "ok": true }))
        }
        Request::TxCheckout { booking, charges } => {
            let (bid, cnt) = core::tx_checkout(state.db()?, &booking, &charges).await?;
            Ok(json!([bid, cnt]))
        }
        Request::BulkInsertEvents { rows } => {
            let n = core::bulk_insert_events(state.db()?, &rows).await?;
            Ok(json!(n))
        }
        Request::InLookupEvents { codes } => {
            let n = core::in_lookup_events(state.db()?, &codes).await?;
            Ok(json!(n))
        }
        Request::BulkReadEvents => {
            let rows = core::bulk_read_events(state.db()?).await?;
            Ok(json!(rows.len()))
        }
        Request::ApiJsonEvents { limit } => {
            let bytes = core::api_json_events(state.db()?, limit).await?;
            let text = String::from_utf8(bytes).map_err(|e| e.to_string())?;
            Ok(json!(text))
        }
        Request::SeedBookingsWithCharges { items } => {
            schema::seed_bookings_with_charges(state.db()?, &items).await?;
            Ok(json!({ "ok": true }))
        }
        Request::LoadBookingsWithCharges => {
            let res = core::load_bookings_with_charges(state.db()?).await?;
            Ok(json!(res))
        }
        Request::SeedFeedItems { rows } => {
            schema::seed_feed_items(state.db()?, &rows).await?;
            Ok(json!({ "ok": true }))
        }
        Request::MergeFeedItems { feed } => {
            let deltas = core::merge_feed_items(state.db()?, &feed).await?;
            serde_json::to_value(deltas).map_err(|e| e.to_string())
        }
        Request::SeedTenantItems { rows } => {
            schema::seed_tenant_items(state.db()?, &rows).await?;
            Ok(json!({ "ok": true }))
        }
        Request::RlsTenantRequest { tenant_id, target_code, delta } => {
            let (cnt, bal) =
                core::rls_tenant_request(state.db()?, &tenant_id, &target_code, delta).await?;
            Ok(json!([cnt, bal.to_string()]))
        }
        Request::NestedJsonBookings => {
            let bytes = core::nested_json_bookings(state.db()?).await?;
            let text = String::from_utf8(bytes).map_err(|e| e.to_string())?;
            Ok(json!(text))
        }
        Request::SeedStayGraph { dataset } => {
            schema::seed_stay_graph(state.db()?, &dataset).await?;
            Ok(json!({ "ok": true }))
        }
        Request::LoadDeepStayGraph { region_codes } => {
            let rows = stay::load_deep_stay_graph(state.db()?, &region_codes).await?;
            let digests: Vec<_> = rows.iter().map(|r| r.to_digest()).collect();
            serde_json::to_value(digests).map_err(|e| e.to_string())
        }
        Request::ListStayGuestIds { limit } => {
            let ids = stay::list_stay_guest_ids(state.db()?, limit).await?;
            Ok(json!(ids))
        }
        Request::PointLookupGuests { ids } => {
            let names = stay::point_lookup_guests(state.db()?, &ids).await?;
            Ok(json!(names))
        }
        Request::ListStayWorkflowSeeds => {
            let (g, a, b) = workflow::list_stay_workflow_seeds(state.db()?).await?;
            Ok(json!([g, a, b]))
        }
        Request::WorkflowCheckin { guest_id, assignment_id, ref_code, nights } => {
            let (bid, total) =
                workflow::workflow_checkin(state.db()?, guest_id, assignment_id, &ref_code, nights)
                    .await?;
            Ok(json!([bid, total.to_string()]))
        }
        Request::WorkflowEscalation { booking_id } => {
            let (cid, surcharge, status_id) =
                workflow::workflow_escalation(state.db()?, booking_id).await?;
            Ok(json!([cid, surcharge.to_string(), status_id]))
        }
        Request::GetOrCreateFeedItems { batch } => {
            let res = pg_native::get_or_create_feed_items(state.db()?, &batch).await?;
            Ok(json!(res))
        }
        Request::ClearJobTasks => {
            measure_pg_native::clear_job_tasks(state.db()?).await?;
            Ok(json!({ "ok": true }))
        }
        Request::SeedJobTasks { tasks } => {
            measure_pg_native::seed_job_tasks(state.db()?, &tasks).await?;
            Ok(json!({ "ok": true }))
        }
        Request::ResetClaimedTasks => {
            measure_pg_native::reset_claimed_tasks(state.db()?).await?;
            Ok(json!({ "ok": true }))
        }
        Request::ClaimJobBatch { queue_name, worker_id, limit } => {
            let res = pg_native::claim_job_batch(state.db()?, &queue_name, &worker_id, limit).await?;
            Ok(json!(res))
        }
        Request::ClearBookingCompanions => {
            measure_pg_native::clear_booking_companions(state.db()?).await?;
            Ok(json!({ "ok": true }))
        }
        Request::SeedBookingCompanions { companions_per_booking } => {
            measure_pg_native::seed_booking_companions(state.db()?, companions_per_booking).await?;
            Ok(json!({ "ok": true }))
        }
        Request::LoadNestedM2mBookings => {
            let rows = pg_native::load_nested_m2m_bookings(state.db()?).await?;
            Ok(json!(rows.len()))
        }
        Request::ClearTariffData => {
            measure_pg_native::clear_tariff_data(state.db()?).await?;
            Ok(json!({ "ok": true }))
        }
        Request::SeedTariffQuotes { quotes } => {
            measure_pg_native::seed_tariff_quotes(state.db()?, &quotes).await?;
            Ok(json!({ "ok": true }))
        }
        Request::QueryLatestTariffs => {
            let rows = pg_native::query_latest_tariffs(state.db()?).await?;
            let out: Vec<_> = rows
                .into_iter()
                .map(|r| json!([r.site_num, r.nightly_rate.to_string()]))
                .collect();
            Ok(json!(out))
        }
        Request::MeasureScenario { scenario, scale, server_pids } => {
            let db = state.db()?;
            let measured = measure::run_measure_scenario(
                db,
                state.stats_db.as_ref(),
                &scenario,
                &scale,
                &server_pids,
            )
            .await?;
            serde_json::to_value(measured).map_err(|e| e.to_string())
        }
    }
}

#[tokio::main]
async fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.iter().any(|a| a == "--version") {
        println!("{}", seaorm_version());
        return;
    }

    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut state = ServerState::new();
    let mut out = io::BufWriter::new(stdout.lock());

    for line_res in stdin.lock().lines() {
        let line = match line_res {
            Ok(l) if l.trim().is_empty() => continue,
            Ok(l) => l,
            Err(e) => {
                let resp = Response::err(format!("stdin read error: {e}"));
                let _ = writeln!(out, "{}", serde_json::to_string(&resp).unwrap());
                let _ = out.flush();
                break;
            }
        };
        let resp = match serde_json::from_str::<Request>(&line) {
            Ok(req) => match dispatch(&mut state, req).await {
                Ok(val) => Response::ok(val),
                Err(err) => Response::err(err),
            },
            Err(err) => Response::err(format!("invalid request: {err}")),
        };
        let encoded = serde_json::to_string(&resp).unwrap();
        if writeln!(out, "{encoded}").is_err() || out.flush().is_err() {
            break;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::dataset;
    use super::metrics;
    use rust_decimal::Decimal;
    use std::str::FromStr;

    #[test]
    fn counters_snapshot_succeeds() {
        let snap = metrics::read_counters();
        assert!(snap.phys_footprint > 0);
        #[cfg(target_os = "macos")]
        {
            assert!(snap.instructions.is_some());
            assert!(snap.cycles.is_some());
        }
    }

    #[test]
    fn stay_graph_digest_matches_expected_counts() {
        let ds = dataset::make_stay_graph_dataset(4, 8, 40, 60, 80, 5, 1);
        let region_codes = vec!["REG-00".to_string(), "REG-01".to_string()];
        let digest = dataset::expected_stay_graph_digest(&ds, &region_codes);
        assert_eq!(digest.len(), 40);
        assert!(digest.iter().all(|r| r.charge_count == 5 && r.payment_count == 1));
    }

    #[test]
    fn billing_and_escalation_math_match_python() {
        let (charges, total, new_tier) =
            dataset::compute_checkin_billing(2, "R001", dataset::LOYALTY_GOLD, 2, 3);
        assert_eq!(charges.len(), 3);
        assert_eq!(total, Decimal::from_str("315.00").unwrap());
        assert_eq!(new_tier, dataset::LOYALTY_GOLD);

        let (surcharge, status) = dataset::compute_escalation_decision("REG-00", 1, 3);
        assert_eq!(surcharge, Decimal::from_str("37.50").unwrap());
        assert_eq!(status, dataset::STATUS_ESCALATED_PRIORITY);

        let (surcharge2, status2) = dataset::compute_escalation_decision("REG-02", 2, 3);
        assert_eq!(surcharge2, Decimal::from_str("15.00").unwrap());
        assert_eq!(status2, dataset::STATUS_ESCALATED_STANDARD);
    }

    #[test]
    fn feed_dataset_produces_sorted_deltas() {
        let (seed, feed, expected) = dataset::make_feed_dataset(200, 100, 100);
        assert_eq!(seed.len(), 200);
        assert_eq!(feed.len(), 200);
        assert_eq!(expected.len(), 200);
        assert_eq!(expected.iter().filter(|d| d.action == "UPDATE").count(), 100);
        assert_eq!(expected.iter().filter(|d| d.action == "INSERT").count(), 100);
    }
}
