from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm import typing as pgt
from pgdorm.model import PolicySubqueryCheck, ResolvedPolicy, validate_schema_set
from tests.test_support.dorm import (
    CardPayment,
    DoorEvent,
    DoorEventDefault,
    SecurityDeskLog,
    SpeciesType,
    StageGuestFeed,
)
from tests.test_support.model_fixtures import (
    BadAbstractPolicyBase,
    InheritedPolicyChild,
    InheritedPolicyOptOut,
)
from tests.test_support.rbac_fixtures import (
    APP_ROLE,
    APP_ROLE_GRANTS,
    AUDITOR_ROLE,
    AUDITOR_ROLE_GRANTS,
    CURRENT_TENANT,
    AnalyticsMetric,
    AppendOnlyAuditEntry,
    Document,
    DocumentCompositeUniqueAccess,
    DocumentExprIndexOnly,
    DocumentJoinedSubqueryOptOut,
    DocumentNestedSubqueryOptOut,
    DocumentSeqScanOptOut,
    DocumentTemporalAccess,
    DocumentUncorrelatedSubquery,
    DocumentUndeclaredRole,
    DocumentUnforced,
    DocumentUnindexedSubquery,
    ItemBase,
    ItemKindType,
    Member,
    MembershipWindow,
    Workspace,
    WorkspaceInherited,
    WorkspaceInheritedUnforced,
    WorkspaceOptOut,
    WorkspaceUnforced,
)


def _any(val: object) -> Any:
    return val


def test_rbac_enums_and_facade_identity() -> None:
    assert pgd.enums.PolicyCmd is pgdm.enums.PolicyCmd
    assert not hasattr(pgdm, "PolicyCmd")
    assert pgd.enums.PolicyCmd is pgt.PolicyCmd
    assert pgd.enums.Privilege is pgt.Privilege
    assert pgd.enums.DefaultPrivilegeObject is pgt.DefaultPrivilegeObject
    assert [m.value for m in pgd.enums.PolicyCmd] == ["ALL", "SELECT", "INSERT", "UPDATE", "DELETE"]
    assert [m.value for m in pgd.enums.DefaultPrivilegeObject] == ["TABLES", "SEQUENCES"]
    assert pgd.enums.Privilege.SELECT.value == "SELECT"
    assert pgd.enums.Privilege.ALL.value == "ALL"


