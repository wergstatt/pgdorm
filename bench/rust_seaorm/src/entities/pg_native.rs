use chrono::{DateTime, Utc};
use rust_decimal::Decimal;
use sea_orm::entity::prelude::*;

pub mod job_task {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "job_task")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub job_task_id: i64,
        pub queue_name: String,
        pub payload: String,
        pub claimed_by: Option<String>,
        pub state_code: i32,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {}

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod tariff_quote {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "tariff_quote")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub tariff_quote_id: i64,
        pub site_num: i32,
        pub effective_at: DateTime<Utc>,
        #[sea_orm(column_type = "Decimal(Some((10, 2)))")]
        pub nightly_rate: Decimal,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {}

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod booking_companion {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "booking_companion")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub booking_companion_id: i64,
        pub booking_id: i64,
        pub guest_id: i64,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {
        #[sea_orm(
            belongs_to = "crate::entities::stay::booking::Entity",
            from = "Column::BookingId",
            to = "crate::entities::stay::booking::Column::BookingId",
            on_delete = "Cascade"
        )]
        Booking,
        #[sea_orm(
            belongs_to = "crate::entities::stay::guest::Entity",
            from = "Column::GuestId",
            to = "crate::entities::stay::guest::Column::GuestId",
            on_delete = "Cascade"
        )]
        Guest,
    }

    impl Related<crate::entities::stay::booking::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Booking.def()
        }
    }

    impl Related<crate::entities::stay::guest::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Guest.def()
        }
    }

    impl ActiveModelBehavior for ActiveModel {}
}
