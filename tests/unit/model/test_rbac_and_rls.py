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
    assert base_role.grants == ()
    extended = base_role.grant(g_schema, g_table).grant(g_schema)
    assert base_role.grants == ()
    assert extended.grants == (g_schema, g_table)
    assert hash(extended) == hash(pgd.Role("app_reader", grants=(g_schema, g_table)))

    # Role name & grant validation errors
    with pytest.raises(TypeError, match="Role name must be a str"):
        pgd.Role(_any(42))
    for reserved in (
        "public",
        "PUBLIC",
        "pg_read_all_data",
        "_pgdm",
        "_pgdm_admin",
        "_pgdc",
        "_pgdc_admin",
    ):
        with pytest.raises(pgd.SchemaLintError):
            pgd.Role(reserved)
    with pytest.raises(pgd.SchemaLintError, match="PostgreSQL keyword"):
        pgd.Role("select")
    with pytest.raises(pgd.SchemaLintError, match="lowercase snake_case"):
        pgd.Role("AppUser")
    with pytest.raises(TypeError, match=r"pg\.Grant instances"):
        pgd.Role("app_reader", grants=_any(("not-a-grant",)))
    with pytest.raises(TypeError, match=r"pg\.Grant instances"):
        base_role.grant(_any("not-a-grant"))

    # Grant validation errors
    with pytest.raises(pgd.SchemaLintError, match="Unsupported Grant kind"):
        pgd.Grant(
            kind=_any("bogus"), schema_name="workspace", privileges=(pgd.enums.Privilege.USAGE,)
        )
    with pytest.raises(pgd.SchemaLintError, match="non-empty table_name"):
        pgd.Grant(kind="table", schema_name="workspace", privileges=(pgd.enums.Privilege.SELECT,))
    with pytest.raises(pgd.SchemaLintError, match="cannot specify `table_name=`"):
        pgd.Grant(
            kind="schema",
            schema_name="workspace",
            table_name="workspace",
            privileges=(pgd.enums.Privilege.USAGE,),
        )
    with pytest.raises(TypeError, match="Grant schema must be a str"):
        pgd.Grant.schema(_any(123))
    with pytest.raises(pgd.SchemaLintError, match="'_pgdm' is reserved"):
        pgd.Grant.schema("_pgdm")
    with pytest.raises(pgd.SchemaLintError, match="'_pgdc' is reserved"):
        pgd.Grant.schema("_pgdc")
    with pytest.raises(pgd.SchemaLintError, match="'pg_' prefix"):
        pgd.Grant.schema("pg_catalog")
    with pytest.raises(TypeError, match="not str"):
        pgd.Grant.schema("workspace", privileges=_any("USAGE"))
    with pytest.raises(TypeError, match="Privilege enum member"):
        pgd.Grant.schema("workspace", privileges=_any(("USAGE",)))
    with pytest.raises(pgd.SchemaLintError, match="Invalid table privilege"):
        pgd.Grant.table(Workspace, privileges=(pgd.enums.Privilege.USAGE,))
    with pytest.raises(pgd.SchemaLintError, match="Invalid schema privilege"):
        pgd.Grant.schema("workspace", privileges=(pgd.enums.Privilege.DELETE,))
    with pytest.raises(pgd.SchemaLintError, match="Invalid sequences privilege"):
        pgd.Grant.sequences("workspace", privileges=(pgd.enums.Privilege.DELETE,))
    with pytest.raises(pgd.SchemaLintError, match="requires at least one Privilege"):
        pgd.Grant.tables("workspace", privileges=())

    # Grant.table rejections
    for bad_tbl in ("workspace", int, pgd.Table, pgd.TypeTable):
        with pytest.raises(pgd.SchemaLintError, match=r"concrete pg\.Table or pg\.TypeTable"):
            pgd.Grant.table(_any(bad_tbl))
    with pytest.raises(pgd.SchemaLintError, match="abstract table"):
        pgd.Grant.table(SecurityDeskLog)
    with pytest.raises(pgd.SchemaLintError, match="temporary table"):
        pgd.Grant.table(StageGuestFeed)
    with pytest.raises(pgd.SchemaLintError, match="read_only=True"):
        pgd.Grant.table(DoorEventDefault)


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
    with pytest.raises(TypeError, match="Policy name must be a str"):
        pgd.Policy(_any(123), using=Document.is_public)
    with pytest.raises(pgd.SchemaLintError, match="lowercase snake_case"):
        pgd.Policy("BadPolicy", using=Document.is_public)
    with pytest.raises(TypeError, match="PolicyCmd enum member"):
        pgd.Policy("good_name", cmd=_any("SELECT"), using=Document.is_public)
    with pytest.raises(TypeError, match=r"permissive=.*must be a bool"):
        pgd.Policy("good_name", permissive=_any("yes"), using=Document.is_public)
    with pytest.raises(TypeError, match="sequence of Role or str"):
        pgd.Policy("good_name", roles=_any("app_user"), using=Document.is_public)
    with pytest.raises(TypeError, match="sequence of Role or str"):
        pgd.Policy("good_name", roles=_any(APP_ROLE), using=Document.is_public)
    with pytest.raises(TypeError, match="entries must be Role or str"):
        pgd.Policy("good_name", roles=_any((123,)), using=Document.is_public)
    with pytest.raises(pgd.SchemaLintError, match="'pg_' prefix"):
        pgd.Policy("good_name", roles=("pg_read_all_data",), using=Document.is_public)
    with pytest.raises(TypeError, match=r"boolean pg\.Expr\[bool\] or pg\.Col\[bool\]"):
        pgd.Policy("good_name", using=_any(Document.document_id))
    with pytest.raises(TypeError, match=r"typed pg\.Expr\[bool\]"):
        pgd.Policy("good_name", using=_any("is_public = true"))
    with pytest.raises(pgd.SchemaLintError, match="param"):
        pgd.Policy("good_name", using=Document.workspace_id == pgd.param("wid", int))
    with pytest.raises(pgd.SchemaLintError, match="INSERT forbids `using`"):
        pgd.Policy("good_name", cmd=pgd.enums.PolicyCmd.INSERT, using=Document.is_public)
    with pytest.raises(pgd.SchemaLintError, match="SELECT forbids `with_check`"):
        pgd.Policy(
            "good_name",
            cmd=pgd.enums.PolicyCmd.SELECT,
            using=Document.is_public,
            with_check=Document.is_public,
        )
    with pytest.raises(pgd.SchemaLintError, match="DELETE forbids `with_check`"):
        pgd.Policy(
            "good_name",
            cmd=pgd.enums.PolicyCmd.DELETE,
            using=Document.is_public,
            with_check=Document.is_public,
        )
    with pytest.raises(pgd.SchemaLintError, match="requires at least one"):
        pgd.Policy("good_name")

    # Table-level RLS negative rules
    with pytest.raises(TypeError, match="`rls=` must be a bool"):

        class BadRlsType(pgd.Table, schema="workspace", rls="yes"):
            bad_rls_type_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(TypeError, match="`force_rls=` must be a bool"):

        class BadForceType(pgd.Table, schema="workspace", rls=True, force_rls="yes"):
            bad_force_type_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(pgd.SchemaLintError, match="`force_rls=True` requires `rls=True`"):

        class BadAbstractForce(pgd.Table, abstract=True, schema="workspace", force_rls=True):
            code: pgd.Col[str] = pgd.col()

    with pytest.raises(pgd.SchemaLintError, match="`force_rls=True` requires `rls=True`"):

        class BadConcreteForce(pgd.Table, schema="workspace", force_rls=True):
            bad_concrete_force_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(pgd.SchemaLintError, match="cannot set `rls=False`"):

        class BadPolicyRlsFalse(pgd.Table, schema="workspace", rls=False):
            bad_policy_rls_false_id: pgd.Col[int] = pgd.pk()
            flag: pgd.Col[bool] = pgd.col()

            @classmethod
            def __policies__(cls) -> tuple[pgd.Policy, ...]:
                return (pgd.Policy("p_read", using=cls.flag),)

    with pytest.raises(pgd.SchemaLintError, match=r"resolved 0 pg\.Policy entries"):

        class BadRlsNoPolicies(pgd.Table, schema="workspace", rls=True):
            bad_rls_no_policies_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(pgd.SchemaLintError, match="__policies__"):

        class BadPolicyInConstraints(pgd.Table, schema="workspace"):
            bad_policy_in_constraints_id: pgd.Col[int] = pgd.pk()
            flag: pgd.Col[bool] = pgd.col()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (_any(pgd.Policy("p_wrong_hook", using=cls.flag)),)

    with pytest.raises(pgd.SchemaLintError, match="Duplicate policy name"):

        class BadDupPolicy(pgd.Table, schema="workspace"):
            bad_dup_policy_id: pgd.Col[int] = pgd.pk()
            flag: pgd.Col[bool] = pgd.col()

            @classmethod
            def __policies__(cls) -> tuple[pgd.Policy, ...]:
                return (
                    pgd.Policy("same_pol", using=cls.flag),
                    pgd.Policy("same_pol", cmd=pgd.enums.PolicyCmd.SELECT, using=cls.flag),
                )

    with pytest.raises(pgd.SchemaLintError, match="cannot be assigned as a class attribute"):

        class BadBarePolicy(pgd.Table, schema="workspace"):
            bad_bare_policy_id: pgd.Col[int] = pgd.pk()
            flag: pgd.Col[bool] = pgd.col()
            p = pgd.Policy("bare_pol", using=Document.is_public)

    with pytest.raises(pgd.SchemaLintError, match="temp tables cannot enable RLS"):

        class BadTempRls(pgd.Table, temp=pgd.enums.OnCommit.DROP, rls=True):
            val: pgd.Col[str] = pgd.col()

    with pytest.raises(pgd.SchemaLintError, match="read_only=True tables cannot enable RLS"):

        class BadReadOnlyRls(pgd.Table, schema="workspace", read_only=True, rls=True):
            val: pgd.Col[str] = pgd.col()

    with pytest.raises(pgd.SchemaLintError, match=r"STI variant .* cannot enable RLS"):

        class BadStiRls(ItemBase, variant=ItemKindType.PRIMARY, rls=True):
            extra_note: pgd.Col[str] = pgd.col()

    # Abstract __policies__ inheritance, opt-out, __checks__ rejection, non-Policy/non-classmethod
    assert InheritedPolicyChild.__pg_rls_enabled__ is True
    assert len(InheritedPolicyChild.__pg_resolved_policies__) == 1
    assert InheritedPolicyChild.__pg_resolved_policies__[0].name == "base_tenant_iso"
    assert InheritedPolicyOptOut.__pg_rls_enabled__ is False
    assert InheritedPolicyOptOut.__pg_resolved_policies__ == ()
    assert pgd.Table.__policies__() == ()
    assert SpeciesType.__policies__() == ()

    with pytest.raises(pgd.SchemaLintError, match="__checks__"):

        class BadChecksAttr(pgd.Table, schema="workspace"):
            bad_checks_attr_id: pgd.Col[int] = pgd.pk()
            __checks__ = ()

    with pytest.raises(TypeError, match=r"__policies__\(\) items must be pg\.Policy"):

        class BadPolicyReturnVal(pgd.Table, schema="workspace"):
            bad_policy_return_val_id: pgd.Col[int] = pgd.pk()

            @classmethod
            def __policies__(cls) -> Any:
                return ("not-a-policy",)

    with pytest.raises(pgd.SchemaLintError, match="must be declared as a `@classmethod`"):

        class BadAbsPolChild(BadAbstractPolicyBase):
            bad_abs_pol_child_id: pgd.Col[int] = pgd.pk()

    _ = CURRENT_TENANT