def test_role_and_grant_ergonomics_and_validation() -> None:
    s_err = pgd.errors.SchemaLintError
    g_schema = pgd.Grant.schema("workspace")
    assert g_schema.kind == "schema"
    assert g_schema.schema_name == "workspace"
    assert g_schema.table_name is None
    assert g_schema.privileges == (pgd.enums.Privilege.USAGE,)
    assert g_schema.include_sequences is True

    g_schema_custom = pgd.Grant.schema(
        "workspace",
        privileges=(
            pgd.enums.Privilege.USAGE,
            pgd.enums.Privilege.CREATE,
            pgd.enums.Privilege.USAGE,
        ),
        include_sequences=False,
    )
    assert g_schema_custom.privileges == (pgd.enums.Privilege.USAGE, pgd.enums.Privilege.CREATE)
    assert g_schema_custom.include_sequences is False

    g_table = pgd.Grant.table(Workspace)
    assert g_table.kind == "table"
    assert g_table.schema_name == "workspace"
    assert g_table.table_name == "workspace"
    assert g_table.privileges == (
        pgd.enums.Privilege.SELECT,
        pgd.enums.Privilege.INSERT,
        pgd.enums.Privilege.UPDATE,
        pgd.enums.Privilege.DELETE,
    )

    g_type_table = pgd.Grant.table(SpeciesType, privileges=(pgd.enums.Privilege.SELECT,))
    assert g_type_table.table_name == "species_type"

    g_sti = pgd.Grant.table(
        CardPayment, privileges=(pgd.enums.Privilege.SELECT, pgd.enums.Privilege.UPDATE)
    )
    assert g_sti.table_name == "payment"

    g_tables = pgd.Grant.tables("workspace")
    assert g_tables.kind == "tables"
    assert g_tables.include_schema is True
    assert g_tables.include_sequences is True
    assert g_tables.default_privileges is True

    g_seqs = pgd.Grant.sequences("workspace")
    assert g_seqs.kind == "sequences"
    assert g_seqs.privileges == (pgd.enums.Privilege.USAGE, pgd.enums.Privilege.SELECT)

    base_role = pgd.Role("app_reader")
    assert base_role.name == "app_reader"
    assert base_role.required_settings == ()
    assert repr(base_role) == "Role('app_reader')"
    assert not hasattr(base_role, "grant")
    assert not hasattr(base_role, "require_settings")
    strict_role = pgd.Role("app_reader", required_settings=(CURRENT_TENANT,))
    assert strict_role.required_settings == (CURRENT_TENANT,)
    assert "required_settings=" in repr(strict_role)
    assert hash(strict_role) == hash(pgd.Role("app_reader", required_settings=(CURRENT_TENANT,)))
    assert strict_role != base_role

    # Role name & grant validation errors
    g_u, g_s, g_d = (
        pgd.enums.Privilege.USAGE,
        pgd.enums.Privilege.SELECT,
        pgd.enums.Privilege.DELETE,
    )
    for exc, match, fn in (
        (TypeError, "Role name must be a str", lambda: pgd.Role(_any(42))),
        (s_err, None, lambda: pgd.Role("public")),
        (s_err, None, lambda: pgd.Role("PUBLIC")),
        (s_err, None, lambda: pgd.Role("pg_read_all_data")),
        (s_err, None, lambda: pgd.Role("_pgdm")),
        (s_err, None, lambda: pgd.Role("_pgdm_admin")),
        (s_err, "PostgreSQL keyword", lambda: pgd.Role("select")),
        (s_err, "lowercase snake_case", lambda: pgd.Role("AppUser")),
        (
            TypeError,
            "Mapping\\[Role, Sequence\\[Grant\\]\\]",
            lambda: pgd.Registry(Workspace, roles=_any((base_role,))),
        ),
        (
            TypeError,
            r"pg\.Grant instances",
            lambda: pgd.Registry(Workspace, roles=_any({base_role: ("bad",)})),
        ),
        (
            TypeError,
            r"sequence of pg\.Grant",
            lambda: pgd.Registry(Workspace, roles=_any({base_role: g_schema})),
        ),
        (
            s_err,
            "Unsupported Grant kind",
            lambda: pgd.Grant(kind=_any("x"), schema_name="workspace", privileges=(g_u,)),
        ),
        (
            s_err,
            "non-empty table_name",
            lambda: pgd.Grant(kind="table", schema_name="workspace", privileges=(g_s,)),
        ),
        (
            s_err,
            "cannot specify `table_name=`",
            lambda: pgd.Grant(
                kind="schema", schema_name="workspace", table_name="w", privileges=(g_u,)
            ),
        ),
        (TypeError, "Grant schema must be a str", lambda: pgd.Grant.schema(_any(123))),
        (s_err, "'_pgdm' is reserved", lambda: pgd.Grant.schema("_pgdm")),
        (s_err, "'pg_' prefix", lambda: pgd.Grant.schema("pg_catalog")),
        (TypeError, "not str", lambda: pgd.Grant.schema("workspace", privileges=_any("USAGE"))),
        (
            TypeError,
            "Privilege enum member",
            lambda: pgd.Grant.schema("workspace", privileges=_any(("USAGE",))),
        ),
        (s_err, "Invalid table privilege", lambda: pgd.Grant.table(Workspace, privileges=(g_u,))),
        (
            s_err,
            "Invalid schema privilege",
            lambda: pgd.Grant.schema("workspace", privileges=(g_d,)),
        ),
        (
            s_err,
            "Invalid sequences privilege",
            lambda: pgd.Grant.sequences("workspace", privileges=(g_d,)),
        ),
        (
            s_err,
            "requires at least one Privilege",
            lambda: pgd.Grant.tables("workspace", privileges=()),
        ),
        (s_err, r"concrete pg\.Table or pg\.TypeTable", lambda: pgd.Grant.table(_any("workspace"))),
        (s_err, r"concrete pg\.Table or pg\.TypeTable", lambda: pgd.Grant.table(_any(int))),
        (s_err, r"concrete pg\.Table or pg\.TypeTable", lambda: pgd.Grant.table(_any(pgd.Table))),
        (
            s_err,
            r"concrete pg\.Table or pg\.TypeTable",
            lambda: pgd.Grant.table(_any(pgd.TypeTable)),
        ),
        (s_err, "abstract table", lambda: pgd.Grant.table(SecurityDeskLog)),
        (s_err, "temporary table", lambda: pgd.Grant.table(StageGuestFeed)),
        (s_err, "read_only=True", lambda: pgd.Grant.table(DoorEventDefault)),
    ):
        with pytest.raises(exc, match=match):
            fn()


