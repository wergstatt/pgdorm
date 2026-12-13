//! Top-level `sqlparser::ast::Statement` classification and keyword-head fallback.

use sqlparser::ast::{CopySource, CopyTarget, DiscardObject, ObjectType, Reset, Set, Statement};

use crate::wire_sql::dml::{lower_delete, lower_insert, lower_merge, lower_update};
use crate::wire_sql::query::lower_query;
use crate::wire_sql::types::{object_name_single, pg_ident};
use crate::wire_sql::{finalize_lowered_query, LowerCtx, TxControlKind, UtilityKind, WireStmtKind};
use pgdorm_compiler::coverage::ProbeSkipReason;

/// Classify a parsed `sqlparser::ast::Statement` into a `WireStmtKind`.
pub(crate) fn classify_statement(
    stmt: &Statement,
    raw_sql: &str,
    op_tag: Option<&str>,
    client_param_oids: &[u32],
) -> WireStmtKind {
    match stmt {
        Statement::Query(q) => lower_and_wrap(op_tag, client_param_oids, false, |ctx| {
            lower_query(q, true, ctx)
        }),
        Statement::Copy {
            source: CopySource::Query(q),
            to: true,
            target: CopyTarget::Stdout,
            ..
        } => lower_and_wrap(op_tag, client_param_oids, true, |ctx| {
            lower_query(q, true, ctx)
        }),
        Statement::Copy { to, target, .. } => WireStmtKind::CopyPassthrough {
            is_from_stdin: !*to && matches!(target, CopyTarget::Stdin),
        },
        Statement::Insert(ins) => lower_and_wrap(op_tag, client_param_oids, false, |ctx| {
            lower_insert(ins, true, ctx)
        }),
        Statement::Update(upd) => lower_and_wrap(op_tag, client_param_oids, false, |ctx| {
            lower_update(upd, true, ctx)
        }),
        Statement::Delete(del) => lower_and_wrap(op_tag, client_param_oids, false, |ctx| {
            lower_delete(del, true, ctx)
        }),
        Statement::Merge(m) => lower_and_wrap(op_tag, client_param_oids, false, |ctx| {
            lower_merge(m, true, ctx)
        }),
        Statement::StartTransaction { .. } => WireStmtKind::TxControl(TxControlKind::Begin),
        Statement::Commit { .. } => WireStmtKind::TxControl(TxControlKind::Commit),
        Statement::Rollback { savepoint, .. } => WireStmtKind::TxControl(if savepoint.is_some() {
            TxControlKind::RollbackToSavepoint
        } else {
            TxControlKind::Rollback
        }),
        Statement::Savepoint { .. } => WireStmtKind::TxControl(TxControlKind::Savepoint),
        Statement::ReleaseSavepoint { .. } => {
            WireStmtKind::TxControl(TxControlKind::ReleaseSavepoint)
        }
        other => classify_ddl_or_utility(other, raw_sql),
    }
}

fn lower_and_wrap(
    op_tag: Option<&str>,
    client_param_oids: &[u32],
    is_copy_out: bool,
    lower_fn: impl FnOnce(
        &mut LowerCtx<'_>,
    ) -> Result<pgdorm_compiler::compose::QueryAst, ProbeSkipReason>,
) -> WireStmtKind {
    let mut ctx = LowerCtx::new(client_param_oids);
    match lower_fn(&mut ctx) {
        Ok(ast) => {
            let lowered = finalize_lowered_query(ast, op_tag, ctx.limit_slot, ctx.offset_slot);
            if is_copy_out {
                WireStmtKind::CopyOutQuery(Box::new(lowered))
            } else {
                WireStmtKind::Query(Box::new(lowered))
            }
        }
        Err(reason) => WireStmtKind::Skipped { reason },
    }
}

