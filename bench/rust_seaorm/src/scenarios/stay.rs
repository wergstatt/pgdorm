use crate::dataset::{STATUS_CONFIRMED, StayDigestRow};
use crate::entities::stay::{
    booking, charge, dormitory, guest, payment, region, room, room_assignment,
};
use rust_decimal::Decimal;
use sea_orm::{
    ColumnTrait, DatabaseConnection, EntityTrait, JoinType, LoaderTrait, QueryFilter, QueryOrder,
    QuerySelect, RelationTrait, TransactionTrait,
};
use std::collections::HashMap;

pub struct StayGraphRow {
    pub booking: booking::Model,
    pub guest: guest::Model,
    pub room: room::Model,
    pub dorm: dormitory::Model,
    pub region: region::Model,
    pub charges: Vec<charge::Model>,
    pub payments: Vec<payment::Model>,
}

impl StayGraphRow {
    pub fn to_digest(&self) -> StayDigestRow {
        let charge_total: Decimal = self.charges.iter().map(|c| c.amount).sum();
        let payment_total: Decimal = self.payments.iter().map(|p| p.amount).sum();
        StayDigestRow {
            reference_code: self.booking.reference_code.clone(),
            guest_name: format!("{} {}", self.guest.first_name, self.guest.last_name),
            room_number: self.room.number.clone(),
            dorm_name: self.dorm.name.clone(),
            region_code: self.region.code.clone(),
            charge_count: self.charges.len(),
            charge_total: charge_total.round_dp(2),
            payment_count: self.payments.len(),
            payment_total: payment_total.round_dp(2),
        }
    }
}

pub async fn load_deep_stay_graph(
    db: &DatabaseConnection,
    region_codes: &[String],
) -> Result<Vec<StayGraphRow>, String> {
    let bookings = booking::Entity::find()
        .join(JoinType::InnerJoin, booking::Relation::RoomAssignment.def())
        .join(JoinType::InnerJoin, room_assignment::Relation::Room.def())
        .join(JoinType::InnerJoin, room::Relation::Dormitory.def())
        .join(JoinType::InnerJoin, dormitory::Relation::Region.def())
        .filter(booking::Column::StatusId.eq(STATUS_CONFIRMED))
        .filter(region::Column::Code.is_in(region_codes.iter().cloned()))
        .order_by_asc(booking::Column::BookingId)
        .all(db)
        .await
        .map_err(|e| e.to_string())?;
    if bookings.is_empty() {
        return Ok(Vec::new());
    }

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
    let reg_ids: Vec<i64> = dorms.values().map(|d| d.region_id).collect();
    let regions: HashMap<i64, region::Model> = region::Entity::find()
        .filter(region::Column::RegionId.is_in(reg_ids))
        .all(db)
        .await
        .map_err(|e| e.to_string())?
        .into_iter()
        .map(|r| (r.region_id, r))
        .collect();
    let charges_by_bk = bookings.load_many(charge::Entity, db).await.map_err(|e| e.to_string())?;
    let payments_by_bk =
        bookings.load_many(payment::Entity, db).await.map_err(|e| e.to_string())?;

    let mut out = Vec::with_capacity(bookings.len());
    for ((((bk, g_opt), a_opt), chs), pms) in bookings
        .into_iter()
        .zip(guests)
        .zip(assignments)
        .zip(charges_by_bk)
        .zip(payments_by_bk)
    {
        let guest = g_opt.ok_or_else(|| format!("missing guest for booking {}", bk.booking_id))?;
        let asn = a_opt.ok_or_else(|| format!("missing assignment for booking {}", bk.booking_id))?;
        let room = rooms.get(&asn.room_id).cloned().ok_or_else(|| "missing room".to_string())?;
        let dorm =
            dorms.get(&room.dormitory_id).cloned().ok_or_else(|| "missing dorm".to_string())?;
        let region =
            regions.get(&dorm.region_id).cloned().ok_or_else(|| "missing region".to_string())?;
        out.push(StayGraphRow { booking: bk, guest, room, dorm, region, charges: chs, payments: pms });
    }
    Ok(out)
}

pub async fn list_stay_guest_ids(db: &DatabaseConnection, limit: u64) -> Result<Vec<i64>, String> {
    let rows = guest::Entity::find()
        .select_only()
        .column(guest::Column::GuestId)
        .order_by_asc(guest::Column::GuestId)
        .limit(limit)
        .into_tuple::<i64>()
        .all(db)
        .await
        .map_err(|e| e.to_string())?;
    Ok(rows)
}

pub async fn point_lookup_guests(
    db: &DatabaseConnection,
    ids: &[i64],
) -> Result<Vec<String>, String> {
    let mut out = Vec::with_capacity(ids.len());
    for &gid in ids {
        let row = guest::Entity::find_by_id(gid)
            .one(db)
            .await
            .map_err(|e| e.to_string())?
            .ok_or_else(|| format!("guest {gid} not found"))?;
        out.push(format!("{} {}", row.first_name, row.last_name));
    }
    Ok(out)
}

pub async fn repeated_pk_service_reads(
    db: &DatabaseConnection,
    ids: &[i64],
) -> Result<Vec<String>, String> {
    let mut out = Vec::with_capacity(ids.len() * 3);
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    for _layer in 0..3 {
        for &gid in ids {
            let row = guest::Entity::find_by_id(gid)
                .one(&txn)
                .await
                .map_err(|e| e.to_string())?
                .ok_or_else(|| format!("guest {gid} not found"))?;
            out.push(format!("{} {}", row.first_name, row.last_name));
        }
    }
    txn.commit().await.map_err(|e| e.to_string())?;
    Ok(out)
}