def test_policy_compilation_rls_defaults_and_negative_rules() -> None:
    # Auto-enabled & forced RLS via pg.Policy, explicit rls=True, force_rls=False, and inheritance
    assert Document.__pg_rls_enabled__ is True
    assert Document.__pg_rls_forced__ is True
    assert len(Document.__pg_resolved_policies__) == 4
    select_pol = Document.__pg_resolved_policies__[0]
    assert isinstance(select_pol, ResolvedPolicy)
    assert select_pol.name == "workspace_select"
    assert select_pol.cmd is pgd.enums.PolicyCmd.SELECT
    assert select_pol.permissive is True
    assert select_pol.roles == ("app_user", "PUBLIC")
    assert select_pol.using_sql is not None
    assert "EXISTS" in select_pol.using_sql
    assert select_pol.with_check_sql is None
    assert len(select_pol.subquery_checks) == 1
    assert isinstance(select_pol.subquery_checks[0], PolicySubqueryCheck)
    assert select_pol.subquery_checks[0].table == "member"
    assert select_pol.subquery_checks[0].is_correlated is True

    insert_pol = Document.__pg_resolved_policies__[1]
    assert insert_pol.cmd is pgd.enums.PolicyCmd.INSERT
    assert insert_pol.using_sql is None
    assert insert_pol.with_check_sql is not None
    assert "current_setting('app.tenant_id', TRUE)" in insert_pol.with_check_sql

    upd_pol = Document.__pg_resolved_policies__[2]
    assert upd_pol.permissive is False
    assert upd_pol.using_sql == "is_public"
    assert upd_pol.with_check_sql == "is_public"

    del_pol = Document.__pg_resolved_policies__[3]
    assert del_pol.roles == ()

    assert DocumentUnforced.__pg_rls_enabled__ is True
    assert DocumentUnforced.__pg_rls_forced__ is False
    assert Workspace.__pg_rls_enabled__ is True
    assert Workspace.__pg_rls_forced__ is True
    assert len(Workspace.__pg_resolved_policies__) == 1
    assert WorkspaceUnforced.__pg_rls_enabled__ is True
    assert WorkspaceUnforced.__pg_rls_forced__ is False
    assert WorkspaceInherited.__pg_rls_enabled__ is True
    assert WorkspaceInherited.__pg_rls_forced__ is True
    assert WorkspaceInheritedUnforced.__pg_rls_enabled__ is True
    assert WorkspaceInheritedUnforced.__pg_rls_forced__ is False
    assert WorkspaceOptOut.__pg_rls_enabled__ is False
    assert WorkspaceOptOut.__pg_rls_forced__ is False
    assert Member.__pg_rls_enabled__ is False
    assert Member.__pg_rls_forced__ is False
    assert SpeciesType.__pg_rls_enabled__ is False
    assert SpeciesType.__pg_rls_forced__ is False
    assert SpeciesType.__pg_resolved_policies__ == ()

    # Policy constructor validation errors
    pol_cls, pc, pub = pgd.Policy, pgd.enums.PolicyCmd, Document.is_public
    s_err = pgd.errors.SchemaLintError
    for kw, exc, match in (
        ({"name": _any(123), "using": pub}, TypeError, "Policy name must be a str"),
        ({"name": "BadPolicy", "using": pub}, s_err, "lowercase snake_case"),
        ({"name": "p", "cmd": _any("SELECT"), "using": pub}, TypeError, "PolicyCmd enum member"),
        ({"name": "p", "permissive": _any("yes"), "using": pub}, TypeError, r"permissive=.*bool"),
        ({"name": "p", "roles": _any("app_user"), "using": pub}, TypeError, "sequence of Role"),
        ({"name": "p", "roles": _any(APP_ROLE), "using": pub}, TypeError, "sequence of Role"),
        ({"name": "p", "roles": _any((123,)), "using": pub}, TypeError, "entries must be Role"),
        ({"name": "p", "roles": ("pg_read_all_data",), "using": pub}, s_err, "'pg_' prefix"),
        ({"name": "p", "using": _any(Document.document_id)}, TypeError, r"Expr\[bool\]"),
        ({"name": "p", "using": _any("is_public = true")}, TypeError, r"typed pg\.Expr\[bool\]"),
        ({"name": "p", "using": Document.workspace_id == pgd.param("wid", int)}, s_err, "param"),
        ({"name": "p", "cmd": pc.INSERT, "using": pub}, s_err, "INSERT forbids `using`"),
        ({"name": "p", "cmd": pc.SELECT, "using": pub, "with_check": pub}, s_err, "SELECT forbids"),
        ({"name": "p", "cmd": pc.DELETE, "using": pub, "with_check": pub}, s_err, "DELETE forbids"),
        ({"name": "p"}, s_err, "requires at least one"),
    ):
        with pytest.raises(exc, match=match):
            pol_cls(**_any(kw))

    # Table-level RLS negative rules
    def _bad_rls(
        exc: type[Exception],
        match: str,
        name: str,
        base: type[pgd.Table] = pgd.Table,
        extra: dict[str, Any] | None = None,
        **kw: Any,
    ) -> None:
        pk = f"{''.join(f'_{ch.lower()}' if ch.isupper() else ch for ch in name).lstrip('_')}_id"
        ann = {pk: pgd.Col[int], **((extra or {}).get("__annotations__", {}))}
        rest = {k: v for k, v in (extra or {}).items() if k != "__annotations__"}
        ns: dict[str, Any] = {"__annotations__": ann, pk: pgd.pk(), **rest}
        if base is pgd.Table and "temp" not in kw:
            kw.setdefault("schema", "workspace")
        with pytest.raises(exc, match=match):
            type(name, (base,), ns, **kw)

    flag_ns = {"__annotations__": {"flag": pgd.Col[bool]}, "flag": pgd.col()}
    _bad_rls(TypeError, "`rls=` must be a bool", "BadRlsType", rls="yes")
    _bad_rls(TypeError, "`force_rls=` must be a bool", "BadForceType", rls=True, force_rls="yes")
    _bad_rls(
        s_err,
        "`force_rls=True` requires `rls=True`",
        "BadAbstractForce",
        abstract=True,
        force_rls=True,
    )
    _bad_rls(s_err, "`force_rls=True` requires `rls=True`", "BadConcreteForce", force_rls=True)
    _bad_rls(
        s_err,
        "cannot set `rls=False`",
        "BadPolicyRlsFalse",
        extra={
            **flag_ns,
            "__policies__": classmethod(lambda c: (pgd.Policy("p_read", using=c.flag),)),
        },
        rls=False,
    )
    _bad_rls(s_err, r"resolved 0 pg\.Policy entries", "BadRlsNoPolicies", rls=True)
    _bad_rls(
        s_err,
        "__policies__",
        "BadPolicyInConstraints",
        extra={
            **flag_ns,
            "__constraints__": classmethod(lambda c: (_any(pgd.Policy("p_w", using=c.flag)),)),
        },
    )
    _bad_rls(
        s_err,
        "Duplicate policy name",
        "BadDupPolicy",
        extra={
            **flag_ns,
            "__policies__": classmethod(
                lambda c: (
                    pgd.Policy("same_pol", using=c.flag),
                    pgd.Policy("same_pol", cmd=pc.SELECT, using=c.flag),
                )
            ),
        },
    )
    _bad_rls(
        s_err,
        "cannot be assigned as a class attribute",
        "BadBarePolicy",
        extra={**flag_ns, "p": pgd.Policy("bare_pol", using=pub)},
    )
    _bad_rls(
        s_err, "temp tables cannot enable RLS", "BadTempRls", temp=pgd.enums.OnCommit.DROP, rls=True
    )
    _bad_rls(
        s_err, "read_only=True tables cannot enable RLS", "BadReadOnlyRls", read_only=True, rls=True
    )
    _bad_rls(
        s_err,
        r"STI variant .* cannot enable RLS",
        "BadStiRls",
        base=ItemBase,
        variant=ItemKindType.PRIMARY,
        rls=True,
    )

    # Abstract __policies__ inheritance, opt-out, __checks__ rejection, non-Policy/non-classmethod
    assert InheritedPolicyChild.__pg_rls_enabled__ is True
    assert len(InheritedPolicyChild.__pg_resolved_policies__) == 1
    assert InheritedPolicyChild.__pg_resolved_policies__[0].name == "base_tenant_iso"
    assert InheritedPolicyOptOut.__pg_rls_enabled__ is False
    assert InheritedPolicyOptOut.__pg_resolved_policies__ == ()
    assert pgd.Table.__policies__() == ()
    assert SpeciesType.__policies__() == ()
    _bad_rls(s_err, "__checks__", "BadChecksAttr", extra={"__checks__": ()})
    _bad_rls(
        TypeError,
        r"__policies__\(\) items must be pg\.Policy",
        "BadPolicyReturnVal",
        extra={"__policies__": classmethod(lambda _c: ("not-a-policy",))},
    )
    _bad_rls(
        s_err, "must be declared as a `@classmethod`", "BadAbsPolChild", base=BadAbstractPolicyBase
    )
    _ = CURRENT_TENANT