fn classify_ddl_or_utility(stmt: &Statement, raw_sql: &str) -> WireStmtKind {
    if let Some(ddl) = classify_ddl(stmt, raw_sql) {
        return ddl;
    }
    match stmt {
        Statement::Set(set) => WireStmtKind::Utility {
            kind: UtilityKind::Set,
            affects_search_path: set_affects_search_path(set),
        },
        Statement::Reset(rs) => WireStmtKind::Utility {
            kind: UtilityKind::Reset,
            affects_search_path: reset_affects_search_path(&rs.reset),
        },
        Statement::Discard { object_type } => match object_type {
            DiscardObject::ALL => WireStmtKind::Utility {
                kind: UtilityKind::DiscardAll,
                affects_search_path: true,
            },
            _ => WireStmtKind::Utility {
                kind: UtilityKind::DiscardOther,
                affects_search_path: false,
            },
        },
        Statement::Deallocate { name, .. } => {
            let kind = if name.quote_style.is_none() && name.value.eq_ignore_ascii_case("all") {
                UtilityKind::DeallocateAll
            } else {
                UtilityKind::DeallocateNamed(pg_ident(name))
            };
            WireStmtKind::Utility {
                kind,
                affects_search_path: false,
            }
        }
        Statement::ShowVariable { .. }
        | Statement::ShowTables { .. }
        | Statement::ShowViews { .. }
        | Statement::ShowColumns { .. }
        | Statement::ShowSchemas { .. }
        | Statement::ShowDatabases { .. }
        | Statement::ShowFunctions { .. }
        | Statement::ShowCollation { .. } => utility(UtilityKind::Show),
        Statement::Lock(_) | Statement::LockTables { .. } => utility(UtilityKind::LockTable),
        Statement::Analyze(_) => utility(UtilityKind::Analyze),
        Statement::Vacuum(_) => utility(UtilityKind::Vacuum),
        Statement::Explain { .. } | Statement::ExplainTable { .. } => utility(UtilityKind::Explain),
        Statement::Prepare { .. } => utility(UtilityKind::Prepare),
        Statement::Execute { .. } => utility(UtilityKind::Execute),
        Statement::Call(_) => utility(UtilityKind::Call),
        Statement::LISTEN { .. } | Statement::UNLISTEN { .. } | Statement::NOTIFY { .. } => {
            utility(UtilityKind::ListenNotify)
        }
        _ => utility(UtilityKind::Other),
    }
}

fn utility(kind: UtilityKind) -> WireStmtKind {
    WireStmtKind::Utility {
        kind,
        affects_search_path: false,
    }
}

fn classify_ddl(stmt: &Statement, raw_sql: &str) -> Option<WireStmtKind> {
    let (verb, non_transactional) = match stmt {
        Statement::CreateIndex(ci) => ("CREATE", ci.concurrently),
        Statement::CreateDatabase { .. } => ("CREATE", true),
        Statement::CreateTable(_)
        | Statement::CreateView(_)
        | Statement::CreateSchema { .. }
        | Statement::CreateFunction(_)
        | Statement::CreateProcedure { .. }
        | Statement::CreateType { .. }
        | Statement::CreateTrigger(_)
        | Statement::CreateExtension(_)
        | Statement::CreateRole(_)
        | Statement::CreatePolicy(_)
        | Statement::CreateRule(_)
        | Statement::CreateCollation(_)
        | Statement::CreateDomain(_)
        | Statement::CreateSequence { .. }
        | Statement::CreateForeignTable(_) => ("CREATE", false),
        Statement::AlterTable(_)
        | Statement::AlterSchema(_)
        | Statement::AlterIndex { .. }
        | Statement::AlterView(_)
        | Statement::AlterFunction(_)
        | Statement::AlterType(_)
        | Statement::AlterRole { .. }
        | Statement::AlterPolicy(_)
        | Statement::AlterTrigger(_)
        | Statement::AlterCollation(_)
        | Statement::AlterDefaultPrivileges(_) => ("ALTER", false),
        Statement::Drop { object_type, .. } => {
            let non_tx = matches!(object_type, ObjectType::Database)
                || has_word_ci(raw_sql, "concurrently")
                || has_word_ci(raw_sql, "tablespace");
            ("DROP", non_tx)
        }
        Statement::DropFunction(_)
        | Statement::DropDomain(_)
        | Statement::DropProcedure { .. }
        | Statement::DropPolicy(_)
        | Statement::DropRule(_)
        | Statement::DropTrigger(_)
        | Statement::DropExtension(_) => ("DROP", false),
        Statement::Truncate(_) => ("TRUNCATE", false),
        Statement::Grant(_) | Statement::GrantRole(_) => ("GRANT", false),
        Statement::Revoke(_) | Statement::RevokeRole(_) => ("REVOKE", false),
        Statement::Comment { .. } => ("COMMENT", false),
        Statement::RefreshMaterializedView(rmv) => ("REFRESH", rmv.concurrently),
        _ => return None,
    };
    Some(WireStmtKind::Ddl {
        verb,
        non_transactional,
    })
}

