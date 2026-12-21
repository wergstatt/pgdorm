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
