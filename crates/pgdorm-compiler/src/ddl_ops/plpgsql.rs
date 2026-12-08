//! Typed PL/pgSQL AST and deterministic PostgreSQL 18+ trigger function DDL emitter.

use pgdorm_ir::push_quoted_ident;

use crate::ddl::qualify_table;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PlpgsqlStmt {
    If {
        cond_sql: String,
        then_stmts: Vec<PlpgsqlStmt>,
        else_stmts: Vec<PlpgsqlStmt>,
    },
    RaiseException {
        message: String,
        args_sql: Vec<String>,
        errcode: Option<String>,
    },
    Assign {
        target: String,
        expr_sql: String,
    },
    Return {
        expr_sql: Option<String>,
    },
}

fn push_indent(out: &mut String, depth: usize) {
    for _ in 0..depth {
        out.push_str("  ");
    }
}

fn push_single_quoted(out: &mut String, s: &str) {
    out.push('\'');
    for ch in s.chars() {
        if ch == '\'' {
            out.push_str("''");
        } else {
            out.push(ch);
        }
    }
    out.push('\'');
}

fn emit_stmts(out: &mut String, stmts: &[PlpgsqlStmt], depth: usize) {
    for stmt in stmts {
        emit_stmt(out, stmt, depth);
    }
}

fn emit_stmt(out: &mut String, stmt: &PlpgsqlStmt, depth: usize) {
    match stmt {
        PlpgsqlStmt::If {
            cond_sql,
            then_stmts,
            else_stmts,
        } => {
            push_indent(out, depth);
            out.push_str("IF ");
            out.push_str(cond_sql);
            out.push_str(" THEN\n");
            emit_stmts(out, then_stmts, depth + 1);
            if !else_stmts.is_empty() {
                push_indent(out, depth);
                out.push_str("ELSE\n");
                emit_stmts(out, else_stmts, depth + 1);
            }
            push_indent(out, depth);
            out.push_str("END IF;\n");
        }
        PlpgsqlStmt::RaiseException {
            message,
            args_sql,
            errcode,
        } => {
            push_indent(out, depth);
            out.push_str("RAISE EXCEPTION ");
            push_single_quoted(out, message);
            for arg in args_sql {
                out.push_str(", ");
                out.push_str(arg);
            }
            if let Some(code) = errcode {
                out.push_str(" USING ERRCODE = ");
                push_single_quoted(out, code);
            }
            out.push_str(";\n");
        }
        PlpgsqlStmt::Assign { target, expr_sql } => {
            push_indent(out, depth);
            out.push_str(target);
            out.push_str(" := ");
            out.push_str(expr_sql);
            out.push_str(";\n");
        }
        PlpgsqlStmt::Return { expr_sql } => {
            push_indent(out, depth);
            match expr_sql {
                Some(expr) => {
                    out.push_str("RETURN ");
                    out.push_str(expr);
                    out.push_str(";\n");
                }
                None => out.push_str("RETURN NULL;\n"),
            }
        }
    }
}

fn pick_dollar_delim(body: &str) -> String {
    if !body.contains("$$") {
        return "$$".to_owned();
    }
    if !body.contains("$pgdorm$") {
        return "$pgdorm$".to_owned();
    }
    for n in 1u64.. {
        let cand = format!("$pgdorm_{n}$");
        if !body.contains(&cand) {
            return cand;
        }
    }
    unreachable!()
}

pub(crate) fn compile_create_trigger_function(
    schema: &str,
    name: &str,
    stmts: &[PlpgsqlStmt],
    or_replace: bool,
    security_definer: bool,
) -> String {
    let mut body = String::from("BEGIN\n");
    emit_stmts(&mut body, stmts, 1);
    body.push_str("END;");
    let delim = pick_dollar_delim(&body);

    let mut out = String::with_capacity(body.len() + 128);
    out.push_str(if or_replace {
        "CREATE OR REPLACE FUNCTION "
    } else {
        "CREATE FUNCTION "
    });
    out.push_str(&qualify_table(Some(schema), name));
    out.push_str("()\nRETURNS trigger\nLANGUAGE plpgsql");
    if security_definer {
        out.push_str("\nSECURITY DEFINER");
    }
    out.push_str("\nAS ");
    out.push_str(&delim);
    out.push('\n');
    out.push_str(&body);
    out.push('\n');
    out.push_str(&delim);
    out
}

