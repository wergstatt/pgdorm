use rust_decimal::Decimal;
use sea_orm::entity::prelude::*;

pub mod region {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "region")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub region_id: i64,
        #[sea_orm(unique)]
        pub code: String,
        pub name: String,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {
        #[sea_orm(has_many = "super::dormitory::Entity")]
        Dormitories,
    }

    impl Related<super::dormitory::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Dormitories.def()
        }
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod dormitory {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "dormitory")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub dormitory_id: i64,
        pub region_id: i64,
        pub name: String,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {
        #[sea_orm(
            belongs_to = "super::region::Entity",
            from = "Column::RegionId",
            to = "super::region::Column::RegionId"
        )]
        Region,
        #[sea_orm(has_many = "super::room::Entity")]
        Rooms,
    }

    impl Related<super::region::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Region.def()
        }
    }

    impl Related<super::room::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Rooms.def()
        }
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod room {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "room")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub room_id: i64,
        pub dormitory_id: i64,
        pub number: String,
        pub floor: i32,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {
        #[sea_orm(
            belongs_to = "super::dormitory::Entity",
            from = "Column::DormitoryId",
            to = "super::dormitory::Column::DormitoryId"
        )]
        Dormitory,
        #[sea_orm(has_many = "super::room_assignment::Entity")]
        Assignments,
    }

    impl Related<super::dormitory::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Dormitory.def()
        }
    }

    impl Related<super::room_assignment::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Assignments.def()
        }
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod guest {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "guest")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub guest_id: i64,
        pub first_name: String,
        pub last_name: String,
        pub loyalty_tier_id: i32,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {
        #[sea_orm(has_many = "super::booking::Entity")]
        Bookings,
    }

    impl Related<super::booking::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Bookings.def()
        }
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod booking {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "booking")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub booking_id: i64,
        pub guest_id: i64,
        #[sea_orm(unique)]
        pub reference_code: String,
        pub status_id: i32,
        pub nights: i32,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {
        #[sea_orm(
            belongs_to = "super::guest::Entity",
            from = "Column::GuestId",
            to = "super::guest::Column::GuestId"
        )]
        Guest,
        #[sea_orm(has_one = "super::room_assignment::Entity")]
        RoomAssignment,
        #[sea_orm(has_many = "super::charge::Entity")]
        Charges,
        #[sea_orm(has_many = "super::payment::Entity")]
        Payments,
    }

    impl Related<super::guest::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Guest.def()
        }
    }

    impl Related<super::room_assignment::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::RoomAssignment.def()
        }
    }

    impl Related<super::charge::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Charges.def()
        }
    }

    impl Related<super::payment::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Payments.def()
        }
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod room_assignment {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "room_assignment")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub room_assignment_id: i64,
        pub booking_id: i64,
        pub room_id: i64,
        pub assigned_label: String,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {
        #[sea_orm(
            belongs_to = "super::booking::Entity",
            from = "Column::BookingId",
            to = "super::booking::Column::BookingId"
        )]
        Booking,
        #[sea_orm(
            belongs_to = "super::room::Entity",
            from = "Column::RoomId",
            to = "super::room::Column::RoomId"
        )]
        Room,
    }

    impl Related<super::booking::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Booking.def()
        }
    }

    impl Related<super::room::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Room.def()
        }
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod charge {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "charge")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub charge_id: i64,
        pub booking_id: i64,
        pub description: String,
        #[sea_orm(column_type = "Decimal(Some((12, 2)))")]
        pub amount: Decimal,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {
        #[sea_orm(
            belongs_to = "super::booking::Entity",
            from = "Column::BookingId",
            to = "super::booking::Column::BookingId"
        )]
        Booking,
    }

    impl Related<super::booking::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Booking.def()
        }
    }

    impl ActiveModelBehavior for ActiveModel {}
}

pub mod payment {
    use super::*;

    #[derive(Clone, Debug, PartialEq, Eq, DeriveEntityModel)]
    #[sea_orm(table_name = "payment")]
    pub struct Model {
        #[sea_orm(primary_key)]
        pub payment_id: i64,
        pub booking_id: i64,
        pub payment_method_id: i32,
        #[sea_orm(column_type = "Decimal(Some((12, 2)))")]
        pub amount: Decimal,
    }

    #[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
    pub enum Relation {
        #[sea_orm(
            belongs_to = "super::booking::Entity",
            from = "Column::BookingId",
            to = "super::booking::Column::BookingId"
        )]
        Booking,
    }

    impl Related<super::booking::Entity> for Entity {
        fn to() -> RelationDef {
            Relation::Booking.def()
        }
    }

    impl ActiveModelBehavior for ActiveModel {}
}
