//! RLS rollback, policy drop, and RBAC role/privilege DDL golden and validation tests.

use pgdorm_compiler::{compile_ddl, DdlStmt};

#[test]
fn golden_rollback_security_ddl_ops() {
    assert_ddl_snapshot!(
        "disable_rls_disable",
        compile_ddl(&DdlStmt::DisableRls {
            schema: "dorm".into(),
            table: "booking".into(),
            no_force: false,
        })
    );
    assert_ddl_snapshot!(
        "disable_rls_no_force",
        compile_ddl(&DdlStmt::DisableRls {
            schema: "dorm".into(),
            table: "booking".into(),
            no_force: true,
        })
    );
    assert_ddl_snapshot!(
        "drop_policy_if_exists",
        compile_ddl(&DdlStmt::DropPolicy {
            schema: "dorm".into(),
            table: "booking".into(),
            name: "tenant_iso".into(),
            if_exists: true,
        })
    );
    assert_ddl_snapshot!(
        "drop_policy_strict",
        compile_ddl(&DdlStmt::DropPolicy {
            schema: "dorm".into(),
            table: "booking".into(),
            name: "tenant_iso".into(),
            if_exists: false,
        })
    );
}

#[test]
fn golden_rbac_role_and_privilege_ddl_variants() {
    use pgdorm_compiler::{compile_ddl_checked, compile_rbac_ddl};

    let cases: &[(&str, DdlStmt)] = &[
        (
            "rbac_create_role",
            DdlStmt::CreateRole {
                name: "app_reader".into(),
            },
        ),
        (
            "rbac_create_role_quoted",
            DdlStmt::CreateRole {
                name: "user".into(),
            },
        ),
        (
            "rbac_grant_role",
            DdlStmt::GrantRole {
                role: "app_reader".into(),
                grantee: "app_writer".into(),
            },
        ),
        (
            "rbac_revoke_role",
            DdlStmt::RevokeRole {
                role: "app_reader".into(),
                grantee: "app_writer".into(),
            },
        ),
        (
            "rbac_grant_schema",
            DdlStmt::GrantSchema {
                schema: "core".into(),
                role: "app_reader".into(),
                privileges: vec!["usage".into(), "CREATE".into(), "USAGE".into()],
            },
        ),
        (
            "rbac_revoke_schema_public",
            DdlStmt::RevokeSchema {
                schema: "public".into(),
                role: "PUBLIC".into(),
                privileges: vec!["CREATE".into()],
            },
        ),
        (
            "rbac_grant_table",
            DdlStmt::GrantTable {
                schema: "core".into(),
                table: "room".into(),
                role: "app_writer".into(),
                privileges: vec!["SELECT".into(), "INSERT".into(), "UPDATE".into()],
            },
        ),
        (
            "rbac_revoke_table",
            DdlStmt::RevokeTable {
                schema: "core".into(),
                table: "order".into(),
                role: "PUBLIC".into(),
                privileges: vec!["ALL".into()],
            },
        ),
        (
            "rbac_grant_schema_sequences",
            DdlStmt::GrantSchemaSequences {
                schema: "core".into(),
                role: "app_writer".into(),
                privileges: vec!["USAGE".into(), "SELECT".into()],
            },
        ),
        (
            "rbac_revoke_schema_sequences",
            DdlStmt::RevokeSchemaSequences {
                schema: "core".into(),
                role: "app_reader".into(),
                privileges: vec!["UPDATE".into()],
            },
        ),
        (
            "rbac_alter_default_privs_grant_tables",
            DdlStmt::AlterDefaultPrivileges {
                schema: "core".into(),
                role: "app_reader".into(),
                object_kind: "tables".into(),
                privileges: vec!["SELECT".into()],
                revoke: false,
            },
        ),
        (
            "rbac_alter_default_privs_revoke_sequences",
            DdlStmt::AlterDefaultPrivileges {
                schema: "core".into(),
                role: "app_writer".into(),
                object_kind: "SEQUENCES".into(),
                privileges: vec!["USAGE".into(), "SELECT".into()],
                revoke: true,
            },
        ),
    ];

    for (snap_name, stmt) in cases {
        let checked = match compile_rbac_ddl(stmt) {
            Ok(sql) => sql,
            Err(err) => panic!("unexpected RBAC DDL error for {snap_name}: {err}"),
        };
        assert_eq!(compile_ddl_checked(stmt), Ok(checked.clone()));
        assert_eq!(checked, compile_ddl(stmt));
        assert_ddl_snapshot!(*snap_name, checked);
    }

    assert_eq!(
        compile_ddl_checked(&DdlStmt::DeallocateAll),
        Ok("DEALLOCATE ALL".to_owned())
    );
    assert!(compile_rbac_ddl(&DdlStmt::DeallocateAll).is_err());
}

