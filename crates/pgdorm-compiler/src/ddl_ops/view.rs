//! `CREATE/DROP [MATERIALIZED] VIEW` and `REFRESH MATERIALIZED VIEW` DDL compilation.

use crate::ddl::qualify_table;
use crate::ddl_ops::ast::DdlStmt;

pub(super) fn compile_view_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::CreateView {
            schema,
            name,
            query_sql,
            or_replace,
        } => {
            let replace = if *or_replace { "OR REPLACE " } else { "" };
            let target = qualify_table(Some(schema), name);
            format!("CREATE {replace}VIEW {target} AS\n{query_sql}")
        }
        DdlStmt::DropView {
            schema,
            name,
            if_exists,
            cascade,
        } => {
            let ie = if *if_exists { "IF EXISTS " } else { "" };
            let casc = if *cascade { " CASCADE" } else { "" };
            let target = qualify_table(Some(schema), name);
            format!("DROP VIEW {ie}{target}{casc}")
        }
        DdlStmt::CreateMaterializedView {
            schema,
            name,
            query_sql,
            with_data,
            if_not_exists,
        } => {
            let ine = if *if_not_exists { "IF NOT EXISTS " } else { "" };
            let target = qualify_table(Some(schema), name);
            let data = if *with_data {
                "WITH DATA"
            } else {
                "WITH NO DATA"
            };
            format!("CREATE MATERIALIZED VIEW {ine}{target} AS\n{query_sql}\n{data}")
        }
        DdlStmt::RefreshMaterializedView {
            schema,
            name,
            concurrently,
            with_data,
        } => {
            let conc = if *concurrently { "CONCURRENTLY " } else { "" };
            let target = qualify_table(Some(schema), name);
            let data = if *with_data { "" } else { " WITH NO DATA" };
            format!("REFRESH MATERIALIZED VIEW {conc}{target}{data}")
        }
        DdlStmt::DropMaterializedView {
            schema,
            name,
            if_exists,
            cascade,
        } => {
            let ie = if *if_exists { "IF EXISTS " } else { "" };
            let casc = if *cascade { " CASCADE" } else { "" };
            let target = qualify_table(Some(schema), name);
            format!("DROP MATERIALIZED VIEW {ie}{target}{casc}")
        }
        _ => unreachable!("compile_view_ddl only handles view DDL statements"),
    }
}

#[cfg(test)]
mod tests {
    use crate::ddl_ops::{compile_ddl, DdlStmt};

    #[test]
    fn create_and_drop_view() {
        let create = compile_ddl(&DdlStmt::CreateView {
            schema: "front_desk".into(),
            name: "dormitory_headcount".into(),
            query_sql:
                "SELECT d.dormitory_id, count(*) AS guest_count\nFROM front_desk.dormitory AS d"
                    .into(),
            or_replace: true,
        });
        assert_eq!(
            create,
            "CREATE OR REPLACE VIEW front_desk.dormitory_headcount AS\nSELECT d.dormitory_id, count(*) AS guest_count\nFROM front_desk.dormitory AS d"
        );

        let create_plain = compile_ddl(&DdlStmt::CreateView {
            schema: "front_desk".into(),
            name: "dormitory_headcount".into(),
            query_sql: "SELECT 1".into(),
            or_replace: false,
        });
        assert_eq!(
            create_plain,
            "CREATE VIEW front_desk.dormitory_headcount AS\nSELECT 1"
        );

        let drop = compile_ddl(&DdlStmt::DropView {
            schema: "front_desk".into(),
            name: "dormitory_headcount".into(),
            if_exists: true,
            cascade: true,
        });
        assert_eq!(
            drop,
            "DROP VIEW IF EXISTS front_desk.dormitory_headcount CASCADE"
        );
    }

    #[test]
    fn create_refresh_and_drop_materialized_view() {
        let create = compile_ddl(&DdlStmt::CreateMaterializedView {
            schema: "front_desk".into(),
            name: "dormitory_revenue".into(),
            query_sql: "SELECT 1 AS total".into(),
            with_data: true,
            if_not_exists: true,
        });
        assert_eq!(
            create,
            "CREATE MATERIALIZED VIEW IF NOT EXISTS front_desk.dormitory_revenue AS\nSELECT 1 AS total\nWITH DATA"
        );

        let create_no_data = compile_ddl(&DdlStmt::CreateMaterializedView {
            schema: "front_desk".into(),
            name: "dormitory_revenue".into(),
            query_sql: "SELECT 1 AS total".into(),
            with_data: false,
            if_not_exists: false,
        });
        assert_eq!(
            create_no_data,
            "CREATE MATERIALIZED VIEW front_desk.dormitory_revenue AS\nSELECT 1 AS total\nWITH NO DATA"
        );

        let refresh = compile_ddl(&DdlStmt::RefreshMaterializedView {
            schema: "front_desk".into(),
            name: "dormitory_revenue".into(),
            concurrently: true,
            with_data: true,
        });
        assert_eq!(
            refresh,
            "REFRESH MATERIALIZED VIEW CONCURRENTLY front_desk.dormitory_revenue"
        );

        let refresh_no_data = compile_ddl(&DdlStmt::RefreshMaterializedView {
            schema: "front_desk".into(),
            name: "dormitory_revenue".into(),
            concurrently: false,
            with_data: false,
        });
        assert_eq!(
            refresh_no_data,
            "REFRESH MATERIALIZED VIEW front_desk.dormitory_revenue WITH NO DATA"
        );

        let drop = compile_ddl(&DdlStmt::DropMaterializedView {
            schema: "front_desk".into(),
            name: "dormitory_revenue".into(),
            if_exists: true,
            cascade: false,
        });
        assert_eq!(
            drop,
            "DROP MATERIALIZED VIEW IF EXISTS front_desk.dormitory_revenue"
        );
    }
}