def test_registry_roles_merging_and_rbac_schema_linting() -> None:
    reg_a = pgd.Registry(Workspace, Member, Document, roles={APP_ROLE: APP_ROLE_GRANTS})
    reg_b = pgd.Registry(
        MembershipWindow,
        DocumentTemporalAccess,
        DocumentCompositeUniqueAccess,
        DocumentSeqScanOptOut,
        DocumentJoinedSubqueryOptOut,
        DocumentNestedSubqueryOptOut,
        DocumentUncorrelatedSubquery,
        roles={APP_ROLE: APP_ROLE_GRANTS, AUDITOR_ROLE: AUDITOR_ROLE_GRANTS},
    )
    assert reg_a.roles == (APP_ROLE,)
    assert reg_a.role_grants == {APP_ROLE: APP_ROLE_GRANTS}

    # Explicitly grantless role syntax `{ROLE: ()}` is accepted.
    grantless_role = pgd.Role("app_grantless")
    reg_grantless = pgd.Registry(Workspace, roles={grantless_role: ()})
    assert reg_grantless.role_grants == {grantless_role: ()}
    assert reg_grantless.freeze().role_grants == {grantless_role: ()}

    merged = reg_a | reg_b
    assert merged.roles == (APP_ROLE, AUDITOR_ROLE)
    merged_plus = reg_a + reg_b
    assert merged_plus.roles == (APP_ROLE, AUDITOR_ROLE)
    replaced = merged.replace(Workspace)
    assert replaced.roles == (APP_ROLE, AUDITOR_ROLE)

    # Register additional roles on an existing Registry (including a table-scoped Grant)
    extra_role = pgd.Role("app_writer")
    extra_grants = (pgd.Grant.table(Document),)
    reg_extra = pgd.Registry(Workspace, Member, Document).register(
        roles={APP_ROLE: APP_ROLE_GRANTS, extra_role: extra_grants}
    )
    assert reg_extra.roles == (APP_ROLE, extra_role)
    assert reg_extra.freeze().roles == (APP_ROLE, extra_role)

    # Subquery with non-table UnnestSource join and allow_seq_scan
    u_src = pgd.unnest(tag=["vip"])
    unnest_pol = pgd.Policy(
        "unnest_join_read",
        cmd=pgd.enums.PolicyCmd.SELECT,
        roles=(APP_ROLE,),
        using=pgd.exists(
            pgd.select(Member)
            .columns(Member.member_id)
            .join(u_src, on=Member.badge_code == u_src.tag)
            .allow_seq_scan(reason="unnest filter")
        ),
    )
    assert unnest_pol.subquery_checks[0].allow_seq_scan_reason == "unnest filter"

    # Freeze succeeds across indexed, temporal, unique, opt-out, and uncorrelated policies
    frozen = merged.freeze()
    assert frozen.roles == (APP_ROLE, AUDITOR_ROLE)
    assert frozen.replace(Workspace).roles == (APP_ROLE, AUDITOR_ROLE)
    assert (frozen | pgd.Registry(DocumentUnforced)).roles == (APP_ROLE, AUDITOR_ROLE)
    assert "<svg" in frozen.to_svg_erd()

    # Conflicting Role definitions (grants or required_settings) raise SchemaLintError
    with pytest.raises(pgd.errors.SchemaLintError, match="Conflicting grants"):
        _ = reg_a | pgd.Registry(Workspace, roles={APP_ROLE: (pgd.Grant.schema("workspace"),)})
    conflicting_settings = pgd.Role("app_user", required_settings=(CURRENT_TENANT,))
    with pytest.raises(pgd.errors.SchemaLintError, match=r"Conflicting pg\.Role definitions"):
        _ = reg_a | pgd.Registry(Workspace, roles={conflicting_settings: APP_ROLE_GRANTS})
    with pytest.raises(pgd.errors.SchemaLintError, match=r"Conflicting pg\.Role definitions"):
        validate_schema_set([Workspace], roles=(APP_ROLE, conflicting_settings))
    with pytest.raises(pgd.errors.SchemaLintError, match=r"Conflicting pg\.Role definitions"):
        validate_schema_set(
            [Workspace],
            roles={APP_ROLE: APP_ROLE_GRANTS, conflicting_settings: APP_ROLE_GRANTS},
        )

    # Non-Mapping roles= raises TypeError; non-Role key raises SchemaLintError
    with pytest.raises(TypeError, match=r"Mapping\[Role, Sequence\[Grant\]\]"):
        pgd.Registry(Workspace, roles=_any(("app_user",)))
    with pytest.raises(pgd.errors.SchemaLintError, match=r"Registry roles keys must be pg\.Role"):
        pgd.Registry(Workspace, roles=_any({"app_user": ()}))
    with pytest.raises(pgd.errors.SchemaLintError, match=r"Registry roles must be pg\.Role"):
        validate_schema_set([Workspace], roles=_any(("app_user",)))

    # Grant targeting unregistered table raises SchemaLintError
    bad_tbl_role = pgd.Role("bad_tbl_role")
    with pytest.raises(pgd.errors.SchemaLintError, match=r"not registered in this pg\.Registry"):
        pgd.Registry(Workspace, roles={bad_tbl_role: (pgd.Grant.table(AnalyticsMetric),)}).freeze()

    # Grant targeting schema with no managed tables raises SchemaLintError
    bad_schema_role = pgd.Role("bad_schema_role")
    with pytest.raises(
        pgd.errors.SchemaLintError, match=r"has no managed tables in this pg\.Registry"
    ):
        pgd.Registry(Workspace, roles={bad_schema_role: (pgd.Grant.tables("analytics"),)}).freeze()

    # Policy referencing undeclared role raises SchemaLintError
    with pytest.raises(pgd.errors.SchemaLintError, match="undeclared role 'ghost_role'"):
        pgd.Registry(DocumentUndeclaredRole, roles={APP_ROLE: APP_ROLE_GRANTS}).freeze()

    # Policy subquery referencing unmanaged table raises SchemaLintError (closed-world)
    with pytest.raises(
        pgd.errors.SchemaLintError, match=r"references unmanaged table 'workspace\.member'"
    ):
        pgd.Registry(Workspace, Document, roles={APP_ROLE: APP_ROLE_GRANTS}).freeze()

    # Policy correlated subquery on unindexed column raises SchemaLintError
    with pytest.raises(
        pgd.errors.SchemaLintError, match=r"add `pg\.Index\(\.\.\.\)`.*allow_seq_scan"
    ):
        pgd.Registry(
            Workspace, Member, DocumentUnindexedSubquery, roles={APP_ROLE: APP_ROLE_GRANTS}
        ).freeze()

    # Policy correlated subquery on expression-only indexed column raises SchemaLintError
    with pytest.raises(pgd.errors.SchemaLintError, match=r"none of which is the leftmost column"):
        pgd.Registry(
            Workspace, Member, DocumentExprIndexOnly, roles={APP_ROLE: APP_ROLE_GRANTS}
        ).freeze()


