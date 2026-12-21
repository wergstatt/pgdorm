use crate::dataset::FeedItemInput;
use crate::entities::core::rate_feed;
use crate::entities::pg_native::job_task;
use sea_orm::sea_query::{Expr, LockBehavior, LockType, OnConflict};
use sea_orm::{
    ActiveValue::Set, ColumnTrait, DatabaseConnection, EntityTrait, QueryFilter, QueryOrder,
    QuerySelect, TransactionTrait,
};

const PG_MAX_PARAMS: usize = 60_000;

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
