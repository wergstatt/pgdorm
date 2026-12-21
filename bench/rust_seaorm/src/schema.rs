use crate::dataset::{
    BookingInput, ChargeInput, FeedItemInput, RLS_ROLE, StayGraphDataset, TenantItemInput,
};
use crate::entities::pg_native::{booking_companion, job_task, tariff_quote};
use crate::entities::core::{
    checkout_booking, checkout_charge, door_event, front_desk_note, rate_feed,
};
use crate::entities::stay::{
    booking, charge, dormitory, guest, payment, region, room, room_assignment,
};
use sea_orm::{
    ActiveValue::Set, ConnectOptions, ConnectionTrait, Database, DatabaseConnection, DbBackend,
    EntityTrait, Schema, Statement, TransactionTrait,
};
use std::time::Duration;

fn quote_ident(ident: &str) -> String {
    format!("\"{}\"", ident.replace('"', "\"\""))
}

fn with_search_path(dsn: &str, schema: &str) -> String {
    let sep = if dsn.contains('?') { '&' } else { '?' };
    format!("{dsn}{sep}options=-c%20search_path%3D{schema}")
}

pub async fn connect_pool(dsn: &str, schema: &str) -> Result<DatabaseConnection, String> {
    let url = with_search_path(dsn, schema);
    let mut opt = ConnectOptions::new(url);
    opt.max_connections(4)
        .min_connections(1)
        .connect_timeout(Duration::from_secs(10))
        .sqlx_logging(false);
    Database::connect(opt).await.map_err(|e| format!("connect failed: {e}"))
}

pub async fn setup_schema(db: &DatabaseConnection, schema: &str) -> Result<(), String> {
    let q_schema = quote_ident(schema);
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    for sql in [
        format!("DROP SCHEMA IF EXISTS {q_schema} CASCADE"),
        format!("CREATE SCHEMA {q_schema}"),
        format!("SET search_path TO {q_schema}"),
    ] {
        txn.execute(Statement::from_string(DbBackend::Postgres, sql))
            .await
            .map_err(|e| e.to_string())?;
    }

    let builder = DbBackend::Postgres;
    let sc = Schema::new(builder);
    let stmts = [
        sc.create_table_from_entity(door_event::Entity),
        sc.create_table_from_entity(checkout_booking::Entity),
        sc.create_table_from_entity(checkout_charge::Entity),
        sc.create_table_from_entity(rate_feed::Entity),
        sc.create_table_from_entity(front_desk_note::Entity),
        sc.create_table_from_entity(region::Entity),
        sc.create_table_from_entity(dormitory::Entity),
        sc.create_table_from_entity(room::Entity),
        sc.create_table_from_entity(guest::Entity),
        sc.create_table_from_entity(booking::Entity),
        sc.create_table_from_entity(room_assignment::Entity),
        sc.create_table_from_entity(charge::Entity),
        sc.create_table_from_entity(payment::Entity),
        sc.create_table_from_entity(job_task::Entity),
        sc.create_table_from_entity(tariff_quote::Entity),
        sc.create_table_from_entity(booking_companion::Entity),
    ];
    for create_tbl in stmts {
        let sql = builder.build(&create_tbl);
        txn.execute(sql).await.map_err(|e| e.to_string())?;
    }

    let index_and_rls = [
        format!("CREATE INDEX idx_checkout_charge_booking ON {q_schema}.checkout_charge (checkout_booking_id)"),
        format!("CREATE INDEX idx_front_desk_note_tenant_code ON {q_schema}.front_desk_note (tenant_id, code)"),
        format!("CREATE INDEX idx_dormitory_region ON {q_schema}.dormitory (region_id)"),
        format!("CREATE INDEX idx_room_dormitory ON {q_schema}.room (dormitory_id)"),
        format!("CREATE INDEX idx_booking_guest ON {q_schema}.booking (guest_id)"),
        format!("CREATE INDEX idx_room_assignment_booking ON {q_schema}.room_assignment (booking_id)"),
        format!("CREATE INDEX idx_room_assignment_room ON {q_schema}.room_assignment (room_id)"),
        format!("CREATE INDEX idx_charge_booking ON {q_schema}.charge (booking_id)"),
        format!("CREATE INDEX idx_payment_booking ON {q_schema}.payment (booking_id)"),
        format!(
            "CREATE INDEX idx_job_task_queue ON {q_schema}.job_task (queue_name, state_code, job_task_id)"
        ),
        format!(
            "CREATE INDEX idx_tariff_quote_site_eff ON {q_schema}.tariff_quote (site_num, effective_at DESC)"
        ),
        format!(
            "CREATE INDEX idx_booking_companion_booking ON {q_schema}.booking_companion (booking_id)"
        ),
        format!(
            "CREATE INDEX idx_booking_companion_guest ON {q_schema}.booking_companion (guest_id)"
        ),
        format!("GRANT USAGE ON SCHEMA {q_schema} TO {RLS_ROLE}"),
        format!("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {q_schema} TO {RLS_ROLE}"),
        format!("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {q_schema} TO {RLS_ROLE}"),
        format!("ALTER TABLE {q_schema}.front_desk_note ENABLE ROW LEVEL SECURITY"),
        format!("ALTER TABLE {q_schema}.front_desk_note FORCE ROW LEVEL SECURITY"),
        format!(
            "CREATE POLICY tenant_isolation ON {q_schema}.front_desk_note \
             USING (tenant_id = current_setting('app.tenant_id', true)) \
             WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        ),
    ];
    for sql in index_and_rls {
        txn.execute(Statement::from_string(DbBackend::Postgres, sql))
            .await
            .map_err(|e| e.to_string())?;
    }
    txn.commit().await.map_err(|e| e.to_string())
}

pub async fn clear_events(db: &DatabaseConnection) -> Result<(), String> {
    door_event::Entity::delete_many().exec(db).await.map_err(|e| e.to_string())?;
    Ok(())
}

pub async fn clear_bookings(db: &DatabaseConnection) -> Result<(), String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    checkout_charge::Entity::delete_many().exec(&txn).await.map_err(|e| e.to_string())?;
    checkout_booking::Entity::delete_many().exec(&txn).await.map_err(|e| e.to_string())?;
    txn.commit().await.map_err(|e| e.to_string())
}