def test_append_only_table_option_and_negative_guardrails() -> None:
    assert AppendOnlyAuditEntry.__pg_meta__.append_only is True
    assert AppendOnlyAuditEntry._to_ir_spec().append_only is True
    assert Workspace.__pg_meta__.append_only is False
    assert Workspace._to_ir_spec().append_only is False

    s_err = pgd.errors.SchemaLintError
    with pytest.raises(TypeError, match=r"`append_only=` must be a bool"):
        type(
            "BadAppendOnlyType",
            (pgd.Table,),
            {
                "__annotations__": {"bad_append_only_type_id": pgd.Col[int]},
                "bad_append_only_type_id": pgd.pk(),
            },
            schema="workspace",
            append_only=_any("yes"),
        )
    with pytest.raises(s_err, match=r"cannot be combined with `read_only=True`"):
        type(
            "BadAppendOnlyRo",
            (pgd.Table,),
            {
                "__annotations__": {"bad_append_only_ro_id": pgd.Col[int]},
                "bad_append_only_ro_id": pgd.pk(),
            },
            schema="workspace",
            read_only=True,
            append_only=True,
        )
    with pytest.raises(s_err, match=r"cannot be combined with `temp=OnCommit`"):
        type(
            "BadAppendOnlyTemp",
            (pgd.Table,),
            {
                "__annotations__": {"bad_append_only_temp_id": pgd.Col[int]},
                "bad_append_only_temp_id": pgd.pk(),
            },
            temp=pgd.enums.OnCommit.DROP,
            append_only=True,
        )
    with pytest.raises(s_err, match=r"cannot be declared on an STI variant"):
        type(
            "BadAppendOnlySti",
            (ItemBase,),
            {},
            variant=ItemKindType.PRIMARY,
            append_only=True,
        )


