//! PostgreSQL 18+ `CREATE [OR REPLACE] TRIGGER` and `DROP TRIGGER` DDL emitter.

use pgdorm_ir::push_quoted_ident;

use crate::ddl::qualify_table;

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
mod tests {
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