pub(crate) fn compile_drop_trigger_function(
    schema: &str,
    name: &str,
    if_exists: bool,
    cascade: bool,
) -> String {
    let mut out = String::from("DROP FUNCTION ");
    if if_exists {
        out.push_str("IF EXISTS ");
    }
    push_quoted_ident(&mut out, schema);
    out.push('.');
    push_quoted_ident(&mut out, name);
    out.push_str("()");
    if cascade {
        out.push_str(" CASCADE");
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn emits_trigger_function_with_if_and_raise() {
        let stmts = vec![
            PlpgsqlStmt::If {
                cond_sql: "NEW.\"status\" IS DISTINCT FROM OLD.\"status\"".into(),
                then_stmts: vec![PlpgsqlStmt::RaiseException {
                    message: "column 'status' is immutable".into(),
                    args_sql: vec![],
                    errcode: Some("restrict_violation".into()),
                }],
                else_stmts: vec![],
            },
            PlpgsqlStmt::Return {
                expr_sql: Some("NEW".into()),
            },
        ];
        let sql = compile_create_trigger_function("public", "guard_status", &stmts, true, false);
        assert!(sql.starts_with("CREATE OR REPLACE FUNCTION public.guard_status()"));
        assert!(sql.contains("RETURNS trigger\nLANGUAGE plpgsql\nAS $$\nBEGIN\n"));
        assert!(sql.contains(
            "RAISE EXCEPTION 'column ''status'' is immutable' USING ERRCODE = 'restrict_violation';"
        ));
        assert!(sql.contains("  RETURN NEW;\nEND;\n$$"));
    }

    #[test]
    fn switches_dollar_delimiter_when_body_contains_double_dollar() {
        let stmts = vec![PlpgsqlStmt::RaiseException {
            message: "bad $$ value".into(),
            args_sql: vec![],
            errcode: None,
        }];
        let sql = compile_create_trigger_function("public", "f", &stmts, false, true);
        assert!(sql.contains("SECURITY DEFINER\nAS $pgdorm$"));
        assert!(sql.ends_with("$pgdorm$"));
    }

    #[test]
    fn emits_else_assign_args_return_null_and_drop_variants() {
        let stmts = vec![
            PlpgsqlStmt::If {
                cond_sql: "NEW.amount < 0".into(),
                then_stmts: vec![PlpgsqlStmt::RaiseException {
                    message: "negative amount %".into(),
                    args_sql: vec!["NEW.amount".into()],
                    errcode: None,
                }],
                else_stmts: vec![PlpgsqlStmt::Assign {
                    target: "NEW.updated_at".into(),
                    expr_sql: "now()".into(),
                }],
            },
            PlpgsqlStmt::Return { expr_sql: None },
        ];
        let sql = compile_create_trigger_function("billing", "stamp_charge", &stmts, true, false);
        assert!(sql.contains("RAISE EXCEPTION 'negative amount %', NEW.amount;"));
        assert!(sql.contains("  ELSE\n    NEW.updated_at := now();\n  END IF;"));
        assert!(sql.contains("  RETURN NULL;\nEND;"));

        assert_eq!(
            compile_drop_trigger_function("billing", "stamp_charge", true, true),
            "DROP FUNCTION IF EXISTS billing.stamp_charge() CASCADE"
        );
        assert_eq!(
            compile_drop_trigger_function("billing", "stamp_charge", false, false),
            "DROP FUNCTION billing.stamp_charge()"
        );
    }
}