#[test]
fn rbac_ddl_rejects_invalid_privileges_object_kinds_and_identifiers() {
    use pgdorm_compiler::compile_rbac_ddl;
    use pgdorm_ir::IrError;

    let bad_cases: &[DdlStmt] = &[
        DdlStmt::CreateRole { name: "".into() },
        DdlStmt::CreateRole {
            name: "bad\0role".into(),
        },
        DdlStmt::CreateRole {
            name: "PUBLIC".into(),
        },
        DdlStmt::GrantRole {
            role: "app_reader".into(),
            grantee: "PUBLIC".into(),
        },
        DdlStmt::RevokeRole {
            role: "  ".into(),
            grantee: "app_writer".into(),
        },
        DdlStmt::GrantSchema {
            schema: "core".into(),
            role: "app_reader".into(),
            privileges: vec![],
        },
        DdlStmt::GrantSchema {
            schema: "core".into(),
            role: "app_reader".into(),
            privileges: vec!["SELECT".into()],
        },
        DdlStmt::RevokeSchema {
            schema: "core".into(),
            role: "app_reader".into(),
            privileges: vec!["ALL".into()],
        },
        DdlStmt::GrantTable {
            schema: "core".into(),
            table: "room".into(),
            role: "app_reader".into(),
            privileges: vec![],
        },
        DdlStmt::GrantTable {
            schema: "core".into(),
            table: "room".into(),
            role: "app_reader".into(),
            privileges: vec!["CREATE".into()],
        },
        DdlStmt::RevokeTable {
            schema: "".into(),
            table: "room".into(),
            role: "app_reader".into(),
            privileges: vec!["SELECT".into()],
        },
        DdlStmt::GrantSchemaSequences {
            schema: "core".into(),
            role: "app_reader".into(),
            privileges: vec!["DELETE".into()],
        },
        DdlStmt::RevokeSchemaSequences {
            schema: "core".into(),
            role: "app_reader".into(),
            privileges: vec![],
        },
        DdlStmt::AlterDefaultPrivileges {
            schema: "core".into(),
            role: "app_reader".into(),
            object_kind: "FUNCTIONS".into(),
            privileges: vec!["EXECUTE".into()],
            revoke: false,
        },
        DdlStmt::AlterDefaultPrivileges {
            schema: "core".into(),
            role: "app_reader".into(),
            object_kind: "TABLES".into(),
            privileges: vec!["USAGE".into()],
            revoke: false,
        },
        DdlStmt::AlterDefaultPrivileges {
            schema: "core".into(),
            role: "app_reader".into(),
            object_kind: "SEQUENCES".into(),
            privileges: vec!["DELETE".into()],
            revoke: true,
        },
    ];

    for stmt in bad_cases {
        assert!(
            matches!(
                compile_rbac_ddl(stmt),
                Err(IrError::InvalidDdlExpression { .. })
            ),
            "expected IrError::InvalidDdlExpression for {stmt:?}"
        );
    }
}

