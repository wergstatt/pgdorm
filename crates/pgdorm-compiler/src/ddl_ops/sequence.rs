//! Sequence DDL emission (`CREATE SEQUENCE`, `ALTER SEQUENCE ... OWNED BY`).

use crate::ddl::{qualify_table, quote_ident};
use crate::ddl_ops::{format_pg_type_sql, DdlStmt};

pub(super) fn compile_sequence_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::CreateSequence {
            schema,
            name,
            data_type,
            if_not_exists,
        } => {
            let ine = if *if_not_exists { "IF NOT EXISTS " } else { "" };
            let target = qualify_table(Some(schema), name);
            let ty = format_pg_type_sql(data_type);
            format!("CREATE SEQUENCE {ine}{target} AS {ty}")
        }
        DdlStmt::AlterSequenceOwnedBy {
            schema,
            name,
            table_schema,
            table,
            column,
        } => {
            let seq = qualify_table(Some(schema), name);
            let tbl = qualify_table(Some(table_schema), table);
            let col = quote_ident(column);
            format!("ALTER SEQUENCE {seq} OWNED BY {tbl}.{col}")
        }
        _ => unreachable!("non-sequence DDL routed to compile_sequence_ddl"),
    }
}

#[cfg(test)]
mod tests {
    use super::compile_sequence_ddl;
    use crate::ddl_ops::DdlStmt;

    #[test]
    fn emits_create_and_alter_owned_by_sequence_ddl() {
        let create = compile_sequence_ddl(&DdlStmt::CreateSequence {
            schema: "public".into(),
            name: "item_item_id_seq".into(),
            data_type: "bigint".into(),
            if_not_exists: true,
        });
        assert_eq!(
            create,
            r#"CREATE SEQUENCE IF NOT EXISTS "public"."item_item_id_seq" AS BIGINT"#
        );

        let create_strict = compile_sequence_ddl(&DdlStmt::CreateSequence {
            schema: "s".into(),
            name: "seq".into(),
            data_type: "smallint".into(),
            if_not_exists: false,
        });
        assert_eq!(create_strict, r#"CREATE SEQUENCE "s"."seq" AS SMALLINT"#);

        let owned = compile_sequence_ddl(&DdlStmt::AlterSequenceOwnedBy {
            schema: "public".into(),
            name: "item_item_id_seq".into(),
            table_schema: "public".into(),
            table: "item".into(),
            column: "item_id".into(),
        });
        assert_eq!(
            owned,
            r#"ALTER SEQUENCE "public"."item_item_id_seq" OWNED BY "public"."item"."item_id""#
        );
    }
}
