//! Opt-in server-side PostgreSQL JSON wrapper (`row_to_json` / `json_agg`).

use crate::writer::{compute_shape_hash, CompiledQuery};

fn strip_op_tag<'a>(sql: &'a str, op_tag: Option<&str>) -> (&'a str, Option<String>) {
    if let Some(tag) = op_tag {
        let suffix = format!("\n/* op:{tag} */");
        if let Some(stripped) = sql.strip_suffix(&suffix) {
            return (stripped, Some(suffix));
        }
    }
    (sql, None)
}

fn is_top_level_dml(sql: &str) -> bool {
    let trimmed = sql.trim_start();
    let head = trimmed.split_ascii_whitespace().next().unwrap_or("");
    head.eq_ignore_ascii_case("INSERT")
        || head.eq_ignore_ascii_case("UPDATE")
        || head.eq_ignore_ascii_case("DELETE")
        || head.eq_ignore_ascii_case("MERGE")
}

/// Wrap a compiled `SELECT`, `WITH ... SELECT`, set-op, or `RETURNING`-bearing DML query
/// so PostgreSQL renders the entire JSON array or single JSON object server-side.
pub fn wrap_server_json(
    query: &CompiledQuery,
    single_object: bool,
) -> Result<CompiledQuery, String> {
    let (inner, tag_suffix) = strip_op_tag(&query.sql, query.op_tag.as_deref());
    let proj = if single_object {
        "SELECT row_to_json(_pgdorm_j)"
    } else {
        "SELECT COALESCE(json_agg(row_to_json(_pgdorm_j)), '[]'::json)"
    };
    let indented = crate::layout::indent_continuations(inner, "  ");
    let mut wrapped = if is_top_level_dml(inner) {
        if !inner.contains("\nRETURNING") {
            return Err(
                "json(mode='server') requires a SELECT query or DML statement with .returning(...)"
                    .into(),
            );
        }
        format!("WITH _pgdorm_j AS (\n  {indented}\n)\n{proj}\nFROM _pgdorm_j")
    } else {
        format!("{proj}\nFROM (\n  {indented}\n) AS _pgdorm_j")
    };
    if let Some(suffix) = tag_suffix {
        wrapped.push_str(&suffix);
    }
    let shape_hash = compute_shape_hash(&wrapped, &query.param_types);
    Ok(CompiledQuery {
        sql: wrapped,
        shape_hash,
        param_types: query.param_types.clone(),
        params: query.params.clone(),
        param_slots: query.param_slots.clone(),
        is_safe_to_cache_prepared: query.is_safe_to_cache_prepared,
        requires_pg19: query.requires_pg19,
        temp_init_key: query.temp_init_key.clone(),
        op_tag: query.op_tag.clone(),
        result_formats: vec![1],
        statement_timeout_ms: query.statement_timeout_ms,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::emit::compile_raw;
    use pgdorm_ir::{PgType, Value};

    #[test]
    fn wraps_select_and_preserves_trailing_op_tag() {
        let mut q = compile_raw(
            "SELECT id\nFROM guest\nWHERE id = $1\n/* op:guest.list */".into(),
            vec![Value::Int8(7)],
            vec![PgType::Int8],
            true,
        );
        q.op_tag = Some("guest.list".into());
        let arr = wrap_server_json(&q, false).unwrap();
        assert_eq!(
            arr.sql,
            "SELECT COALESCE(json_agg(row_to_json(_pgdorm_j)), '[]'::json)\nFROM (\n  SELECT id\n  FROM guest\n  WHERE id = $1\n) AS _pgdorm_j\n/* op:guest.list */"
        );
        assert_eq!(arr.params, q.params);
        assert_eq!(arr.param_types, q.param_types);
        assert_eq!(arr.result_formats, vec![1]);

        let one = wrap_server_json(&q, true).unwrap();
        assert_eq!(
            one.sql,
            "SELECT row_to_json(_pgdorm_j)\nFROM (\n  SELECT id\n  FROM guest\n  WHERE id = $1\n) AS _pgdorm_j\n/* op:guest.list */"
        );
    }

    #[test]
    fn wraps_dml_with_returning_and_rejects_dml_without_returning() {
        let dml = compile_raw(
            "INSERT INTO guest (name)\nVALUES ($1)\nRETURNING id".into(),
            vec![Value::Text("Ada".into())],
            vec![PgType::Text],
            true,
        );
        let wrapped = wrap_server_json(&dml, true).unwrap();
        assert_eq!(
            wrapped.sql,
            "WITH _pgdorm_j AS (\n  INSERT INTO guest (name)\n  VALUES ($1)\n  RETURNING id\n)\nSELECT row_to_json(_pgdorm_j)\nFROM _pgdorm_j"
        );

        let no_ret = compile_raw(
            "DELETE FROM guest\nWHERE id = $1".into(),
            vec![Value::Int8(1)],
            vec![PgType::Int8],
            true,
        );
        assert!(wrap_server_json(&no_ret, false).is_err());
    }
}
