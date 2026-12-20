use crate::dataset::{
    PAYMENT_CARD, STATUS_CHECKED_IN, compute_checkin_billing, compute_escalation_decision,
};
use crate::entities::stay::{
    booking, charge, dormitory, guest, payment, region, room, room_assignment,
};
use rust_decimal::Decimal;
use sea_orm::{
    ActiveValue::Set, ColumnTrait, DatabaseConnection, EntityTrait, JoinType, QueryFilter,
    QueryOrder, QuerySelect, RelationTrait, TransactionTrait,
};

pub async fn list_stay_workflow_seeds(db: &DatabaseConnection) -> Result<(i64, i64, i64), String> {
    let gid = guest::Entity::find()
        .select_only()
        .column(guest::Column::GuestId)
        .order_by_asc(guest::Column::GuestId)
        .limit(1)
        .into_tuple::<i64>()
        .one(db)
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| "no seeded guests".to_string())?;
    let aid = room_assignment::Entity::find()
        .select_only()
        .column(room_assignment::Column::RoomAssignmentId)
        .order_by_asc(room_assignment::Column::RoomAssignmentId)
        .limit(1)
        .into_tuple::<i64>()
        .one(db)
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| "no seeded room assignments".to_string())?;
    let bid = booking::Entity::find()
        .select_only()
        .column(booking::Column::BookingId)
        .order_by_asc(booking::Column::BookingId)
        .limit(1)
        .into_tuple::<i64>()
        .one(db)
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| "no seeded bookings".to_string())?;
    Ok((gid, aid, bid))
}

pub async fn workflow_checkin(
    db: &DatabaseConnection,
    guest_id: i64,
    assignment_id: i64,
    ref_code: &str,
    nights: i32,
) -> Result<(i64, Decimal), String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let g = guest::Entity::find_by_id(guest_id)
        .one(&txn)
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| format!("guest {guest_id} not found"))?;
    let (floor, room_number): (i32, String) = room::Entity::find()
        .select_only()
        .column(room::Column::Floor)
        .column(room::Column::Number)
        .join(JoinType::InnerJoin, room::Relation::Assignments.def())
        .filter(room_assignment::Column::RoomAssignmentId.eq(assignment_id))
        .into_tuple()
        .one(&txn)
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| format!("assignment {assignment_id} not found"))?;
    let prior_ids: Vec<i64> = booking::Entity::find()
        .select_only()
        .column(booking::Column::BookingId)
        .filter(booking::Column::GuestId.eq(guest_id))
        .limit(10)
        .into_tuple()
        .all(&txn)
        .await
        .map_err(|e| e.to_string())?;
    let (charges, total_eur, new_tier) =
        compute_checkin_billing(floor, &room_number, g.loyalty_tier_id, prior_ids.len(), nights);

    let created = booking::Entity::insert(booking::ActiveModel {
        guest_id: Set(guest_id),
        reference_code: Set(ref_code.to_string()),
        status_id: Set(STATUS_CHECKED_IN),
        nights: Set(nights),
        ..Default::default()
    })
    .exec_with_returning(&txn)
    .await
    .map_err(|e| e.to_string())?;
    let charge_models: Vec<charge::ActiveModel> = charges
        .into_iter()
        .map(|(desc, amount)| charge::ActiveModel {
            booking_id: Set(created.booking_id),
            description: Set(desc),
            amount: Set(amount),
            ..Default::default()
        })
        .collect();
    charge::Entity::insert_many(charge_models)
        .exec(&txn)
        .await
        .map_err(|e| e.to_string())?;
    payment::Entity::insert(payment::ActiveModel {
        booking_id: Set(created.booking_id),
        payment_method_id: Set(PAYMENT_CARD),
        amount: Set(total_eur),
        ..Default::default()
    })
    .exec(&txn)
    .await
    .map_err(|e| e.to_string())?;
    guest::Entity::update_many()
        .col_expr(guest::Column::LoyaltyTierId, sea_orm::sea_query::Expr::value(new_tier))
        .filter(guest::Column::GuestId.eq(guest_id))
        .exec(&txn)
        .await
        .map_err(|e| e.to_string())?;
    txn.commit().await.map_err(|e| e.to_string())?;
    Ok((created.booking_id, total_eur))
}

pub async fn workflow_escalation(
    db: &DatabaseConnection,
    booking_id: i64,
) -> Result<(i64, Decimal, i32), String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let bk = booking::Entity::find_by_id(booking_id)
        .one(&txn)
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| format!("booking {booking_id} not found"))?;
    let asn = room_assignment::Entity::find()
        .filter(room_assignment::Column::BookingId.eq(bk.booking_id))
        .one(&txn)
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| format!("assignment for booking {booking_id} not found"))?;
    let rm = room::Entity::find_by_id(asn.room_id)
        .one(&txn)
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| "room not found".to_string())?;
    let dorm = dormitory::Entity::find_by_id(rm.dormitory_id)
        .one(&txn)
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| "dormitory not found".to_string())?;
    let reg = region::Entity::find_by_id(dorm.region_id)
        .one(&txn)
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| "region not found".to_string())?;
    let (surcharge, new_status) = compute_escalation_decision(&reg.code, rm.floor, bk.nights);
    let created = charge::Entity::insert(charge::ActiveModel {
        booking_id: Set(booking_id),
        description: Set(format!("escalation:{}", reg.code)),
        amount: Set(surcharge),
        ..Default::default()
    })
    .exec_with_returning(&txn)
    .await
    .map_err(|e| e.to_string())?;
    booking::Entity::update_many()
        .col_expr(booking::Column::StatusId, sea_orm::sea_query::Expr::value(new_status))
        .filter(booking::Column::BookingId.eq(booking_id))
        .exec(&txn)
        .await
        .map_err(|e| e.to_string())?;
    txn.commit().await.map_err(|e| e.to_string())?;
    Ok((created.charge_id, surcharge, new_status))
}
