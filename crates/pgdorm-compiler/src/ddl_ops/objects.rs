//! View, materialized view, routine/function, and trigger DDL emitters.

use pgdorm_ir::push_quoted_ident;

use crate::ddl::{qualify_table, quote_ident};
use crate::ddl_ops::ast::DdlStmt;
use crate::ddl_ops::format_pg_type_sql;
use crate::layout::indent_continuations;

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
mod view_tests {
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

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FunctionArg {
    pub name: String,
    pub pg_type: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FunctionVolatility {
    Immutable,
    Stable,
    Volatile,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FunctionParallel {
    Safe,
    Restricted,
    Unsafe,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum FunctionBody {
    ReturnExpr(String),
    BeginAtomic(String),
}

fn format_args(args: &[FunctionArg]) -> String {
    args.iter()
        .map(|arg| {
            format!(
                "{} {}",
                quote_ident(&arg.name),
                format_pg_type_sql(&arg.pg_type)
            )
        })
        .collect::<Vec<_>>()
        .join(", ")
}

pub(super) fn format_arg_types(arg_types: &[String]) -> String {
    arg_types
        .iter()
        .map(|ty| format_pg_type_sql(ty))
        .collect::<Vec<_>>()
        .join(", ")
}

fn format_volatility(volatility: FunctionVolatility) -> &'static str {
    match volatility {
        FunctionVolatility::Immutable => "IMMUTABLE",
        FunctionVolatility::Stable => "STABLE",
        FunctionVolatility::Volatile => "VOLATILE",
    }
}

fn format_parallel(parallel: FunctionParallel) -> &'static str {
    match parallel {
        FunctionParallel::Safe => "PARALLEL SAFE",
        FunctionParallel::Restricted => "PARALLEL RESTRICTED",
        FunctionParallel::Unsafe => "PARALLEL UNSAFE",
    }
}

pub(super) fn compile_routine_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::CreateFunction {
            schema,
            name,
            args,
            returns,
            volatility,
            parallel,
            strict,
            body,
            or_replace,
        } => {
            let replace = if *or_replace { "OR REPLACE " } else { "" };
            let qualified = qualify_table(Some(schema), name);
            let args_sql = format_args(args);
            let ret_sql = format_pg_type_sql(returns);
            let vol_sql = format_volatility(*volatility);
            let par_sql = format_parallel(*parallel);
            let strict_line = if *strict { "STRICT\n" } else { "" };
            let body_sql = match body {
                FunctionBody::ReturnExpr(expr) => format!("RETURN {expr}"),
                FunctionBody::BeginAtomic(sql) => {
                    let trimmed = sql.trim_end_matches(';');
                    let indented = indent_continuations(trimmed, "  ");
                    format!("BEGIN ATOMIC\n  {indented};\nEND")
                }
            };
            format!(
                "CREATE {replace}FUNCTION {qualified}({args_sql})\nRETURNS {ret_sql}\nLANGUAGE sql\n{vol_sql}\n{par_sql}\n{strict_line}{body_sql}"
            )
        }
        DdlStmt::DropFunction {
            schema,
            name,
            arg_types,
            if_exists,
            cascade,
        } => {
            let exists = if *if_exists { "IF EXISTS " } else { "" };
            let qualified = qualify_table(Some(schema), name);
            let types_sql = format_arg_types(arg_types);
            let cascade_sql = if *cascade { " CASCADE" } else { "" };
            format!("DROP FUNCTION {exists}{qualified}({types_sql}){cascade_sql}")
        }
        _ => unreachable!("compile_routine_ddl only handles CreateFunction / DropFunction"),
    }
}

#[cfg(test)]
mod routine_tests {
    use super::*;
    use crate::ddl_ops::compile_ddl;

    #[test]
    fn emits_return_expr_function() {
        let stmt = DdlStmt::CreateFunction {
            schema: "front_desk".to_string(),
            name: "immutable_unaccent".to_string(),
            args: vec![FunctionArg {
                name: "value".to_string(),
                pg_type: "text".to_string(),
            }],
            returns: "text".to_string(),
            volatility: FunctionVolatility::Immutable,
            parallel: FunctionParallel::Safe,
            strict: true,
            body: FunctionBody::ReturnExpr(
                "public.unaccent('public.unaccent', \"value\")".to_string(),
            ),
            or_replace: true,
        };
        let sql = compile_ddl(&stmt);
        assert_eq!(
            sql,
            "CREATE OR REPLACE FUNCTION front_desk.immutable_unaccent(value TEXT)\nRETURNS TEXT\nLANGUAGE sql\nIMMUTABLE\nPARALLEL SAFE\nSTRICT\nRETURN public.unaccent('public.unaccent', \"value\")"
        );
    }

