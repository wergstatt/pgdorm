"""Reusable declarative RBAC and RLS model fixtures for unit and typing tests."""

from datetime import date

import pgdorm as pgd
from pgdorm.model import FkOptions

CURRENT_TENANT = pgd.setting("app.tenant_id", int)
CURRENT_USER = pgd.setting("app.user_id", int)

APP_ROLE = pgd.Role("app_user")
AUDITOR_ROLE = pgd.Role("app_auditor")
APP_ROLE_GRANTS: tuple[pgd.Grant, ...] = (pgd.Grant.tables("workspace"),)
AUDITOR_ROLE_GRANTS: tuple[pgd.Grant, ...] = (
    pgd.Grant.schema("workspace", include_sequences=False),
)


class AppendOnlyAuditEntry(pgd.Table, schema="workspace", append_only=True):
    append_only_audit_entry_id: pgd.Col[int] = pgd.pk()
    event_code: pgd.Col[str] = pgd.col(unique=True)
    payload: pgd.Col[str] = pgd.col()


class TenantRlsBase(pgd.Table, abstract=True, schema="workspace", rls=True):
    tenant_id: pgd.Col[int] = pgd.col(index=True)


class RelaxedRlsBase(pgd.Table, abstract=True, schema="workspace", rls=True, force_rls=False):
    tenant_id: pgd.Col[int] = pgd.col(index=True)


class Workspace(pgd.Table, schema="workspace", rls=True):
    workspace_id: pgd.Col[int] = pgd.pk()
    slug: pgd.Col[str] = pgd.col(unique=True)

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "workspace_tenant_access",
                using=cls.workspace_id == CURRENT_TENANT.current(),
            ),
        )


class WorkspaceUnforced(pgd.Table, schema="workspace", rls=True, force_rls=False):
    workspace_unforced_id: pgd.Col[int] = pgd.pk()
    slug: pgd.Col[str] = pgd.col()

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "workspace_unforced_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                using=pgd.lit(True),
            ),
        )


class WorkspaceInherited(TenantRlsBase):
    workspace_inherited_id: pgd.Col[int] = pgd.pk()
    label: pgd.Col[str] = pgd.col()

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "workspace_inherited_tenant",
                using=cls.tenant_id == CURRENT_TENANT.current(),
            ),
        )


class WorkspaceInheritedUnforced(RelaxedRlsBase):
    workspace_inherited_unforced_id: pgd.Col[int] = pgd.pk()
    label: pgd.Col[str] = pgd.col()

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "workspace_inherited_unforced_tenant",
                using=cls.tenant_id == CURRENT_TENANT.current(),
            ),
        )


class WorkspaceOptOut(TenantRlsBase, rls=False):
    workspace_opt_out_id: pgd.Col[int] = pgd.pk()
    label: pgd.Col[str] = pgd.col()


class Member(pgd.Table, schema="workspace"):
    member_id: pgd.Col[int] = pgd.pk()
    workspace_id: pgd.Col[int] = pgd.fk(Workspace, on_delete=pgd.enums.OnDelete.CASCADE)
    user_handle: pgd.Col[str] = pgd.col(unique=True)
    badge_code: pgd.Col[str] = pgd.col()
    role_tag: pgd.Col[str] = pgd.col()
    email_lower: pgd.Col[str] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Unique(cls.role_tag, cls.badge_code),
            pgd.Index(pgd.func("lower", cls.email_lower)),
        )


class MembershipWindow(pgd.Table, schema="workspace"):
    membership_window_id: pgd.Col[int] = pgd.pk()
    workspace_id: pgd.Col[int] = pgd.fk(
        Workspace, on_delete=pgd.enums.OnDelete.CASCADE, options=FkOptions(auto_index=False)
    )
    valid_during: pgd.Col[pgd.types.Range[date]] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.TemporalUnique(cls.workspace_id, cls.valid_during),)


class Document(pgd.Table, schema="workspace"):
    document_id: pgd.Col[int] = pgd.pk()
    workspace_id: pgd.Col[int] = pgd.fk(Workspace, on_delete=pgd.enums.OnDelete.CASCADE)
    is_public: pgd.Col[bool] = pgd.col(default=False)
    title: pgd.Col[str] = pgd.col()

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "workspace_select",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE, "PUBLIC", "app_user"),
                using=cls.is_public
                | pgd.exists(
                    pgd.select(Member)
                    .columns(Member.member_id)
                    .where(
                        (Member.workspace_id == cls.workspace_id) & (Member.user_handle == "alice")
                    )
                ),
            ),
            pgd.Policy(
                "workspace_insert",
                cmd=pgd.enums.PolicyCmd.INSERT,
                roles=(APP_ROLE,),
                with_check=cls.workspace_id == CURRENT_TENANT.current(),
            ),
            pgd.Policy(
                "workspace_restrictive",
                cmd=pgd.enums.PolicyCmd.UPDATE,
                permissive=False,
                roles=(APP_ROLE,),
                using=cls.is_public,
                with_check=cls.is_public,
            ),
            pgd.Policy(
                "workspace_delete",
                cmd=pgd.enums.PolicyCmd.DELETE,
                roles=(),
                using=cls.workspace_id == CURRENT_TENANT.current(),
            ),
        )


