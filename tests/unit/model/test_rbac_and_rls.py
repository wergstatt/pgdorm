from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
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
    AUDITOR_ROLE,
    CURRENT_TENANT,
    AnalyticsMetric,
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
    assert pg.enums.PolicyCmd is pgm.enums.PolicyCmd
    assert not hasattr(pgm, "PolicyCmd")
    assert pg.enums.PolicyCmd is pgt.PolicyCmd
    assert pg.enums.Privilege is pgt.Privilege
    assert pg.enums.DefaultPrivilegeObject is pgt.DefaultPrivilegeObject
    assert [m.value for m in pg.enums.PolicyCmd] == ["ALL", "SELECT", "INSERT", "UPDATE", "DELETE"]
    assert [m.value for m in pg.enums.DefaultPrivilegeObject] == ["TABLES", "SEQUENCES"]
    assert pg.enums.Privilege.SELECT.value == "SELECT"
    assert pg.enums.Privilege.ALL.value == "ALL"


def test_role_and_grant_ergonomics_and_validation() -> None:
    g_schema = pg.Grant.schema("workspace")
    assert g_schema.kind == "schema"
    assert g_schema.schema_name == "workspace"
    assert g_schema.table_name is None
    assert g_schema.privileges == (pg.enums.Privilege.USAGE,)
    assert g_schema.include_sequences is True

    g_schema_custom = pg.Grant.schema(
        "workspace",
        privileges=(pg.enums.Privilege.USAGE, pg.enums.Privilege.CREATE, pg.enums.Privilege.USAGE),
        include_sequences=False,
    )
    assert g_schema_custom.privileges == (pg.enums.Privilege.USAGE, pg.enums.Privilege.CREATE)
    assert g_schema_custom.include_sequences is False

    g_table = pg.Grant.table(Workspace)
    assert g_table.kind == "table"
    assert g_table.schema_name == "workspace"
    assert g_table.table_name == "workspace"
    assert g_table.privileges == (
        pg.enums.Privilege.SELECT,
        pg.enums.Privilege.INSERT,
        pg.enums.Privilege.UPDATE,
        pg.enums.Privilege.DELETE,
    )

    g_type_table = pg.Grant.table(SpeciesType, privileges=(pg.enums.Privilege.SELECT,))
    assert g_type_table.table_name == "species_type"

    g_sti = pg.Grant.table(
        CardPayment, privileges=(pg.enums.Privilege.SELECT, pg.enums.Privilege.UPDATE)
    )
    assert g_sti.table_name == "payment"

    g_tables = pg.Grant.tables("workspace")
    assert g_tables.kind == "tables"
    assert g_tables.include_schema is True
    assert g_tables.include_sequences is True
    assert g_tables.default_privileges is True

    g_seqs = pg.Grant.sequences("workspace")
    assert g_seqs.kind == "sequences"
    assert g_seqs.privileges == (pg.enums.Privilege.USAGE, pg.enums.Privilege.SELECT)

    base_role = pg.Role("app_reader")
    assert base_role.name == "app_reader"
    assert base_role.grants == ()
    extended = base_role.grant(g_schema, g_table).grant(g_schema)
    assert base_role.grants == ()
    assert extended.grants == (g_schema, g_table)
    assert hash(extended) == hash(pg.Role("app_reader", grants=(g_schema, g_table)))

    # Role name & grant validation errors
    with pytest.raises(TypeError, match="Role name must be a str"):
        pg.Role(_any(42))
    for reserved in ("public", "PUBLIC", "pg_read_all_data", "_pgdorm", "_pgdorm_admin"):
        with pytest.raises(pg.SchemaLintError):
            pg.Role(reserved)
    with pytest.raises(pg.SchemaLintError, match="PostgreSQL keyword"):
        pg.Role("select")
    with pytest.raises(pg.SchemaLintError, match="lowercase snake_case"):
        pg.Role("AppUser")
    with pytest.raises(TypeError, match=r"pg\.Grant instances"):
        pg.Role("app_reader", grants=_any(("not-a-grant",)))
    with pytest.raises(TypeError, match=r"pg\.Grant instances"):
        base_role.grant(_any("not-a-grant"))

    # Grant validation errors
    with pytest.raises(pg.SchemaLintError, match="Unsupported Grant kind"):
        pg.Grant(
            kind=_any("bogus"), schema_name="workspace", privileges=(pg.enums.Privilege.USAGE,)
        )
    with pytest.raises(pg.SchemaLintError, match="non-empty table_name"):
        pg.Grant(kind="table", schema_name="workspace", privileges=(pg.enums.Privilege.SELECT,))
    with pytest.raises(pg.SchemaLintError, match="cannot specify `table_name=`"):
        pg.Grant(
            kind="schema",
            schema_name="workspace",
            table_name="workspace",
            privileges=(pg.enums.Privilege.USAGE,),
        )
    with pytest.raises(TypeError, match="Grant schema must be a str"):
        pg.Grant.schema(_any(123))
    with pytest.raises(pg.SchemaLintError, match="'_pgdorm' is reserved"):
        pg.Grant.schema("_pgdorm")
    with pytest.raises(pg.SchemaLintError, match="'pg_' prefix"):
        pg.Grant.schema("pg_catalog")
    with pytest.raises(TypeError, match="not str"):
        pg.Grant.schema("workspace", privileges=_any("USAGE"))
    with pytest.raises(TypeError, match="Privilege enum member"):
        pg.Grant.schema("workspace", privileges=_any(("USAGE",)))
    with pytest.raises(pg.SchemaLintError, match="Invalid table privilege"):
        pg.Grant.table(Workspace, privileges=(pg.enums.Privilege.USAGE,))
    with pytest.raises(pg.SchemaLintError, match="Invalid schema privilege"):
        pg.Grant.schema("workspace", privileges=(pg.enums.Privilege.DELETE,))
    with pytest.raises(pg.SchemaLintError, match="Invalid sequences privilege"):
        pg.Grant.sequences("workspace", privileges=(pg.enums.Privilege.DELETE,))
    with pytest.raises(pg.SchemaLintError, match="requires at least one Privilege"):
        pg.Grant.tables("workspace", privileges=())

    # Grant.table rejections
    for bad_tbl in ("workspace", int, pg.Table, pg.TypeTable):
        with pytest.raises(pg.SchemaLintError, match=r"concrete pg\.Table or pg\.TypeTable"):
            pg.Grant.table(_any(bad_tbl))
    with pytest.raises(pg.SchemaLintError, match="abstract table"):
        pg.Grant.table(SecurityDeskLog)
    with pytest.raises(pg.SchemaLintError, match="temporary table"):
        pg.Grant.table(StageGuestFeed)
    with pytest.raises(pg.SchemaLintError, match="read_only=True"):
        pg.Grant.table(DoorEventDefault)