    #[test]
    fn emits_begin_atomic_function_and_drop() {
        let create = DdlStmt::CreateFunction {
            schema: "front_desk".to_string(),
            name: "nightly_price".to_string(),
            args: vec![
                FunctionArg {
                    name: "dorm_id".to_string(),
                    pg_type: "int8".to_string(),
                },
                FunctionArg {
                    name: "stay_date".to_string(),
                    pg_type: "date".to_string(),
                },
            ],
            returns: "numeric".to_string(),
            volatility: FunctionVolatility::Stable,
            parallel: FunctionParallel::Safe,
            strict: false,
            body: FunctionBody::BeginAtomic(
                "SELECT r.\"nightly_price\"\nFROM \"front_desk\".\"rate\" AS r".to_string(),
            ),
            or_replace: false,
        };
        assert_eq!(
            compile_ddl(&create),
            "CREATE FUNCTION front_desk.nightly_price(dorm_id INT8, stay_date DATE)\nRETURNS NUMERIC\nLANGUAGE sql\nSTABLE\nPARALLEL SAFE\nBEGIN ATOMIC\n  SELECT r.\"nightly_price\"\n  FROM \"front_desk\".\"rate\" AS r;\nEND"
        );

        let drop = DdlStmt::DropFunction {
            schema: "front_desk".to_string(),
            name: "nightly_price".to_string(),
            arg_types: vec!["int8".to_string(), "date".to_string()],
            if_exists: true,
            cascade: true,
        };
        assert_eq!(
            compile_ddl(&drop),
            "DROP FUNCTION IF EXISTS front_desk.nightly_price(INT8, DATE) CASCADE"
        );
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TriggerTiming {
    Before,
    After,
    InsteadOf,
}

impl TriggerTiming {
    const fn as_sql(self) -> &'static str {
        match self {
            Self::Before => "BEFORE",
            Self::After => "AFTER",
            Self::InsteadOf => "INSTEAD OF",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TriggerEvent {
    Insert,
    Update,
    Delete,
    Truncate,
}

impl TriggerEvent {
    const fn as_sql(self) -> &'static str {
        match self {
            Self::Insert => "INSERT",
            Self::Update => "UPDATE",
            Self::Delete => "DELETE",
            Self::Truncate => "TRUNCATE",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TriggerLevel {
    Row,
    Statement,
}

impl TriggerLevel {
    const fn as_sql(self) -> &'static str {
        match self {
            Self::Row => "ROW",
            Self::Statement => "STATEMENT",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CreateTriggerSpec {
    pub schema: String,
    pub table: String,
    pub name: String,
    pub timing: TriggerTiming,
    pub events: Vec<TriggerEvent>,
    pub update_of: Vec<String>,
    pub for_each: TriggerLevel,
    pub when_sql: Option<String>,
    pub function_schema: String,
    pub function_name: String,
    pub or_replace: bool,
}

pub(crate) fn compile_create_trigger(spec: &CreateTriggerSpec) -> String {
    let mut out = String::with_capacity(160);
    out.push_str(if spec.or_replace {
        "CREATE OR REPLACE TRIGGER "
    } else {
        "CREATE TRIGGER "
    });
    push_quoted_ident(&mut out, &spec.name);
    out.push_str("\n  ");
    out.push_str(spec.timing.as_sql());
    out.push(' ');
    for (idx, ev) in spec.events.iter().enumerate() {
        if idx > 0 {
            out.push_str(" OR ");
        }
        out.push_str(ev.as_sql());
        if *ev == TriggerEvent::Update && !spec.update_of.is_empty() {
            out.push_str(" OF ");
            for (c_idx, col) in spec.update_of.iter().enumerate() {
                if c_idx > 0 {
                    out.push_str(", ");
                }
                push_quoted_ident(&mut out, col);
            }
        }
    }
    out.push_str(" ON ");
    out.push_str(&qualify_table(Some(&spec.schema), &spec.table));
    out.push_str("\n  FOR EACH ");
    out.push_str(spec.for_each.as_sql());
    if let Some(when_sql) = &spec.when_sql {
        out.push_str("\n  WHEN (");
        out.push_str(when_sql);
        out.push(')');
    }
    out.push_str("\n  EXECUTE FUNCTION ");
    out.push_str(&qualify_table(
        Some(&spec.function_schema),
        &spec.function_name,
    ));
    out.push_str("()");
    out
}

pub(crate) fn compile_drop_trigger(
    schema: &str,
    table: &str,
    name: &str,
    if_exists: bool,
    cascade: bool,
) -> String {
    let mut out = String::from("DROP TRIGGER ");
    if if_exists {
        out.push_str("IF EXISTS ");
    }
    push_quoted_ident(&mut out, name);
    out.push_str(" ON ");
    out.push_str(&qualify_table(Some(schema), table));
    if cascade {
        out.push_str(" CASCADE");
    }
    out
}

#[cfg(test)]
mod trigger_tests {
    use super::*;

    #[test]
    fn emits_create_and_drop_trigger() {
        let sql = compile_create_trigger(&CreateTriggerSpec {
            schema: "front_desk".into(),
            table: "booking".into(),
            name: "tr_booking_stamp".into(),
            timing: TriggerTiming::Before,
            events: vec![TriggerEvent::Insert, TriggerEvent::Update],
            update_of: vec!["stay".into()],
            for_each: TriggerLevel::Row,
            when_sql: Some("NEW.\"stay\" IS NOT NULL".into()),
            function_schema: "front_desk".into(),
            function_name: "tr_fn_booking_stamp".into(),
            or_replace: true,
        });
        assert_eq!(
            sql,
            "CREATE OR REPLACE TRIGGER tr_booking_stamp\n  BEFORE INSERT OR UPDATE OF stay ON front_desk.booking\n  FOR EACH ROW\n  WHEN (NEW.\"stay\" IS NOT NULL)\n  EXECUTE FUNCTION front_desk.tr_fn_booking_stamp()"
        );
        let drop_sql =
            compile_drop_trigger("front_desk", "booking", "tr_booking_stamp", true, false);
        assert_eq!(
            drop_sql,
            "DROP TRIGGER IF EXISTS tr_booking_stamp ON front_desk.booking"
        );
    }

    #[test]
    fn emits_all_timings_events_levels_and_drop_cascade() {
        let after_stmt = compile_create_trigger(&CreateTriggerSpec {
            schema: "audit".into(),
            table: "event".into(),
            name: "tr_event_audit".into(),
            timing: TriggerTiming::After,
            events: vec![
                TriggerEvent::Update,
                TriggerEvent::Delete,
                TriggerEvent::Truncate,
            ],
            update_of: vec!["status".into(), "payload".into()],
            for_each: TriggerLevel::Statement,
            when_sql: None,
            function_schema: "audit".into(),
            function_name: "log_event".into(),
            or_replace: false,
        });
        assert_eq!(
            after_stmt,
            "CREATE TRIGGER tr_event_audit\n  AFTER UPDATE OF status, payload OR DELETE OR TRUNCATE ON audit.event\n  FOR EACH STATEMENT\n  EXECUTE FUNCTION audit.log_event()"
        );

        let instead_of = compile_create_trigger(&CreateTriggerSpec {
            schema: "public".into(),
            table: "guest_view".into(),
            name: "tr_guest_view_ins".into(),
            timing: TriggerTiming::InsteadOf,
            events: vec![TriggerEvent::Insert],
            update_of: vec![],
            for_each: TriggerLevel::Row,
            when_sql: None,
            function_schema: "public".into(),
            function_name: "handle_guest_view".into(),
            or_replace: true,
        });
        assert!(instead_of.contains("INSTEAD OF INSERT ON public.guest_view"));

        assert_eq!(
            compile_drop_trigger("audit", "event", "tr_event_audit", false, true),
            "DROP TRIGGER tr_event_audit ON audit.event CASCADE"
        );
    }
}