def test_registry_roles_merging_and_rbac_schema_linting() -> None:
    reg_a = pgd.Registry(Workspace, Member, Document, roles=(APP_ROLE,))
    reg_b = pgd.Registry(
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
    extra_role = pgd.Role("app_writer", grants=(pgd.Grant.table(Document),))
    reg_extra = pgd.Registry(Workspace, Member, Document).register(roles=(APP_ROLE, extra_role))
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

    # Conflicting Role definitions with the same name raise SchemaLintError
    conflicting = pgd.Role("app_user", grants=(pgd.Grant.schema("workspace"),))
    with pytest.raises(pgd.SchemaLintError, match=r"Conflicting pg\.Role definitions"):
        _ = reg_a | pgd.Registry(Workspace, roles=(conflicting,))
    with pytest.raises(pgd.SchemaLintError, match=r"Conflicting pg\.Role definitions"):
        validate_schema_set([Workspace], roles=(APP_ROLE, conflicting))

    # Non-Role in roles= raises SchemaLintError
    with pytest.raises(pgd.SchemaLintError, match=r"Registry roles must be pg\.Role"):
        pgd.Registry(Workspace, roles=_any(("app_user",)))
    with pytest.raises(pgd.SchemaLintError, match=r"Registry roles must be pg\.Role"):
        validate_schema_set([Workspace], roles=_any(("app_user",)))

    # Grant targeting unregistered table raises SchemaLintError
    bad_tbl_role = pgd.Role("bad_tbl_role", grants=(pgd.Grant.table(AnalyticsMetric),))
    with pytest.raises(pgd.SchemaLintError, match=r"not registered in this pg\.Registry"):
        pgd.Registry(Workspace, roles=(bad_tbl_role,)).freeze()

    # Grant targeting schema with no managed tables raises SchemaLintError
    bad_schema_role = pgd.Role("bad_schema_role", grants=(pgd.Grant.tables("analytics"),))
    with pytest.raises(pgd.SchemaLintError, match=r"has no managed tables in this pg\.Registry"):
        pgd.Registry(Workspace, roles=(bad_schema_role,)).freeze()

    # Policy referencing undeclared role raises SchemaLintError
    with pytest.raises(pgd.SchemaLintError, match="undeclared role 'ghost_role'"):
        pgd.Registry(DocumentUndeclaredRole, roles=(APP_ROLE,)).freeze()

    # Policy subquery referencing unmanaged table raises SchemaLintError (closed-world)
    with pytest.raises(
        pgd.SchemaLintError, match=r"references unmanaged table 'workspace\.member'"
    ):
        pgd.Registry(Workspace, Document, roles=(APP_ROLE,)).freeze()

    # Policy correlated subquery on unindexed column raises SchemaLintError
    with pytest.raises(pgd.SchemaLintError, match=r"add `pg\.Index\(\.\.\.\)`.*allow_seq_scan"):
        pgd.Registry(Workspace, Member, DocumentUnindexedSubquery, roles=(APP_ROLE,)).freeze()

    # Policy correlated subquery on expression-only indexed column raises SchemaLintError
    with pytest.raises(pgd.SchemaLintError, match=r"none of which is the leftmost column"):
        pgd.Registry(Workspace, Member, DocumentExprIndexOnly, roles=(APP_ROLE,)).freeze()


@pytest.mark.parametrize(
    ("name", "cmd", "permissive", "roles", "has_using", "has_check", "subquery_count"),
    [
        pytest.param(
            "workspace_select",
            pgd.enums.PolicyCmd.SELECT,
            True,
            ("app_user", "PUBLIC"),
            True,
            False,
            1,
            id="select_permissive_subquery",
        ),
        pytest.param(
            "workspace_insert",
            pgd.enums.PolicyCmd.INSERT,
            True,
            ("app_user",),
            False,
            True,
            0,
            id="insert_with_check",
        ),
        pytest.param(
            "workspace_restrictive",
            pgd.enums.PolicyCmd.UPDATE,
            False,
            ("app_user",),
            True,
            True,
            0,
            id="update_restrictive",
        ),
        pytest.param(
            "workspace_delete",
            pgd.enums.PolicyCmd.DELETE,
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
    with pytest.raises(pgd.SchemaLintError, match="Duplicate policy name"):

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

    with pytest.raises(pgd.SchemaLintError, match="Duplicate policy name 'base_pol'"):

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

    with pytest.raises(pgd.SchemaLintError, match=r"none of which is the leftmost column"):
        validate_schema_set([DoorEvent, BadSecondPkColPolicy], roles=(APP_ROLE,))