def test_policy_compilation_rls_defaults_and_negative_rules() -> None:
    # Auto-enabled & forced RLS via pg.Policy, explicit rls=True, force_rls=False, and inheritance
    assert Document.__pg_rls_enabled__ is True
    assert Document.__pg_rls_forced__ is True
    assert len(Document.__pg_resolved_policies__) == 4
    select_pol = Document.__pg_resolved_policies__[0]
    assert isinstance(select_pol, ResolvedPolicy)
    assert select_pol.name == "workspace_select"
    assert select_pol.cmd is pg.enums.PolicyCmd.SELECT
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
    assert insert_pol.cmd is pg.enums.PolicyCmd.INSERT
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
    with pytest.raises(TypeError, match="Policy name must be a str"):
        pg.Policy(_any(123), using=Document.is_public)
    with pytest.raises(pg.SchemaLintError, match="lowercase snake_case"):
        pg.Policy("BadPolicy", using=Document.is_public)
    with pytest.raises(TypeError, match="PolicyCmd enum member"):
        pg.Policy("good_name", cmd=_any("SELECT"), using=Document.is_public)
    with pytest.raises(TypeError, match=r"permissive=.*must be a bool"):
        pg.Policy("good_name", permissive=_any("yes"), using=Document.is_public)
    with pytest.raises(TypeError, match="sequence of Role or str"):
        pg.Policy("good_name", roles=_any("app_user"), using=Document.is_public)
    with pytest.raises(TypeError, match="sequence of Role or str"):
        pg.Policy("good_name", roles=_any(APP_ROLE), using=Document.is_public)
    with pytest.raises(TypeError, match="entries must be Role or str"):
        pg.Policy("good_name", roles=_any((123,)), using=Document.is_public)
    with pytest.raises(pg.SchemaLintError, match="'pg_' prefix"):
        pg.Policy("good_name", roles=("pg_read_all_data",), using=Document.is_public)
    with pytest.raises(TypeError, match=r"boolean pg\.Expr\[bool\] or pg\.Col\[bool\]"):
        pg.Policy("good_name", using=_any(Document.document_id))
    with pytest.raises(TypeError, match=r"typed pg\.Expr\[bool\]"):
        pg.Policy("good_name", using=_any("is_public = true"))
    with pytest.raises(pg.SchemaLintError, match="param"):
        pg.Policy("good_name", using=Document.workspace_id == pg.param("wid", int))
    with pytest.raises(pg.SchemaLintError, match="INSERT forbids `using`"):
        pg.Policy("good_name", cmd=pg.enums.PolicyCmd.INSERT, using=Document.is_public)
    with pytest.raises(pg.SchemaLintError, match="SELECT forbids `with_check`"):
        pg.Policy(
            "good_name",
            cmd=pg.enums.PolicyCmd.SELECT,
            using=Document.is_public,
            with_check=Document.is_public,
        )
    with pytest.raises(pg.SchemaLintError, match="DELETE forbids `with_check`"):
        pg.Policy(
            "good_name",
            cmd=pg.enums.PolicyCmd.DELETE,
            using=Document.is_public,
            with_check=Document.is_public,
        )
    with pytest.raises(pg.SchemaLintError, match="requires at least one"):
        pg.Policy("good_name")

    # Table-level RLS negative rules
    with pytest.raises(TypeError, match="`rls=` must be a bool"):

        class BadRlsType(pg.Table, schema="workspace", rls="yes"):
            bad_rls_type_id: pg.Col[int] = pg.pk()

    with pytest.raises(TypeError, match="`force_rls=` must be a bool"):

        class BadForceType(pg.Table, schema="workspace", rls=True, force_rls="yes"):
            bad_force_type_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="`force_rls=True` requires `rls=True`"):

        class BadAbstractForce(pg.Table, abstract=True, schema="workspace", force_rls=True):
            code: pg.Col[str] = pg.col()

    with pytest.raises(pg.SchemaLintError, match="`force_rls=True` requires `rls=True`"):

        class BadConcreteForce(pg.Table, schema="workspace", force_rls=True):
            bad_concrete_force_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="cannot set `rls=False`"):

        class BadPolicyRlsFalse(pg.Table, schema="workspace", rls=False):
            bad_policy_rls_false_id: pg.Col[int] = pg.pk()
            flag: pg.Col[bool] = pg.col()

            @classmethod
            def __policies__(cls) -> tuple[pg.Policy, ...]:
                return (pg.Policy("p_read", using=cls.flag),)

    with pytest.raises(pg.SchemaLintError, match=r"resolved 0 pg\.Policy entries"):

        class BadRlsNoPolicies(pg.Table, schema="workspace", rls=True):
            bad_rls_no_policies_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="__policies__"):

        class BadPolicyInConstraints(pg.Table, schema="workspace"):
            bad_policy_in_constraints_id: pg.Col[int] = pg.pk()
            flag: pg.Col[bool] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (_any(pg.Policy("p_wrong_hook", using=cls.flag)),)

    with pytest.raises(pg.SchemaLintError, match="Duplicate policy name"):

        class BadDupPolicy(pg.Table, schema="workspace"):
            bad_dup_policy_id: pg.Col[int] = pg.pk()
            flag: pg.Col[bool] = pg.col()

            @classmethod
            def __policies__(cls) -> tuple[pg.Policy, ...]:
                return (
                    pg.Policy("same_pol", using=cls.flag),
                    pg.Policy("same_pol", cmd=pg.enums.PolicyCmd.SELECT, using=cls.flag),
                )

    with pytest.raises(pg.SchemaLintError, match="cannot be assigned as a class attribute"):

        class BadBarePolicy(pg.Table, schema="workspace"):
            bad_bare_policy_id: pg.Col[int] = pg.pk()
            flag: pg.Col[bool] = pg.col()
            p = pg.Policy("bare_pol", using=Document.is_public)

    with pytest.raises(pg.SchemaLintError, match="temp tables cannot enable RLS"):

        class BadTempRls(pg.Table, temp=pg.enums.OnCommit.DROP, rls=True):
            val: pg.Col[str] = pg.col()

    with pytest.raises(pg.SchemaLintError, match="read_only=True tables cannot enable RLS"):

        class BadReadOnlyRls(pg.Table, schema="workspace", read_only=True, rls=True):
            val: pg.Col[str] = pg.col()

    with pytest.raises(pg.SchemaLintError, match=r"STI variant .* cannot enable RLS"):

        class BadStiRls(ItemBase, variant=ItemKindType.PRIMARY, rls=True):
            extra_note: pg.Col[str] = pg.col()

    # Abstract __policies__ inheritance, opt-out, __checks__ rejection, non-Policy/non-classmethod
    assert InheritedPolicyChild.__pg_rls_enabled__ is True
    assert len(InheritedPolicyChild.__pg_resolved_policies__) == 1
    assert InheritedPolicyChild.__pg_resolved_policies__[0].name == "base_tenant_iso"
    assert InheritedPolicyOptOut.__pg_rls_enabled__ is False
    assert InheritedPolicyOptOut.__pg_resolved_policies__ == ()
    assert pg.Table.__policies__() == ()
    assert SpeciesType.__policies__() == ()

    with pytest.raises(pg.SchemaLintError, match="__checks__"):

        class BadChecksAttr(pg.Table, schema="workspace"):
            bad_checks_attr_id: pg.Col[int] = pg.pk()
            __checks__ = ()

    with pytest.raises(TypeError, match=r"__policies__\(\) items must be pg\.Policy"):

        class BadPolicyReturnVal(pg.Table, schema="workspace"):
            bad_policy_return_val_id: pg.Col[int] = pg.pk()

            @classmethod
            def __policies__(cls) -> Any:
                return ("not-a-policy",)

    with pytest.raises(pg.SchemaLintError, match="must be declared as a `@classmethod`"):

        class BadAbsPolChild(BadAbstractPolicyBase):
            bad_abs_pol_child_id: pg.Col[int] = pg.pk()

    _ = CURRENT_TENANT