@pytest.mark.parametrize(
    ("name", "cmd", "permissive", "roles", "has_using", "has_check", "subquery_count"),
    [
        (
            "workspace_select",
            pgd.enums.PolicyCmd.SELECT,
            True,
            ("app_user", "PUBLIC"),
            True,
            False,
            1,
        ),
        ("workspace_insert", pgd.enums.PolicyCmd.INSERT, True, ("app_user",), False, True, 0),
        ("workspace_restrictive", pgd.enums.PolicyCmd.UPDATE, False, ("app_user",), True, True, 0),
        ("workspace_delete", pgd.enums.PolicyCmd.DELETE, True, (), True, False, 0),
    ],
)
def test_resolved_policy_fields_preserve_all_attributes(
    name: str,
    cmd: pgd.enums.PolicyCmd,
    permissive: bool,
    roles: tuple[str, ...],
    has_using: bool,
    has_check: bool,
    subquery_count: int,
) -> None:
    pol = next(p for p in Document.__pg_resolved_policies__ if p.name == name)
    assert pol.cmd is cmd
    assert pol.permissive is permissive
    assert pol.roles == roles
    assert (pol.using_sql is not None) is has_using
    assert (pol.using_expr is not None) is has_using
    assert (pol.with_check_sql is not None) is has_check
    assert (pol.with_check_expr is not None) is has_check
    assert len(pol.subquery_checks) == subquery_count


