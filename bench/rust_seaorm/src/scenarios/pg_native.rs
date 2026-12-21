use crate::dataset::{FeedItemInput, STATUS_CONFIRMED};
use crate::entities::core::rate_feed;
use crate::entities::pg_native::{booking_companion, job_task, tariff_quote};
use crate::entities::stay::{booking, dormitory, guest, payment, room, room_assignment};
use sea_orm::sea_query::{Expr, LockBehavior, LockType, OnConflict};
use sea_orm::{
    ActiveValue::Set, ColumnTrait, DatabaseConnection, EntityTrait, LoaderTrait, QueryFilter,
    QueryOrder, QuerySelect, TransactionTrait,
};
use std::collections::HashMap;

const PG_MAX_PARAMS: usize = 60_000;

#[allow(dead_code)]
#[derive(Clone, Debug)]
pub struct NestedM2mRow {
    pub booking: booking::Model,
    pub lead: guest::Model,
    pub room: room::Model,
    pub dormitory: dormitory::Model,
    pub companions: Vec<guest::Model>,
    pub payments: Vec<payment::Model>,
}

pub async fn get_or_create_feed_items(
    db: &DatabaseConnection,
    batch: &[FeedItemInput],
) -> Result<Vec<(i64, String)>, String> {
    let skus: Vec<String> = batch.iter().map(|r| r.sku.clone()).collect();
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let models: Vec<rate_feed::ActiveModel> = batch
        .iter()
        .map(|r| rate_feed::ActiveModel {
            sku: Set(r.sku.clone()),
            label: Set(r.label.clone()),
            rate: Set(r.rate),
            active: Set(r.active),
            ..Default::default()
        })
        .collect();
    let chunk_size = PG_MAX_PARAMS / 4;
    for chunk in models.chunks(chunk_size) {
        rate_feed::Entity::insert_many(chunk.to_vec())
            .on_conflict(OnConflict::column(rate_feed::Column::Sku).do_nothing().to_owned())
            .do_nothing()
            .exec(&txn)
            .await
            .map_err(|e| e.to_string())?;
    }
    let rows = rate_feed::Entity::find()
        .filter(rate_feed::Column::Sku.is_in(skus))
        .all(&txn)
        .await
        .map_err(|e| e.to_string())?;
    txn.commit().await.map_err(|e| e.to_string())?;
    Ok(rows.into_iter().map(|r| (r.rate_feed_id, r.sku)).collect())
}

pub async fn claim_job_batch(
    db: &DatabaseConnection,
    queue_name: &str,
    worker_id: &str,
    limit: u64,
) -> Result<Vec<(i64, String)>, String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let candidates = job_task::Entity::find()
        .filter(job_task::Column::QueueName.eq(queue_name))
        .filter(job_task::Column::StateCode.eq(0))
        .order_by_asc(job_task::Column::JobTaskId)
        .limit(limit)
        .lock_with_behavior(LockType::Update, LockBehavior::SkipLocked)
        .all(&txn)
        .await
        .map_err(|e| e.to_string())?;
    if candidates.is_empty() {
        txn.commit().await.map_err(|e| e.to_string())?;
        return Ok(Vec::new());
    }
    let ids: Vec<i64> = candidates.iter().map(|t| t.job_task_id).collect();
    let updated = job_task::Entity::update_many()
        .col_expr(job_task::Column::ClaimedBy, Expr::value(worker_id))
        .col_expr(job_task::Column::StateCode, Expr::value(1))
        .filter(job_task::Column::JobTaskId.is_in(ids))
        .exec_with_returning(&txn)
        .await
        .map_err(|e| e.to_string())?;
    txn.commit().await.map_err(|e| e.to_string())?;
    Ok(updated.into_iter().map(|t| (t.job_task_id, t.payload)).collect())
}

