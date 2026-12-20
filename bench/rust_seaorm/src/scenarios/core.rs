use crate::dataset::{
    BookingInput, ChargeInput, EventInput, FeedItemInput, MergeDelta, RLS_ROLE,
};
use crate::entities::core::{
    checkout_booking, checkout_charge, door_event, front_desk_note, rate_feed,
};
use rust_decimal::Decimal;
use sea_orm::sea_query::{Expr, Func, OnConflict, Query};
use sea_orm::{
    ActiveValue::Set, ColumnTrait, ConnectionTrait, DatabaseConnection, DbBackend, EntityTrait,
    LoaderTrait, QueryFilter, QueryOrder, QuerySelect, TransactionTrait,
};
use serde::Serialize;
use std::collections::HashMap;

const PG_MAX_PARAMS: usize = 60_000;

#[derive(Serialize)]
struct ChargeOut {
    checkout_charge_id: i64,
    description: String,
    quantity: i32,
    unit_price: Decimal,
}

#[derive(Serialize)]
struct BookingNestedOut {
    checkout_booking_id: i64,
    reference_code: String,
    guest_name: String,
    nights: i32,
    total_eur: Decimal,
    charges: Vec<ChargeOut>,
}

pub async fn tx_checkout(
    db: &DatabaseConnection,
    booking: &BookingInput,
    charges: &[ChargeInput],
) -> Result<(i64, usize), String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let b = checkout_booking::ActiveModel {
        reference_code: Set(booking.reference_code.clone()),
        guest_name: Set(booking.guest_name.clone()),
        nights: Set(booking.nights),
        total_eur: Set(booking.total_eur),
        ..Default::default()
    };
    let created = checkout_booking::Entity::insert(b)
        .exec_with_returning(&txn)
        .await
        .map_err(|e| e.to_string())?;
    let charge_models: Vec<checkout_charge::ActiveModel> = charges
        .iter()
        .map(|c| checkout_charge::ActiveModel {
            checkout_booking_id: Set(created.checkout_booking_id),
            description: Set(c.description.clone()),
            quantity: Set(c.quantity),
            unit_price: Set(c.unit_price),
            ..Default::default()
        })
        .collect();
    checkout_charge::Entity::insert_many(charge_models)
        .exec(&txn)
        .await
        .map_err(|e| e.to_string())?;
    txn.commit().await.map_err(|e| e.to_string())?;
    Ok((created.checkout_booking_id, charges.len()))
}

pub async fn bulk_insert_events(
    db: &DatabaseConnection,
    rows: &[EventInput],
) -> Result<usize, String> {
    let chunk_size = PG_MAX_PARAMS / 5;
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    for chunk in rows.chunks(chunk_size) {
        let models: Vec<door_event::ActiveModel> = chunk
            .iter()
            .map(|r| door_event::ActiveModel {
                category: Set(r.category.clone()),
                code: Set(r.code),
                amount: Set(r.amount),
                active: Set(r.active),
                recorded_at: Set(r.recorded_at),
                ..Default::default()
            })
            .collect();
        door_event::Entity::insert_many(models)
            .exec(&txn)
            .await
            .map_err(|e| e.to_string())?;
    }
    txn.commit().await.map_err(|e| e.to_string())?;
    Ok(rows.len())
}

pub async fn in_lookup_events(db: &DatabaseConnection, codes: &[i32]) -> Result<usize, String> {
    let rows = door_event::Entity::find()
        .filter(door_event::Column::Code.is_in(codes.iter().copied()))
        .all(db)
        .await
        .map_err(|e| e.to_string())?;
    Ok(rows.len())
}

pub async fn bulk_read_events(db: &DatabaseConnection) -> Result<Vec<door_event::Model>, String> {
    door_event::Entity::find()
        .order_by_asc(door_event::Column::DoorEventId)
        .all(db)
        .await
        .map_err(|e| e.to_string())
}

pub async fn api_json_events(db: &DatabaseConnection, limit: u64) -> Result<Vec<u8>, String> {
    let rows = door_event::Entity::find()
        .order_by_asc(door_event::Column::DoorEventId)
        .limit(limit)
        .all(db)
        .await
        .map_err(|e| e.to_string())?;
    serde_json::to_vec(&rows).map_err(|e| e.to_string())
}

pub async fn load_bookings_with_charges(
    db: &DatabaseConnection,
) -> Result<Vec<(String, usize)>, String> {
    let bookings = checkout_booking::Entity::find()
        .order_by_asc(checkout_booking::Column::CheckoutBookingId)
        .all(db)
        .await
        .map_err(|e| e.to_string())?;
    let charges = bookings
        .load_many(checkout_charge::Entity, db)
        .await
        .map_err(|e| e.to_string())?;
    Ok(bookings
        .into_iter()
        .zip(charges)
        .map(|(b, chs)| (b.reference_code, chs.len()))
        .collect())
}