class DocumentUnforced(pgd.Table, schema="workspace", force_rls=False):
    document_unforced_id: pgd.Col[int] = pgd.pk()
    is_public: pgd.Col[bool] = pgd.col(default=False)

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (pgd.Policy("public_read", cmd=pgd.enums.PolicyCmd.SELECT, using=cls.is_public),)


class DocumentTemporalAccess(pgd.Table, schema="workspace"):
    document_temporal_access_id: pgd.Col[int] = pgd.pk()
    workspace_id: pgd.Col[int] = pgd.fk(Workspace, on_delete=pgd.enums.OnDelete.CASCADE)

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "temporal_member_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pgd.exists(
                    pgd.select(MembershipWindow)
                    .columns(MembershipWindow.membership_window_id)
                    .where(MembershipWindow.workspace_id == cls.workspace_id)
                ),
            ),
        )


class DocumentCompositeUniqueAccess(pgd.Table, schema="workspace"):
    document_composite_unique_access_id: pgd.Col[int] = pgd.pk()
    tag_name: pgd.Col[str] = pgd.col()

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "unique_role_tag_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pgd.exists(
                    pgd.select(Member)
                    .columns(Member.member_id)
                    .where(Member.role_tag == cls.tag_name)
                ),
            ),
        )


class DocumentSeqScanOptOut(pgd.Table, schema="workspace"):
    document_seq_scan_opt_out_id: pgd.Col[int] = pgd.pk()
    badge_code: pgd.Col[str] = pgd.col()

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "badge_lookup_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pgd.exists(
                    pgd.select(Member)
                    .columns(Member.member_id)
                    .where(Member.badge_code == cls.badge_code)
                    .allow_seq_scan(reason="small member directory")
                ),
            ),
        )


class DocumentJoinedSubqueryOptOut(pgd.Table, schema="workspace"):
    document_joined_subquery_opt_out_id: pgd.Col[int] = pgd.pk()
    badge_code: pgd.Col[str] = pgd.col()

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "joined_lookup_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pgd.exists(
                    pgd.select(Member)
                    .columns(Member.member_id)
                    .join(Workspace)
                    .where(Member.badge_code == cls.badge_code)
                    .allow_seq_scan(reason="bounded joined lookup")
                ),
            ),
        )


class DocumentNestedSubqueryOptOut(pgd.Table, schema="workspace"):
    document_nested_subquery_opt_out_id: pgd.Col[int] = pgd.pk()
    badge_code: pgd.Col[str] = pgd.col()

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        inner = (
            pgd.select(Member)
            .columns(Member.member_id)
            .where(Member.badge_code == cls.badge_code)
            .allow_seq_scan(reason="nested lookup")
        )
        outer = (
            pgd.select(Workspace)
            .columns(Workspace.workspace_id)
            .where(pgd.exists(inner))
            .group_by(Workspace.workspace_id)
            .having(pgd.fn.count() >= 1)
            .allow_seq_scan(reason="nested outer lookup")
        )
        return (
            pgd.Policy(
                "nested_lookup_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pgd.exists(outer),
            ),
        )


class DocumentUnindexedSubquery(pgd.Table, schema="workspace"):
    document_unindexed_subquery_id: pgd.Col[int] = pgd.pk()
    badge_code: pgd.Col[str] = pgd.col()

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "unindexed_badge_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pgd.exists(
                    pgd.select(Member)
                    .columns(Member.member_id)
                    .where(Member.badge_code == cls.badge_code)
                ),
            ),
        )


class DocumentExprIndexOnly(pgd.Table, schema="workspace"):
    document_expr_index_only_id: pgd.Col[int] = pgd.pk()
    email: pgd.Col[str] = pgd.col()

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "expr_index_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pgd.exists(
                    pgd.select(Member)
                    .columns(Member.member_id)
                    .where(Member.email_lower == cls.email)
                ),
            ),
        )


class DocumentUncorrelatedSubquery(pgd.Table, schema="workspace"):
    document_uncorrelated_subquery_id: pgd.Col[int] = pgd.pk()
    badge_code: pgd.Col[str] = pgd.col()

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "uncorrelated_badge_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pgd.in_subquery(
                    cls.badge_code,
                    pgd.select(Member)
                    .columns(Member.badge_code)
                    .where(Member.badge_code == "gold"),
                ),
            ),
        )


class DocumentUndeclaredRole(pgd.Table, schema="workspace"):
    document_undeclared_role_id: pgd.Col[int] = pgd.pk()
    is_public: pgd.Col[bool] = pgd.col(default=False)

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "ghost_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=("ghost_role",),
                using=cls.is_public,
            ),
        )


class AnalyticsMetric(pgd.Table, schema="analytics"):
    analytics_metric_id: pgd.Col[int] = pgd.pk()
    label: pgd.Col[str] = pgd.col()


class ItemKindType(pgd.TypeTable, schema="workspace"):
    PRIMARY = 1