pub async fn load_nested_m2m_bookings(
    db: &DatabaseConnection,
) -> Result<Vec<NestedM2mRow>, String> {
    let bookings = booking::Entity::find()
        .filter(booking::Column::StatusId.eq(STATUS_CONFIRMED))
        .order_by_asc(booking::Column::BookingId)
        .all(db)
        .await
        .map_err(|e| e.to_string())?;
    if bookings.is_empty() {
        return Ok(Vec::new());
    }
    let bk_ids: Vec<i64> = bookings.iter().map(|b| b.booking_id).collect();
    let guests = bookings.load_one(guest::Entity, db).await.map_err(|e| e.to_string())?;
    let assignments = bookings
        .load_one(room_assignment::Entity, db)
        .await
        .map_err(|e| e.to_string())?;
    let room_ids: Vec<i64> =
        assignments.iter().filter_map(|a| a.as_ref().map(|x| x.room_id)).collect();
    let rooms: HashMap<i64, room::Model> = room::Entity::find()
        .filter(room::Column::RoomId.is_in(room_ids))
        .all(db)
        .await
        .map_err(|e| e.to_string())?
        .into_iter()
        .map(|r| (r.room_id, r))
        .collect();
    let dorm_ids: Vec<i64> = rooms.values().map(|r| r.dormitory_id).collect();
    let dorms: HashMap<i64, dormitory::Model> = dormitory::Entity::find()
        .filter(dormitory::Column::DormitoryId.is_in(dorm_ids))
        .all(db)
        .await
        .map_err(|e| e.to_string())?
        .into_iter()
        .map(|d| (d.dormitory_id, d))
        .collect();
    let payments_by_bk =
        bookings.load_many(payment::Entity, db).await.map_err(|e| e.to_string())?;
    let links = booking_companion::Entity::find()
        .filter(booking_companion::Column::BookingId.is_in(bk_ids))
        .order_by_asc(booking_companion::Column::GuestId)
        .all(db)
        .await
        .map_err(|e| e.to_string())?;
    let comp_gids: Vec<i64> = links.iter().map(|l| l.guest_id).collect();
    let comp_guests: HashMap<i64, guest::Model> = guest::Entity::find()
        .filter(guest::Column::GuestId.is_in(comp_gids))
        .all(db)
        .await
        .map_err(|e| e.to_string())?
        .into_iter()
        .map(|g| (g.guest_id, g))
        .collect();
    let mut comp_by_bk: HashMap<i64, Vec<guest::Model>> = HashMap::new();
    for l in links {
        if let Some(g) = comp_guests.get(&l.guest_id) {
            comp_by_bk.entry(l.booking_id).or_default().push(g.clone());
        }
    }

    let mut out = Vec::with_capacity(bookings.len());
    for (((bk, g_opt), a_opt), pms) in
        bookings.into_iter().zip(guests).zip(assignments).zip(payments_by_bk)
    {
        let lead = g_opt.ok_or_else(|| "missing lead guest".to_string())?;
        let asn = a_opt.ok_or_else(|| "missing assignment".to_string())?;
        let rm = rooms.get(&asn.room_id).cloned().ok_or_else(|| "missing room".to_string())?;
        let dorm = dorms.get(&rm.dormitory_id).cloned().ok_or_else(|| "missing dorm".to_string())?;
        let companions = comp_by_bk.remove(&bk.booking_id).unwrap_or_default();
        out.push(NestedM2mRow { booking: bk, lead, room: rm, dormitory: dorm, companions, payments: pms });
    }
    Ok(out)
}

pub async fn query_latest_tariffs(
    db: &DatabaseConnection,
) -> Result<Vec<tariff_quote::Model>, String> {
    tariff_quote::Entity::find()
        .distinct_on([tariff_quote::Column::SiteNum])
        .order_by_asc(tariff_quote::Column::SiteNum)
        .order_by_desc(tariff_quote::Column::EffectiveAt)
        .all(db)
        .await
        .map_err(|e| e.to_string())
}