@pytest.mark.negative_guardrail
def test_policy_63_byte_collision_and_abstract_merge_order() -> None:
    prefix = "pol_" + "a" * 59
    with pytest.raises(pgd.errors.SchemaLintError, match="Duplicate policy name"):

        class TruncatedDupPolicy(pgd.Table, schema="workspace"):
            truncated_dup_policy_id: pgd.Col[int] = pgd.pk()
            flag: pgd.Col[bool] = pgd.col()

            @classmethod
            def __policies__(cls) -> tuple[pgd.Policy, ...]:
                return (
                    pgd.Policy(f"{prefix}_one", using=cls.flag),
                    pgd.Policy(f"{prefix}_two", cmd=pgd.enums.PolicyCmd.SELECT, using=cls.flag),
                )

    class MergedPolBase(pgd.Table, abstract=True, schema="workspace", rls=True):
        flag: pgd.Col[bool] = pgd.col(default=True)

        @classmethod
        def __policies__(cls) -> tuple[pgd.Policy, ...]:
            return (pgd.Policy("base_pol", using=cls.flag),)

    class MergedPolChild(MergedPolBase):
        merged_pol_child_id: pgd.Col[int] = pgd.pk()

        @classmethod
        def __policies__(cls) -> tuple[pgd.Policy, ...]:
            return (pgd.Policy("child_pol", cmd=pgd.enums.PolicyCmd.SELECT, using=cls.flag),)

    assert [p.name for p in MergedPolChild.__pg_resolved_policies__] == ["base_pol", "child_pol"]

    with pytest.raises(pgd.errors.SchemaLintError, match="Duplicate policy name 'base_pol'"):

        class DupInheritedPolChild(MergedPolBase):
            dup_inherited_pol_child_id: pgd.Col[int] = pgd.pk()

            @classmethod
            def __policies__(cls) -> tuple[pgd.Policy, ...]:
                return (pgd.Policy("base_pol", cmd=pgd.enums.PolicyCmd.SELECT, using=cls.flag),)


