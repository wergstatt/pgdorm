use chrono::{DateTime, Utc};
use rust_decimal::Decimal;
use sea_orm::entity::prelude::*;
use serde::Serialize;

pub mod door_event {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel, Serialize)]
    #[sea_orm(table_name = "door_event")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub door_event_id: i64,
        pub category: String,
        pub code: i32,
        #[sea_orm(column_type = "Decimal(Some((12, 2)))")]
        pub amount: Decimal,
        pub active: bool,
        pub recorded_at: DateTime<Utc>,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {}

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod checkout_booking {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel, Serialize)]
    #[sea_orm(table_name = "checkout_booking")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub checkout_booking_id: i64,
        pub reference_code: String,
        pub guest_name: String,
        pub nights: i32,
        #[sea_orm(column_type = "Decimal(Some((12, 2)))")]
        pub total_eur: Decimal,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {
        #[sea_orm(has_many = "super::checkout_charge::Entity")]
        Charges,
    }

    impl Related<super::checkout_charge::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Charges.def()
        }
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod checkout_charge {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel, Serialize)]
    #[sea_orm(table_name = "checkout_charge")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub checkout_charge_id: i64,
        pub checkout_booking_id: i64,
        pub description: String,
        pub quantity: i32,
        #[sea_orm(column_type = "Decimal(Some((12, 2)))")]
        pub unit_price: Decimal,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {
        #[sea_orm(
            belongs_to = "super::checkout_booking::Entity",
            from = "Column::CheckoutBookingId",
            to = "super::checkout_booking::Column::CheckoutBookingId",
            on_delete = "Cascade"
        )]
        Booking,
    }

    impl Related<super::checkout_booking::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Booking.def()
        }
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod rate_feed {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel, Serialize)]
    #[sea_orm(table_name = "rate_feed")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub rate_feed_id: i64,
        #[sea_orm(unique)]
        pub sku: String,
        pub label: String,
        #[sea_orm(column_type = "Decimal(Some((10, 2)))")]
        pub rate: Decimal,
        pub active: bool,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {}

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod front_desk_note {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel, Serialize)]
    #[sea_orm(table_name = "front_desk_note")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub front_desk_note_id: i64,
        pub tenant_id: String,
        #[sea_orm(unique)]
        pub code: String,
        #[sea_orm(column_type = "Decimal(Some((12, 2)))")]
        pub balance: Decimal,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {}

    impl ActiveModelBehavior for ActiveModel {}
}
