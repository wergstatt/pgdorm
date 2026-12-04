use pgdorm_ir::{quote_ident, PgType, Value};

use crate::ddl::qualify_table;
use crate::writer::{CompiledQuery, SqlWriter};

pub fn compile_type_table_seed(
    schema: Option<&str>,
    table: &str,
    pk_column: &str,
    pk_type: &PgType,
    seeds: &[(Value, String)],
) -> CompiledQuery {
    let mut w = SqlWriter::new(None);
    w.mark_uncacheable();
    let q_pk = quote_ident(pk_column);
    w.push_str("INSERT INTO ");
    w.push_str(&qualify_table(schema, table));
    w.push_str(" (");
    w.push_str(&q_pk);
    w.push_str(", \"code\")\nVALUES ");
    w.write_sep(seeds, ", ", |w, (pk_val, code)| {
        w.push_str("(");
        w.push_param(pk_val.clone(), pk_type.clone());
        w.push_str(", ");
        w.push_param(Value::Text(code.clone()), PgType::Text);
        w.push_str(")");
    });
    w.push_str("\nON CONFLICT (");
    w.push_str(&q_pk);
    w.push_str(") DO NOTHING");
    w.finish()
}

pub fn compile_type_table_prune(
    schema: Option<&str>,
    table: &str,
    pk_column: &str,
    pk_type: &PgType,
    keep_pks: &[Value],
) -> CompiledQuery {
    let mut w = SqlWriter::new(None);
    w.mark_uncacheable();
    let q_pk = quote_ident(pk_column);
    w.push_str("DELETE FROM ");
    w.push_str(&qualify_table(schema, table));
    w.push_str("\nWHERE ");
    w.push_str(&q_pk);
    w.push_str(" <> ALL(");
    w.push_param(
        Value::Array(pk_type.clone(), keep_pks.to_vec()),
        PgType::Array(Box::new(pk_type.clone())),
    );
    w.push_str(")");
    w.finish()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn emits_type_table_seed_and_prune() {
        let q = compile_type_table_seed(
            Some("dorm"),
            "room_type",
            "room_type_id",
            &PgType::Int4,
            &[
                (Value::Int4(1), "suite".into()),
                (Value::Int4(2), "loft".into()),
            ],
        );
        assert!(!q.is_safe_to_cache_prepared);
        assert_eq!(
            q.sql,
            "INSERT INTO \"dorm\".\"room_type\" (\"room_type_id\", \"code\")\nVALUES ($1, $2), ($3, $4)\nON CONFLICT (\"room_type_id\") DO NOTHING"
        );
        let p = compile_type_table_prune(
            Some("dorm"),
            "room_type",
            "room_type_id",
            &PgType::Int4,
            &[Value::Int4(1), Value::Int4(2)],
        );
        assert!(!p.is_safe_to_cache_prepared);
        assert_eq!(
            p.sql,
            "DELETE FROM \"dorm\".\"room_type\"\nWHERE \"room_type_id\" <> ALL($1)"
        );
    }
}
