use crate::dataset::FeedItemInput;
use crate::entities::core::rate_feed;
use sea_orm::sea_query::OnConflict;
use sea_orm::{
    ActiveValue::Set, ColumnTrait, DatabaseConnection, EntityTrait, QueryFilter, TransactionTrait,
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