pub async fn clear_feed_items(db: &DatabaseConnection) -> Result<(), String> {
    rate_feed::Entity::delete_many().exec(db).await.map_err(|e| e.to_string())?;
    Ok(())
}

pub async fn clear_tenant_items(db: &DatabaseConnection) -> Result<(), String> {
    front_desk_note::Entity::delete_many().exec(db).await.map_err(|e| e.to_string())?;
    Ok(())
}

pub async fn clear_stay_graph(db: &DatabaseConnection) -> Result<(), String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    payment::Entity::delete_many().exec(&txn).await.map_err(|e| e.to_string())?;
    charge::Entity::delete_many().exec(&txn).await.map_err(|e| e.to_string())?;
    room_assignment::Entity::delete_many().exec(&txn).await.map_err(|e| e.to_string())?;
    booking::Entity::delete_many().exec(&txn).await.map_err(|e| e.to_string())?;
    guest::Entity::delete_many().exec(&txn).await.map_err(|e| e.to_string())?;
    room::Entity::delete_many().exec(&txn).await.map_err(|e| e.to_string())?;
    dormitory::Entity::delete_many().exec(&txn).await.map_err(|e| e.to_string())?;
    region::Entity::delete_many().exec(&txn).await.map_err(|e| e.to_string())?;
    txn.commit().await.map_err(|e| e.to_string())
}

pub async fn seed_bookings_with_charges(
    db: &DatabaseConnection,
    items: &[(BookingInput, Vec<ChargeInput>)],
) -> Result<(), String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let booking_models: Vec<checkout_booking::ActiveModel> = items
        .iter()
        .map(|(b, _)| checkout_booking::ActiveModel {
            reference_code: Set(b.reference_code.clone()),
            guest_name: Set(b.guest_name.clone()),
            nights: Set(b.nights),
            total_eur: Set(b.total_eur),
            ..Default::default()
        })
        .collect();
    let inserted = checkout_booking::Entity::insert_many(booking_models)
        .exec_with_returning_many(&txn)
        .await
        .map_err(|e| e.to_string())?;

    let mut charge_models = Vec::new();
    for (b_row, (_, chs)) in inserted.iter().zip(items.iter()) {
        for c in chs {
            charge_models.push(checkout_charge::ActiveModel {
                checkout_booking_id: Set(b_row.checkout_booking_id),
                description: Set(c.description.clone()),
                quantity: Set(c.quantity),
                unit_price: Set(c.unit_price),
                ..Default::default()
            });
        }
    }
    for chunk in charge_models.chunks(10_000) {
        checkout_charge::Entity::insert_many(chunk.to_vec())
            .exec(&txn)
            .await
            .map_err(|e| e.to_string())?;
    }
    txn.commit().await.map_err(|e| e.to_string())
}

pub async fn seed_feed_items(
    db: &DatabaseConnection,
    rows: &[FeedItemInput],
) -> Result<(), String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let models: Vec<rate_feed::ActiveModel> = rows
        .iter()
        .map(|r| rate_feed::ActiveModel {
            sku: Set(r.sku.clone()),
            label: Set(r.label.clone()),
            rate: Set(r.rate),
            active: Set(r.active),
            ..Default::default()
        })
        .collect();
    for chunk in models.chunks(10_000) {
        rate_feed::Entity::insert_many(chunk.to_vec())
            .exec(&txn)
            .await
            .map_err(|e| e.to_string())?;
    }
    txn.commit().await.map_err(|e| e.to_string())
}