def test_registry_roles_merging_and_rbac_schema_linting() -> None:
    reg_a = pg.Registry(Workspace, Member, Document, roles=(APP_ROLE,))
    reg_b = pg.Registry(
        MembershipWindow,
        DocumentTemporalAccess,
        DocumentCompositeUniqueAccess,
        DocumentSeqScanOptOut,
        DocumentJoinedSubqueryOptOut,
        DocumentNestedSubqueryOptOut,
        DocumentUncorrelatedSubquery,
        roles=(APP_ROLE, AUDITOR_ROLE),
    )
    assert reg_a.roles == (APP_ROLE,)

    merged = reg_a | reg_b
    assert merged.roles == (APP_ROLE, AUDITOR_ROLE)
    merged_plus = reg_a + reg_b
    assert merged_plus.roles == (APP_ROLE, AUDITOR_ROLE)
    replaced = merged.replace(Workspace)
    assert replaced.roles == (APP_ROLE, AUDITOR_ROLE)

    # Register additional roles on an existing Registry (including a table-scoped Grant)
    extra_role = pg.Role("app_writer", grants=(pg.Grant.table(Document),))
    reg_extra = pg.Registry(Workspace, Member, Document).register(roles=(APP_ROLE, extra_role))
    assert reg_extra.roles == (APP_ROLE, extra_role)
    assert reg_extra.freeze().roles == (APP_ROLE, extra_role)

    # Subquery with non-table UnnestSource join and allow_seq_scan
    u_src = pg.unnest(tag=["vip"])
    unnest_pol = pg.Policy(
        "unnest_join_read",
        cmd=pg.enums.PolicyCmd.SELECT,
        roles=(APP_ROLE,),
        using=pg.exists(
            pg.select(Member)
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
    assert (frozen | pg.Registry(DocumentUnforced)).roles == (APP_ROLE, AUDITOR_ROLE)
    assert "<svg" in frozen.to_svg_erd()

    # Conflicting Role definitions with the same name raise SchemaLintError
    conflicting = pg.Role("app_user", grants=(pg.Grant.schema("workspace"),))
    with pytest.raises(pg.SchemaLintError, match=r"Conflicting pg\.Role definitions"):
        _ = reg_a | pg.Registry(Workspace, roles=(conflicting,))
    with pytest.raises(pg.SchemaLintError, match=r"Conflicting pg\.Role definitions"):
        validate_schema_set([Workspace], roles=(APP_ROLE, conflicting))

    # Non-Role in roles= raises SchemaLintError
    with pytest.raises(pg.SchemaLintError, match=r"Registry roles must be pg\.Role"):
        pg.Registry(Workspace, roles=_any(("app_user",)))
    with pytest.raises(pg.SchemaLintError, match=r"Registry roles must be pg\.Role"):
        validate_schema_set([Workspace], roles=_any(("app_user",)))

    # Grant targeting unregistered table raises SchemaLintError
    bad_tbl_role = pg.Role("bad_tbl_role", grants=(pg.Grant.table(AnalyticsMetric),))
    with pytest.raises(pg.SchemaLintError, match=r"not registered in this pg\.Registry"):
        pg.Registry(Workspace, roles=(bad_tbl_role,)).freeze()

    # Grant targeting schema with no managed tables raises SchemaLintError
    bad_schema_role = pg.Role("bad_schema_role", grants=(pg.Grant.tables("analytics"),))
    with pytest.raises(pg.SchemaLintError, match=r"has no managed tables in this pg\.Registry"):
        pg.Registry(Workspace, roles=(bad_schema_role,)).freeze()

    # Policy referencing undeclared role raises SchemaLintError
    with pytest.raises(pg.SchemaLintError, match="undeclared role 'ghost_role'"):
        pg.Registry(DocumentUndeclaredRole, roles=(APP_ROLE,)).freeze()

    # Policy subquery referencing unmanaged table raises SchemaLintError (closed-world)
    with pytest.raises(pg.SchemaLintError, match=r"references unmanaged table 'workspace\.member'"):
        pg.Registry(Workspace, Document, roles=(APP_ROLE,)).freeze()

    # Policy correlated subquery on unindexed column raises SchemaLintError
    with pytest.raises(pg.SchemaLintError, match=r"add `pg\.Index\(\.\.\.\)`.*allow_seq_scan"):
        pg.Registry(Workspace, Member, DocumentUnindexedSubquery, roles=(APP_ROLE,)).freeze()

    # Policy correlated subquery on expression-only indexed column raises SchemaLintError
    with pytest.raises(pg.SchemaLintError, match=r"none of which is the leftmost column"):
        pg.Registry(Workspace, Member, DocumentExprIndexOnly, roles=(APP_ROLE,)).freeze()


@pytest.mark.parametrize(
    ("name", "cmd", "permissive", "roles", "has_using", "has_check", "subquery_count"),
    [
        pytest.param(
            "workspace_select",
            pg.enums.PolicyCmd.SELECT,
            True,
            ("app_user", "PUBLIC"),
            True,
            False,
            1,
            id="select_permissive_subquery",
        ),
        pytest.param(
            "workspace_insert",
            pg.enums.PolicyCmd.INSERT,
            True,
            ("app_user",),
            False,
            True,
            0,
            id="insert_with_check",
        ),
        pytest.param(
            "workspace_restrictive",
            pg.enums.PolicyCmd.UPDATE,
            False,
            ("app_user",),
            True,
            True,
            0,
            id="update_restrictive",
        ),
        pytest.param(
            "workspace_delete",
            pg.enums.PolicyCmd.DELETE,
            True,
            (),
            True,
            False,
            0,
            id="delete_public_default",
        ),
    ],
)
def test_resolved_policy_fields_preserve_all_attributes(
    name: str,
    cmd: pg.enums.PolicyCmd,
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
    with pytest.raises(pg.SchemaLintError, match="Duplicate policy name"):

        class TruncatedDupPolicy(pg.Table, schema="workspace"):
            truncated_dup_policy_id: pg.Col[int] = pg.pk()
            flag: pg.Col[bool] = pg.col()

            @classmethod
            def __policies__(cls) -> tuple[pg.Policy, ...]:
                return (
                    pg.Policy(f"{prefix}_one", using=cls.flag),
                    pg.Policy(f"{prefix}_two", cmd=pg.enums.PolicyCmd.SELECT, using=cls.flag),
                )

    class MergedPolBase(pg.Table, abstract=True, schema="workspace", rls=True):
        flag: pg.Col[bool] = pg.col(default=True)

        @classmethod
        def __policies__(cls) -> tuple[pg.Policy, ...]:
            return (pg.Policy("base_pol", using=cls.flag),)

    class MergedPolChild(MergedPolBase):
        merged_pol_child_id: pg.Col[int] = pg.pk()

        @classmethod
        def __policies__(cls) -> tuple[pg.Policy, ...]:
            return (pg.Policy("child_pol", cmd=pg.enums.PolicyCmd.SELECT, using=cls.flag),)

    assert [p.name for p in MergedPolChild.__pg_resolved_policies__] == ["base_pol", "child_pol"]

    with pytest.raises(pg.SchemaLintError, match="Duplicate policy name 'base_pol'"):

        class DupInheritedPolChild(MergedPolBase):
            dup_inherited_pol_child_id: pg.Col[int] = pg.pk()

            @classmethod
            def __policies__(cls) -> tuple[pg.Policy, ...]:
                return (pg.Policy("base_pol", cmd=pg.enums.PolicyCmd.SELECT, using=cls.flag),)


@pytest.mark.negative_guardrail
def test_runtime_policy_resolution_abstract_hops_and_leftmost_pk_coverage() -> None:
    """Exercise policy resolution, abstract policy inheritance, and leftmost PK index checks."""

    class BasePolicyMixin(pg.Table, abstract=True, schema="workspace", rls=True):
        tenant_id: pg.Col[int] = pg.col()

        @classmethod
        def __policies__(cls) -> tuple[pg.Policy, ...]:
            return (
                pg.Policy(
                    "base_select",
                    cmd=pg.enums.PolicyCmd.SELECT,
                    roles=(APP_ROLE,),
                    using=cls.tenant_id == CURRENT_TENANT.current(),
                ),
            )

    class MiddleNoPolicyMixin(BasePolicyMixin, abstract=True):
        active: pg.Col[bool] = pg.col(default=True)

    class RuntimePolicyTable(MiddleNoPolicyMixin):
        runtime_policy_table_id: pg.Col[int] = pg.pk()

        @classmethod
        def __policies__(cls) -> tuple[pg.Policy, ...]:
            return (
                pg.Policy(
                    "child_insert",
                    cmd=pg.enums.PolicyCmd.INSERT,
                    roles=(APP_ROLE,),
                    with_check=cls.tenant_id == CURRENT_TENANT.current(),
                ),
                pg.Policy(
                    "child_update_restrictive",
                    cmd=pg.enums.PolicyCmd.UPDATE,
                    permissive=False,
                    roles=(APP_ROLE,),
                    using=cls.active,
                    with_check=cls.active,
                ),
                pg.Policy(
                    "child_delete_subquery",
                    cmd=pg.enums.PolicyCmd.DELETE,
                    roles=(),
                    using=pg.exists(
                        pg.select(DoorEvent)
                        .columns(DoorEvent.door_event_id)
                        .where(DoorEvent.door_event_id == cls.tenant_id)
                    ),
                ),
            )

    class RuntimePolicyOptOut(MiddleNoPolicyMixin, rls=False):
        runtime_policy_opt_out_id: pg.Col[int] = pg.pk()

    assert RuntimePolicyOptOut.__pg_rls_enabled__ is False
    assert RuntimePolicyOptOut.__pg_resolved_policies__ == ()

    by_name = {p.name: p for p in RuntimePolicyTable.__pg_resolved_policies__}
    assert tuple(by_name) == (
        "base_select",
        "child_insert",
        "child_update_restrictive",
        "child_delete_subquery",
    )
    assert by_name["base_select"].cmd is pg.enums.PolicyCmd.SELECT
    assert by_name["base_select"].permissive is True
    assert by_name["base_select"].roles == ("app_user",)
    assert by_name["base_select"].using_sql is not None
    assert by_name["base_select"].using_expr is not None
    assert by_name["base_select"].with_check_sql is None
    assert by_name["base_select"].with_check_expr is None
    assert by_name["child_insert"].cmd is pg.enums.PolicyCmd.INSERT
    assert by_name["child_insert"].using_sql is None
    assert by_name["child_insert"].with_check_sql is not None
    assert by_name["child_insert"].with_check_expr is not None
    assert by_name["child_update_restrictive"].cmd is pg.enums.PolicyCmd.UPDATE
    assert by_name["child_update_restrictive"].permissive is False
    assert by_name["child_delete_subquery"].roles == ()
    assert len(by_name["child_delete_subquery"].subquery_checks) == 1

    # Filtering on DoorEvent's leftmost PK col (`door_event_id`) passes validate_schema_set.
    validate_schema_set([DoorEvent, RuntimePolicyTable], roles=(APP_ROLE,))

    # Filtering ONLY on DoorEvent's 2nd composite-PK col (`scanned_at`) MUST fail (pk_order[:1]).
    class BadSecondPkColPolicy(pg.Table, schema="workspace"):
        bad_second_pk_col_policy_id: pg.Col[int] = pg.pk()
        ts_ref: pg.Col[int] = pg.col()

        @classmethod
        def __policies__(cls) -> tuple[pg.Policy, ...]:
            return (
                pg.Policy(
                    "second_pk_scan",
                    cmd=pg.enums.PolicyCmd.SELECT,
                    roles=(APP_ROLE,),
                    using=pg.exists(
                        pg.select(DoorEvent)
                        .columns(DoorEvent.door_event_id)
                        .where(DoorEvent.scanned_at == pg.func("to_timestamp", cls.ts_ref))
                    ),
                ),
            )

    with pytest.raises(pg.SchemaLintError, match=r"none of which is the leftmost column"):
        validate_schema_set([DoorEvent, BadSecondPkColPolicy], roles=(APP_ROLE,))