fn set_affects_search_path(set: &Set) -> bool {
    match set {
        Set::SingleAssignment { variable, .. } => {
            object_name_single(variable).is_ok_and(|v| v.eq_ignore_ascii_case("search_path"))
        }
        Set::ParenthesizedAssignments { variables, .. } => variables.iter().any(|v| {
            object_name_single(v).is_ok_and(|name| name.eq_ignore_ascii_case("search_path"))
        }),
        Set::MultipleAssignments { assignments } => assignments.iter().any(|a| {
            object_name_single(&a.name).is_ok_and(|name| name.eq_ignore_ascii_case("search_path"))
        }),
        _ => false,
    }
}

fn reset_affects_search_path(reset: &Reset) -> bool {
    match reset {
        Reset::ALL => true,
        Reset::ConfigurationParameter(obj) => {
            object_name_single(obj).is_ok_and(|v| v.eq_ignore_ascii_case("search_path"))
        }
        Reset::SessionAuthorization => false,
    }
}

const FALLBACK_DDL_VERBS: &[(&str, &str)] = &[
    ("alter", "ALTER"),
    ("truncate", "TRUNCATE"),
    ("grant", "GRANT"),
    ("revoke", "REVOKE"),
    ("comment", "COMMENT"),
];

const FALLBACK_TX_SIMPLE: &[(&str, TxControlKind)] = &[
    ("begin", TxControlKind::Begin),
    ("start", TxControlKind::Begin),
    ("commit", TxControlKind::Commit),
    ("end", TxControlKind::Commit),
    ("savepoint", TxControlKind::Savepoint),
    ("release", TxControlKind::ReleaseSavepoint),
];

/// Fallback classification when `sqlparser` fails to parse a statement.
///
/// Recognizes non-query PG 18/19 DDL, transaction control, `COPY ... FROM`, and utility
/// statements by their leading keywords so they never inflate `ParseError` skips.
pub(crate) fn classify_parse_fallback(raw_sql: &str, parse_err: String) -> WireStmtKind {
    let words = leading_words(raw_sql, 4);
    let w0 = words.first().map(String::as_str).unwrap_or("");
    let w1 = words.get(1).map(String::as_str).unwrap_or("");
    let w2 = words.get(2).map(String::as_str).unwrap_or("");
    if let Some((_, kind)) = FALLBACK_TX_SIMPLE.iter().find(|(k, _)| *k == w0) {
        return WireStmtKind::TxControl(*kind);
    }
    if let Some((_, verb)) = FALLBACK_DDL_VERBS.iter().find(|(k, _)| *k == w0) {
        return WireStmtKind::Ddl {
            verb,
            non_transactional: false,
        };
    }
    match w0 {
        "rollback" | "abort" => WireStmtKind::TxControl(
            if w1 == "to" || (matches!(w1, "transaction" | "work") && w2 == "to") {
                TxControlKind::RollbackToSavepoint
            } else {
                TxControlKind::Rollback
            },
        ),
        "create" | "drop" | "reindex" => WireStmtKind::Ddl {
            verb: if w0 == "create" {
                "CREATE"
            } else if w0 == "drop" {
                "DROP"
            } else {
                "REINDEX"
            },
            non_transactional: matches!(w1, "database" | "tablespace")
                || has_word_ci(raw_sql, "concurrently"),
        },
        "copy" if !raw_sql_starts_copy_query(raw_sql) => WireStmtKind::CopyPassthrough {
            is_from_stdin: has_word_ci(raw_sql, "from") && has_word_ci(raw_sql, "stdin"),
        },
        _ => classify_utility_fallback(w0, w1, w2).unwrap_or(WireStmtKind::Skipped {
            reason: ProbeSkipReason::ParseError(parse_err),
        }),
    }
}