pub async fn seed_tenant_items(
    db: &DatabaseConnection,
    rows: &[TenantItemInput],
) -> Result<(), String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let models: Vec<front_desk_note::ActiveModel> = rows
        .iter()
        .map(|r| front_desk_note::ActiveModel {
            tenant_id: Set(r.tenant_id.clone()),
            code: Set(r.code.clone()),
            balance: Set(r.balance),
            ..Default::default()
        })
        .collect();
    for chunk in models.chunks(10_000) {
        front_desk_note::Entity::insert_many(chunk.to_vec())
            .exec(&txn)
            .await
            .map_err(|e| e.to_string())?;
    }
    txn.commit().await.map_err(|e| e.to_string())
}

pub async fn seed_stay_graph(
    db: &DatabaseConnection,
    ds: &StayGraphDataset,
) -> Result<(), String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let reg_ids: Vec<i64> = region::Entity::insert_many(ds.regions.iter().map(|r| {
        region::ActiveModel {
            code: Set(r.code.clone()),
            name: Set(r.name.clone()),
            ..Default::default()
        }
    }))
    .exec_with_returning_many(&txn)
    .await
    .map_err(|e| e.to_string())?
    .into_iter()
    .map(|r| r.region_id)
    .collect();

    let dorm_ids: Vec<i64> = dormitory::Entity::insert_many(ds.dormitories.iter().map(|d| {
        dormitory::ActiveModel {
            region_id: Set(reg_ids[d.region_idx]),
            name: Set(d.name.clone()),
            ..Default::default()
        }
    }))
    .exec_with_returning_many(&txn)
    .await
    .map_err(|e| e.to_string())?
    .into_iter()
    .map(|d| d.dormitory_id)
    .collect();

    let room_ids: Vec<i64> = room::Entity::insert_many(ds.rooms.iter().map(|r| {
        room::ActiveModel {
            dormitory_id: Set(dorm_ids[r.dormitory_idx]),
            number: Set(r.number.clone()),
            floor: Set(r.floor),
            ..Default::default()
        }
    }))
    .exec_with_returning_many(&txn)
    .await
    .map_err(|e| e.to_string())?
    .into_iter()
    .map(|r| r.room_id)
    .collect();

    let guest_ids: Vec<i64> = guest::Entity::insert_many(ds.guests.iter().map(|g| {
        guest::ActiveModel {
            first_name: Set(g.first_name.clone()),
            last_name: Set(g.last_name.clone()),
            loyalty_tier_id: Set(g.loyalty_tier_id),
            ..Default::default()
        }
    }))
    .exec_with_returning_many(&txn)
    .await
    .map_err(|e| e.to_string())?
    .into_iter()
    .map(|g| g.guest_id)
    .collect();

    let bk_ids: Vec<i64> = booking::Entity::insert_many(ds.bookings.iter().map(|b| {
        booking::ActiveModel {
            guest_id: Set(guest_ids[b.guest_idx]),
            reference_code: Set(b.reference_code.clone()),
            status_id: Set(b.status_id),
            nights: Set(b.nights),
            ..Default::default()
        }
    }))
    .exec_with_returning_many(&txn)
    .await
    .map_err(|e| e.to_string())?
    .into_iter()
    .map(|b| b.booking_id)
    .collect();

    let asn_models: Vec<room_assignment::ActiveModel> = ds
        .assignments
        .iter()
        .map(|a| room_assignment::ActiveModel {
            booking_id: Set(bk_ids[a.booking_idx]),
            room_id: Set(room_ids[a.room_idx]),
            assigned_label: Set(a.assigned_label.clone()),
            ..Default::default()
        })
        .collect();
    for chunk in asn_models.chunks(10_000) {
        room_assignment::Entity::insert_many(chunk.to_vec())
            .exec(&txn)
            .await
            .map_err(|e| e.to_string())?;
    }

    let charge_models: Vec<charge::ActiveModel> = ds
        .charges
        .iter()
        .map(|c| charge::ActiveModel {
            booking_id: Set(bk_ids[c.booking_idx]),
            description: Set(c.description.clone()),
            amount: Set(c.amount),
            ..Default::default()
        })
        .collect();
    for chunk in charge_models.chunks(10_000) {
        charge::Entity::insert_many(chunk.to_vec())
            .exec(&txn)
            .await
            .map_err(|e| e.to_string())?;
    }

    let payment_models: Vec<payment::ActiveModel> = ds
        .payments
        .iter()
        .map(|p| payment::ActiveModel {
            booking_id: Set(bk_ids[p.booking_idx]),
            payment_method_id: Set(p.payment_method_id),
            amount: Set(p.amount),
            ..Default::default()
        })
        .collect();
    for chunk in payment_models.chunks(10_000) {
        payment::Entity::insert_many(chunk.to_vec())
            .exec(&txn)
            .await
            .map_err(|e| e.to_string())?;
    }
    txn.commit().await.map_err(|e| e.to_string())
}