@pytest.mark.negative_guardrail
def test_runtime_policy_resolution_abstract_hops_and_leftmost_pk_coverage() -> None:
    """Exercise policy resolution, abstract policy inheritance, and leftmost PK index checks."""

    class BasePolicyMixin(pgd.Table, abstract=True, schema="workspace", rls=True):
        tenant_id: pgd.Col[int] = pgd.col()

        @classmethod
        def __policies__(cls) -> tuple[pgd.Policy, ...]:
            return (
                pgd.Policy(
                    "base_select",
                    cmd=pgd.enums.PolicyCmd.SELECT,
                    roles=(APP_ROLE,),
                    using=cls.tenant_id == CURRENT_TENANT.current(),
                ),
            )

    class MiddleNoPolicyMixin(BasePolicyMixin, abstract=True):
        active: pgd.Col[bool] = pgd.col(default=True)

    class RuntimePolicyTable(MiddleNoPolicyMixin):
        runtime_policy_table_id: pgd.Col[int] = pgd.pk()

        @classmethod
        def __policies__(cls) -> tuple[pgd.Policy, ...]:
            return (
                pgd.Policy(
                    "child_insert",
                    cmd=pgd.enums.PolicyCmd.INSERT,
                    roles=(APP_ROLE,),
                    with_check=cls.tenant_id == CURRENT_TENANT.current(),
                ),
                pgd.Policy(
                    "child_update_restrictive",
                    cmd=pgd.enums.PolicyCmd.UPDATE,
                    permissive=False,
                    roles=(APP_ROLE,),
                    using=cls.active,
                    with_check=cls.active,
                ),
                pgd.Policy(
                    "child_delete_subquery",
                    cmd=pgd.enums.PolicyCmd.DELETE,
                    roles=(),
                    using=pgd.exists(
                        pgd.select(DoorEvent)
                        .columns(DoorEvent.door_event_id)
                        .where(DoorEvent.door_event_id == cls.tenant_id)
                    ),
                ),
            )

    class RuntimePolicyOptOut(MiddleNoPolicyMixin, rls=False):
        runtime_policy_opt_out_id: pgd.Col[int] = pgd.pk()

    assert RuntimePolicyOptOut.__pg_rls_enabled__ is False
    assert RuntimePolicyOptOut.__pg_resolved_policies__ == ()

    by_name = {p.name: p for p in RuntimePolicyTable.__pg_resolved_policies__}
    assert tuple(by_name) == (
        "base_select",
        "child_insert",
        "child_update_restrictive",
        "child_delete_subquery",
    )
    assert by_name["base_select"].cmd is pgd.enums.PolicyCmd.SELECT
    assert by_name["base_select"].permissive is True
    assert by_name["base_select"].roles == ("app_user",)
    assert by_name["base_select"].using_sql is not None
    assert by_name["base_select"].using_expr is not None
    assert by_name["base_select"].with_check_sql is None
    assert by_name["base_select"].with_check_expr is None
    assert by_name["child_insert"].cmd is pgd.enums.PolicyCmd.INSERT
    assert by_name["child_insert"].using_sql is None
    assert by_name["child_insert"].with_check_sql is not None
    assert by_name["child_insert"].with_check_expr is not None
    assert by_name["child_update_restrictive"].cmd is pgd.enums.PolicyCmd.UPDATE
    assert by_name["child_update_restrictive"].permissive is False
    assert by_name["child_delete_subquery"].roles == ()
    assert len(by_name["child_delete_subquery"].subquery_checks) == 1

    # Filtering on DoorEvent's leftmost PK col (`door_event_id`) passes validate_schema_set.
    validate_schema_set([DoorEvent, RuntimePolicyTable], roles=(APP_ROLE,))

    # Filtering ONLY on DoorEvent's 2nd composite-PK col (`scanned_at`) MUST fail (pk_order[:1]).
    class BadSecondPkColPolicy(pgd.Table, schema="workspace"):
        bad_second_pk_col_policy_id: pgd.Col[int] = pgd.pk()
        ts_ref: pgd.Col[int] = pgd.col()

        @classmethod
        def __policies__(cls) -> tuple[pgd.Policy, ...]:
            return (
                pgd.Policy(
                    "second_pk_scan",
                    cmd=pgd.enums.PolicyCmd.SELECT,
                    roles=(APP_ROLE,),
                    using=pgd.exists(
                        pgd.select(DoorEvent)
                        .columns(DoorEvent.door_event_id)
                        .where(DoorEvent.scanned_at == pgd.func("to_timestamp", cls.ts_ref))
                    ),
                ),
            )

    with pytest.raises(pgd.errors.SchemaLintError, match=r"none of which is the leftmost column"):
        validate_schema_set([DoorEvent, BadSecondPkColPolicy], roles=(APP_ROLE,))