class ItemBase(pgd.Table, schema="workspace"):
    item_base_id: pgd.Col[int] = pgd.pk()
    item_kind_type_id: pgd.Col[ItemKindType] = pgd.discriminator(ItemKindType)


class DocumentNote(pgd.Table, schema="workspace"):
    document_note_id: pgd.Col[int] = pgd.pk()
    document_id: pgd.Col[int] = pgd.fk(Document, on_delete=pgd.enums.OnDelete.CASCADE)
    body: pgd.Col[str]

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "note_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pgd.policy_of(Document, cmd=pgd.enums.PolicyCmd.SELECT),
            ),
            pgd.Policy(
                "note_insert",
                cmd=pgd.enums.PolicyCmd.INSERT,
                roles=(APP_ROLE,),
                with_check=pgd.policy_of(Document, cmd=pgd.enums.PolicyCmd.INSERT),
            ),
            pgd.Policy(
                "note_delete",
                cmd=pgd.enums.PolicyCmd.DELETE,
                roles=(APP_ROLE,),
                using=pgd.policy_of(Document, cmd=pgd.enums.PolicyCmd.DELETE),
            ),
        )


class DocumentNoteReply(pgd.Table, schema="workspace"):
    document_note_reply_id: pgd.Col[int] = pgd.pk()
    document_note_id: pgd.Col[int] = pgd.fk(DocumentNote, on_delete=pgd.enums.OnDelete.CASCADE)
    text: pgd.Col[str]

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "reply_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pgd.policy_of(DocumentNote, cmd=pgd.enums.PolicyCmd.SELECT),
            ),
        )


class DualDocLink(pgd.Table, schema="workspace"):
    dual_doc_link_id: pgd.Col[int] = pgd.pk()
    primary_document_id: pgd.Col[int] = pgd.fk(Document, on_delete=pgd.enums.OnDelete.CASCADE)
    secondary_document_id: pgd.Col[int] = pgd.fk(Document, on_delete=pgd.enums.OnDelete.CASCADE)

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "link_read",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pgd.policy_of(
                    Document, cmd=pgd.enums.PolicyCmd.SELECT, via=cls.primary_document_id
                ),
            ),
        )


class RestrictiveDoc(pgd.Table, schema="workspace"):
    restrictive_doc_id: pgd.Col[int] = pgd.pk()
    is_public: pgd.Col[bool] = pgd.col(default=False)
    is_active: pgd.Col[bool] = pgd.col(default=True)
    badge_code: pgd.Col[str] = pgd.col(default="open")

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy("perm_a", cmd=pgd.enums.PolicyCmd.SELECT, using=cls.is_public),
            pgd.Policy(
                "perm_b",
                cmd=pgd.enums.PolicyCmd.SELECT,
                using=pgd.exists(
                    pgd.select(Member)
                    .columns(Member.member_id)
                    .where(Member.badge_code == cls.badge_code)
                    .allow_seq_scan(reason="tiny badge catalog")
                ),
            ),
            pgd.Policy(
                "restr_active",
                cmd=pgd.enums.PolicyCmd.SELECT,
                permissive=False,
                using=cls.is_active,
            ),
            pgd.Policy(
                "all_open",
                cmd=pgd.enums.PolicyCmd.ALL,
                using=cls.is_active,
            ),
            pgd.Policy(
                "all_check_only",
                cmd=pgd.enums.PolicyCmd.ALL,
                with_check=cls.is_active,
            ),
            pgd.Policy(
                "upd_check_only",
                cmd=pgd.enums.PolicyCmd.UPDATE,
                with_check=cls.is_active,
            ),
            pgd.Policy(
                "upd_both",
                cmd=pgd.enums.PolicyCmd.UPDATE,
                using=cls.is_public,
                with_check=cls.is_active,
            ),
        )


class RestrictiveDocChild(pgd.Table, schema="workspace"):
    restrictive_doc_child_id: pgd.Col[int] = pgd.pk()
    restrictive_doc_id: pgd.Col[int] = pgd.fk(RestrictiveDoc, on_delete=pgd.enums.OnDelete.CASCADE)

    @classmethod
    def __policies__(cls) -> tuple[pgd.Policy, ...]:
        return (
            pgd.Policy(
                "child_sel",
                cmd=pgd.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pgd.policy_of(RestrictiveDoc, cmd=pgd.enums.PolicyCmd.SELECT),
            ),
            pgd.Policy(
                "child_ins",
                cmd=pgd.enums.PolicyCmd.INSERT,
                roles=(APP_ROLE,),
                with_check=pgd.policy_of(RestrictiveDoc, cmd=pgd.enums.PolicyCmd.INSERT),
            ),
            pgd.Policy(
                "child_all",
                cmd=pgd.enums.PolicyCmd.ALL,
                using=pgd.policy_of(RestrictiveDoc, cmd=pgd.enums.PolicyCmd.ALL),
                with_check=pgd.policy_of(RestrictiveDoc, cmd=pgd.enums.PolicyCmd.UPDATE),
            ),
        )