#[test]
fn append_only_trigger_and_function_ddl_escaping_and_validation() {
    use pgdorm_compiler::compile_ddl_checked;
    use pgdorm_ir::IrError;

    assert_eq!(
        compile_ddl_checked(&DdlStmt::CreateAppendOnlyTriggerFn {
            schema: "audit".into(),
            function_name: "prevent_audit_mutation".into(),
            message: "audit_log is append-only; rows can't be modified".into(),
        }),
        Ok(concat!(
            "CREATE OR REPLACE FUNCTION audit.prevent_audit_mutation()\n",
            "RETURNS trigger\n",
            "LANGUAGE plpgsql\n",
            "SET search_path = ''\n",
            "AS $pgdorm$\n",
            "BEGIN\n",
            "  RAISE EXCEPTION '%', 'audit_log is append-only; rows can''t be modified';\n",
            "END;\n",
            "$pgdorm$",
        )
        .to_owned())
    );

    // Message containing $pgdorm$ and $pgdorm_1$ automatically picks $pgdorm_2$.
    let Ok(collided_fn_sql) = compile_ddl_checked(&DdlStmt::CreateAppendOnlyTriggerFn {
        schema: "audit".into(),
        function_name: "prevent_audit_mutation".into(),
        message: "do not break $pgdorm$ or $pgdorm_1$ delimiter".into(),
    }) else {
        panic!("expected Ok SQL for dollar-tag collision case");
    };
    assert!(collided_fn_sql.contains("AS $pgdorm_2$\n"));
    assert!(collided_fn_sql.ends_with("\n$pgdorm_2$"));

    assert_eq!(
        compile_ddl_checked(&DdlStmt::CreateAppendOnlyTrigger {
            schema: "audit".into(),
            table: "redispatch_audit_log".into(),
            name: "trg_append_only_audit".into(),
            function_name: "prevent_audit_mutation".into(),
        }),
        Ok(concat!(
            "CREATE OR REPLACE TRIGGER trg_append_only_audit\n",
            "  BEFORE UPDATE OR DELETE ON audit.redispatch_audit_log\n",
            "  FOR EACH ROW EXECUTE FUNCTION audit.prevent_audit_mutation()",
        )
        .to_owned())
    );

    assert_eq!(
        compile_ddl_checked(&DdlStmt::DropTrigger {
            schema: "audit".into(),
            table: "redispatch_audit_log".into(),
            name: "trg_append_only_audit".into(),
            if_exists: true,
        }),
        Ok("DROP TRIGGER IF EXISTS trg_append_only_audit ON audit.redispatch_audit_log".to_owned())
    );
    assert_eq!(
        compile_ddl_checked(&DdlStmt::DropTrigger {
            schema: "audit".into(),
            table: "redispatch_audit_log".into(),
            name: "order".into(),
            if_exists: false,
        }),
        Ok("DROP TRIGGER \"order\" ON audit.redispatch_audit_log".to_owned())
    );
    assert_eq!(
        compile_ddl_checked(&DdlStmt::DropFunction {
            schema: "audit".into(),
            function_name: "prevent_audit_mutation".into(),
            if_exists: true,
        }),
        Ok("DROP FUNCTION IF EXISTS audit.prevent_audit_mutation()".to_owned())
    );
    assert_eq!(
        compile_ddl_checked(&DdlStmt::DropFunction {
            schema: "audit".into(),
            function_name: "prevent_audit_mutation".into(),
            if_exists: false,
        }),
        Ok("DROP FUNCTION audit.prevent_audit_mutation()".to_owned())
    );

    for bad in [
        DdlStmt::CreateAppendOnlyTriggerFn {
            schema: " ".into(),
            function_name: "fn_ok".into(),
            message: "ok".into(),
        },
        DdlStmt::CreateAppendOnlyTriggerFn {
            schema: "audit".into(),
            function_name: "fn\0bad".into(),
            message: "ok".into(),
        },
        DdlStmt::CreateAppendOnlyTriggerFn {
            schema: "audit".into(),
            function_name: "fn_ok".into(),
            message: "nul\0msg".into(),
        },
        DdlStmt::CreateAppendOnlyTrigger {
            schema: "audit".into(),
            table: "".into(),
            name: "trg".into(),
            function_name: "fn_ok".into(),
        },
        DdlStmt::DropTrigger {
            schema: "audit".into(),
            table: "t".into(),
            name: " ".into(),
            if_exists: true,
        },
        DdlStmt::DropFunction {
            schema: "audit".into(),
            function_name: "".into(),
            if_exists: true,
        },
    ] {
        assert!(
            matches!(
                compile_ddl_checked(&bad),
                Err(IrError::InvalidDdlExpression { .. })
            ),
            "expected error for {bad:?}"
        );
    }
}