pub async fn merge_feed_items(
    db: &DatabaseConnection,
    feed: &[FeedItemInput],
) -> Result<Vec<MergeDelta>, String> {
    let skus: Vec<String> = feed.iter().map(|r| r.sku.clone()).collect();
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let existing: HashMap<String, rate_feed::Model> = rate_feed::Entity::find()
        .filter(rate_feed::Column::Sku.is_in(skus))
        .all(&txn)
        .await
        .map_err(|e| e.to_string())?
        .into_iter()
        .map(|item| (item.sku.clone(), item))
        .collect();

    let mut deltas = Vec::with_capacity(feed.len());
    let mut models = Vec::with_capacity(feed.len());
    for row in feed {
        if let Some(prev) = existing.get(&row.sku) {
            deltas.push(MergeDelta {
                action: "UPDATE".to_string(),
                sku: row.sku.clone(),
                old_rate: Some(prev.rate),
                new_rate: row.rate,
            });
        } else {
            deltas.push(MergeDelta {
                action: "INSERT".to_string(),
                sku: row.sku.clone(),
                old_rate: None,
                new_rate: row.rate,
            });
        }
        models.push(rate_feed::ActiveModel {
            sku: Set(row.sku.clone()),
            label: Set(row.label.clone()),
            rate: Set(row.rate),
            active: Set(row.active),
            ..Default::default()
        });
    }

    let chunk_size = PG_MAX_PARAMS / 4;
    for chunk in models.chunks(chunk_size) {
        rate_feed::Entity::insert_many(chunk.to_vec())
            .on_conflict(
                OnConflict::column(rate_feed::Column::Sku)
                    .update_columns([
                        rate_feed::Column::Label,
                        rate_feed::Column::Rate,
                        rate_feed::Column::Active,
                    ])
                    .to_owned(),
            )
            .exec(&txn)
            .await
            .map_err(|e| e.to_string())?;
    }
    txn.commit().await.map_err(|e| e.to_string())?;
    Ok(deltas)
}

pub async fn rls_tenant_request(
    db: &DatabaseConnection,
    tenant_id: &str,
    target_code: &str,
    delta: Decimal,
) -> Result<(usize, Decimal), String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let set_stmt = Query::select()
        .expr(Func::cust("set_config").args(["role".into(), RLS_ROLE.into(), true.into()]))
        .expr(Func::cust("set_config").args(["app.tenant_id".into(), tenant_id.into(), true.into()]))
        .to_owned();
    txn.execute(DbBackend::Postgres.build(&set_stmt))
        .await
        .map_err(|e| e.to_string())?;
    let rows = front_desk_note::Entity::find()
        .order_by_asc(front_desk_note::Column::FrontDeskNoteId)
        .all(&txn)
        .await
        .map_err(|e| e.to_string())?;
    let updated = front_desk_note::Entity::update_many()
        .col_expr(
            front_desk_note::Column::Balance,
            Expr::col(front_desk_note::Column::Balance).add(delta),
        )
        .filter(front_desk_note::Column::Code.eq(target_code))
        .exec_with_returning(&txn)
        .await
        .map_err(|e| e.to_string())?;
    txn.commit().await.map_err(|e| e.to_string())?;
    let new_bal = updated
        .into_iter()
        .next()
        .ok_or_else(|| format!("RLS update matched no row for code={target_code}"))?
        .balance;
    Ok((rows.len(), new_bal))
}

pub async fn nested_json_bookings(db: &DatabaseConnection) -> Result<Vec<u8>, String> {
    let bookings = checkout_booking::Entity::find()
        .order_by_asc(checkout_booking::Column::CheckoutBookingId)
        .all(db)
        .await
        .map_err(|e| e.to_string())?;
    let charges_by_bk = bookings
        .load_many(checkout_charge::Entity, db)
        .await
        .map_err(|e| e.to_string())?;
    let payload: Vec<BookingNestedOut> = bookings
        .into_iter()
        .zip(charges_by_bk)
        .map(|(b, chs)| BookingNestedOut {
            checkout_booking_id: b.checkout_booking_id,
            reference_code: b.reference_code,
            guest_name: b.guest_name,
            nights: b.nights,
            total_eur: b.total_eur,
            charges: chs
                .into_iter()
                .map(|c| ChargeOut {
                    checkout_charge_id: c.checkout_charge_id,
                    description: c.description,
                    quantity: c.quantity,
                    unit_price: c.unit_price,
                })
                .collect(),
        })
        .collect();
    serde_json::to_vec(&payload).map_err(|e| e.to_string())
}