fn classify_utility_fallback(w0: &str, w1: &str, w2: &str) -> Option<WireStmtKind> {
    const SIMPLE_UTILS: &[(&str, UtilityKind)] = &[
        ("show", UtilityKind::Show),
        ("lock", UtilityKind::LockTable),
        ("analyze", UtilityKind::Analyze),
        ("analyse", UtilityKind::Analyze),
        ("vacuum", UtilityKind::Vacuum),
        ("explain", UtilityKind::Explain),
        ("prepare", UtilityKind::Prepare),
        ("execute", UtilityKind::Execute),
        ("call", UtilityKind::Call),
        ("do", UtilityKind::DoBlock),
        ("listen", UtilityKind::ListenNotify),
        ("notify", UtilityKind::ListenNotify),
        ("unlisten", UtilityKind::ListenNotify),
        ("cluster", UtilityKind::Other),
    ];
    if let Some((_, kind)) = SIMPLE_UTILS.iter().find(|(k, _)| *k == w0) {
        return Some(utility(kind.clone()));
    }
    Some(match w0 {
        "set" => {
            let var = if matches!(w1, "local" | "session") {
                w2
            } else {
                w1
            };
            WireStmtKind::Utility {
                kind: UtilityKind::Set,
                affects_search_path: var == "search_path",
            }
        }
        "reset" => WireStmtKind::Utility {
            kind: UtilityKind::Reset,
            affects_search_path: matches!(w1, "all" | "search_path"),
        },
        "discard" => WireStmtKind::Utility {
            kind: if w1 == "all" {
                UtilityKind::DiscardAll
            } else {
                UtilityKind::DiscardOther
            },
            affects_search_path: w1 == "all",
        },
        "deallocate" => {
            let target = if w1 == "prepare" { w2 } else { w1 };
            utility(if target == "all" {
                UtilityKind::DeallocateAll
            } else {
                UtilityKind::DeallocateNamed(target.to_owned())
            })
        }
        _ => return None,
    })
}

fn skip_leading_ws_and_comments(bytes: &[u8], mut i: usize) -> usize {
    while i < bytes.len() {
        if bytes[i].is_ascii_whitespace() {
            i += 1;
        } else if bytes[i] == b'-' && bytes.get(i + 1) == Some(&b'-') {
            i += 2;
            while i < bytes.len() && bytes[i] != b'\n' {
                i += 1;
            }
        } else if bytes[i] == b'/' && bytes.get(i + 1) == Some(&b'*') {
            i += 2;
            let mut depth = 1usize;
            while i < bytes.len() && depth > 0 {
                if bytes[i] == b'/' && bytes.get(i + 1) == Some(&b'*') {
                    depth += 1;
                    i += 2;
                } else if bytes[i] == b'*' && bytes.get(i + 1) == Some(&b'/') {
                    depth -= 1;
                    i += 2;
                } else {
                    i += 1;
                }
            }
        } else {
            break;
        }
    }
    i
}

fn leading_words(raw_sql: &str, max_words: usize) -> Vec<String> {
    let bytes = raw_sql.as_bytes();
    let mut i = 0usize;
    let mut out = Vec::with_capacity(max_words);
    while out.len() < max_words {
        i = skip_leading_ws_and_comments(bytes, i);
        if i >= bytes.len() {
            break;
        }
        if bytes[i].is_ascii_alphabetic() || bytes[i] == b'_' {
            let start = i;
            i += 1;
            while i < bytes.len() && (bytes[i].is_ascii_alphanumeric() || bytes[i] == b'_') {
                i += 1;
            }
            out.push(raw_sql[start..i].to_ascii_lowercase());
        } else {
            break;
        }
    }
    out
}

fn raw_sql_starts_copy_query(raw_sql: &str) -> bool {
    let bytes = raw_sql.as_bytes();
    let mut i = skip_leading_ws_and_comments(bytes, 0);
    if raw_sql[i..].len() < 4 {
        return false;
    }
    while i < bytes.len() && (bytes[i].is_ascii_alphanumeric() || bytes[i] == b'_') {
        i += 1;
    }
    i = skip_leading_ws_and_comments(bytes, i);
    bytes.get(i) == Some(&b'(')
}

fn has_word_ci(raw_sql: &str, needle: &str) -> bool {
    raw_sql
        .split(|c: char| !(c.is_ascii_alphanumeric() || c == '_'))
        .any(|w| w.eq_ignore_ascii_case(needle))
}
