"""Reusable declarative RBAC and RLS model fixtures for unit and typing tests."""

from datetime import date

import pgdorm as pg
from pgdorm.model import FkOptions

CURRENT_TENANT = pg.setting("app.tenant_id", int)
CURRENT_USER = pg.setting("app.user_id", int)

APP_ROLE = pg.Role("app_user").grant(pg.Grant.tables("workspace"))
AUDITOR_ROLE = pg.Role(
    "app_auditor",
    grants=(pg.Grant.schema("workspace", include_sequences=False),),
)


class TenantRlsBase(pg.Table, abstract=True, schema="workspace", rls=True):
    tenant_id: pg.Col[int] = pg.col(index=True)


class RelaxedRlsBase(pg.Table, abstract=True, schema="workspace", rls=True, force_rls=False):
    tenant_id: pg.Col[int] = pg.col(index=True)


class Workspace(pg.Table, schema="workspace", rls=True):
    workspace_id: pg.Col[int] = pg.pk()
    slug: pg.Col[str] = pg.col(unique=True)

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "workspace_tenant_access",
                using=cls.workspace_id == CURRENT_TENANT.current(),
            ),
        )


class WorkspaceUnforced(pg.Table, schema="workspace", rls=True, force_rls=False):
    workspace_unforced_id: pg.Col[int] = pg.pk()
    slug: pg.Col[str] = pg.col()

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "workspace_unforced_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                using=pg.lit(True),
            ),
        )


class WorkspaceInherited(TenantRlsBase):
    workspace_inherited_id: pg.Col[int] = pg.pk()
    label: pg.Col[str] = pg.col()

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "workspace_inherited_tenant",
                using=cls.tenant_id == CURRENT_TENANT.current(),
            ),
        )


class WorkspaceInheritedUnforced(RelaxedRlsBase):
    workspace_inherited_unforced_id: pg.Col[int] = pg.pk()
    label: pg.Col[str] = pg.col()

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "workspace_inherited_unforced_tenant",
                using=cls.tenant_id == CURRENT_TENANT.current(),
            ),
        )


class WorkspaceOptOut(TenantRlsBase, rls=False):
    workspace_opt_out_id: pg.Col[int] = pg.pk()
    label: pg.Col[str] = pg.col()


class Member(pg.Table, schema="workspace"):
    member_id: pg.Col[int] = pg.pk()
    workspace_id: pg.Col[int] = pg.fk(Workspace, on_delete=pg.enums.OnDelete.CASCADE)
    user_handle: pg.Col[str] = pg.col(unique=True)
    badge_code: pg.Col[str] = pg.col()
    role_tag: pg.Col[str] = pg.col()
    email_lower: pg.Col[str] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Unique(cls.role_tag, cls.badge_code),
            pg.Index(pg.func("lower", cls.email_lower)),
        )


class MembershipWindow(pg.Table, schema="workspace"):
    membership_window_id: pg.Col[int] = pg.pk()
    workspace_id: pg.Col[int] = pg.fk(
        Workspace, on_delete=pg.enums.OnDelete.CASCADE, options=FkOptions(auto_index=False)
    )
    valid_during: pg.Col[pg.Range[date]] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalUnique(cls.workspace_id, cls.valid_during),)


class Document(pg.Table, schema="workspace"):
    document_id: pg.Col[int] = pg.pk()
    workspace_id: pg.Col[int] = pg.fk(Workspace, on_delete=pg.enums.OnDelete.CASCADE)
    is_public: pg.Col[bool] = pg.col(default=False)
    title: pg.Col[str] = pg.col()

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "workspace_select",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE, "PUBLIC", "app_user"),
                using=cls.is_public
                | pg.exists(
                    pg.select(Member)
                    .columns(Member.member_id)
                    .where(
                        (Member.workspace_id == cls.workspace_id) & (Member.user_handle == "alice")
                    )
                ),
            ),
            pg.Policy(
                "workspace_insert",
                cmd=pg.enums.PolicyCmd.INSERT,
                roles=(APP_ROLE,),
                with_check=cls.workspace_id == CURRENT_TENANT.current(),
            ),
            pg.Policy(
                "workspace_restrictive",
                cmd=pg.enums.PolicyCmd.UPDATE,
                permissive=False,
                roles=(APP_ROLE,),
                using=cls.is_public,
                with_check=cls.is_public,
            ),
            pg.Policy(
                "workspace_delete",
                cmd=pg.enums.PolicyCmd.DELETE,
                roles=(),
                using=cls.workspace_id == CURRENT_TENANT.current(),
            ),
        )


class DocumentUnforced(pg.Table, schema="workspace", force_rls=False):
    document_unforced_id: pg.Col[int] = pg.pk()
    is_public: pg.Col[bool] = pg.col(default=False)

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (pg.Policy("public_read", cmd=pg.enums.PolicyCmd.SELECT, using=cls.is_public),)


class DocumentTemporalAccess(pg.Table, schema="workspace"):
    document_temporal_access_id: pg.Col[int] = pg.pk()
    workspace_id: pg.Col[int] = pg.fk(Workspace, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "temporal_member_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pg.exists(
                    pg.select(MembershipWindow)
                    .columns(MembershipWindow.membership_window_id)
                    .where(MembershipWindow.workspace_id == cls.workspace_id)
                ),
            ),
        )


class DocumentCompositeUniqueAccess(pg.Table, schema="workspace"):
    document_composite_unique_access_id: pg.Col[int] = pg.pk()
    tag_name: pg.Col[str] = pg.col()

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "unique_role_tag_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pg.exists(
                    pg.select(Member)
                    .columns(Member.member_id)
                    .where(Member.role_tag == cls.tag_name)
                ),
            ),
        )


class DocumentSeqScanOptOut(pg.Table, schema="workspace"):
    document_seq_scan_opt_out_id: pg.Col[int] = pg.pk()
    badge_code: pg.Col[str] = pg.col()

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "badge_lookup_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pg.exists(
                    pg.select(Member)
                    .columns(Member.member_id)
                    .where(Member.badge_code == cls.badge_code)
                    .allow_seq_scan(reason="small member directory")
                ),
            ),
        )


class DocumentJoinedSubqueryOptOut(pg.Table, schema="workspace"):
    document_joined_subquery_opt_out_id: pg.Col[int] = pg.pk()
    badge_code: pg.Col[str] = pg.col()

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "joined_lookup_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pg.exists(
                    pg.select(Member)
                    .columns(Member.member_id)
                    .join(Workspace)
                    .where(Member.badge_code == cls.badge_code)
                    .allow_seq_scan(reason="bounded joined lookup")
                ),
            ),
        )


class DocumentNestedSubqueryOptOut(pg.Table, schema="workspace"):
    document_nested_subquery_opt_out_id: pg.Col[int] = pg.pk()
    badge_code: pg.Col[str] = pg.col()

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        inner = (
            pg.select(Member)
            .columns(Member.member_id)
            .where(Member.badge_code == cls.badge_code)
            .allow_seq_scan(reason="nested lookup")
        )
        outer = (
            pg.select(Workspace)
            .columns(Workspace.workspace_id)
            .where(pg.exists(inner))
            .group_by(Workspace.workspace_id)
            .having(pg.count() >= 1)
            .allow_seq_scan(reason="nested outer lookup")
        )
        return (
            pg.Policy(
                "nested_lookup_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pg.exists(outer),
            ),
        )


class DocumentUnindexedSubquery(pg.Table, schema="workspace"):
    document_unindexed_subquery_id: pg.Col[int] = pg.pk()
    badge_code: pg.Col[str] = pg.col()

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "unindexed_badge_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pg.exists(
                    pg.select(Member)
                    .columns(Member.member_id)
                    .where(Member.badge_code == cls.badge_code)
                ),
            ),
        )


class DocumentExprIndexOnly(pg.Table, schema="workspace"):
    document_expr_index_only_id: pg.Col[int] = pg.pk()
    email: pg.Col[str] = pg.col()

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "expr_index_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pg.exists(
                    pg.select(Member)
                    .columns(Member.member_id)
                    .where(Member.email_lower == cls.email)
                ),
            ),
        )


class DocumentUncorrelatedSubquery(pg.Table, schema="workspace"):
    document_uncorrelated_subquery_id: pg.Col[int] = pg.pk()
    badge_code: pg.Col[str] = pg.col()

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "uncorrelated_badge_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pg.in_subquery(
                    cls.badge_code,
                    pg.select(Member).columns(Member.badge_code).where(Member.badge_code == "gold"),
                ),
            ),
        )


class DocumentUndeclaredRole(pg.Table, schema="workspace"):
    document_undeclared_role_id: pg.Col[int] = pg.pk()
    is_public: pg.Col[bool] = pg.col(default=False)

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "ghost_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=("ghost_role",),
                using=cls.is_public,
            ),
        )


class AnalyticsMetric(pg.Table, schema="analytics"):
    analytics_metric_id: pg.Col[int] = pg.pk()
    label: pg.Col[str] = pg.col()


class ItemKindType(pg.TypeTable, schema="workspace"):
    PRIMARY = 1


class ItemBase(pg.Table, schema="workspace"):
    item_base_id: pg.Col[int] = pg.pk()
    item_kind_type_id: pg.Col[ItemKindType] = pg.discriminator(ItemKindType)


class DocumentNote(pg.Table, schema="workspace"):
    document_note_id: pg.Col[int] = pg.pk()
    document_id: pg.Col[int] = pg.fk(Document, on_delete=pg.enums.OnDelete.CASCADE)
    body: pg.Col[str]

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "note_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pg.policy_of(Document, cmd=pg.enums.PolicyCmd.SELECT),
            ),
            pg.Policy(
                "note_insert",
                cmd=pg.enums.PolicyCmd.INSERT,
                roles=(APP_ROLE,),
                with_check=pg.policy_of(Document, cmd=pg.enums.PolicyCmd.INSERT),
            ),
            pg.Policy(
                "note_delete",
                cmd=pg.enums.PolicyCmd.DELETE,
                roles=(APP_ROLE,),
                using=pg.policy_of(Document, cmd=pg.enums.PolicyCmd.DELETE),
            ),
        )


class DocumentNoteReply(pg.Table, schema="workspace"):
    document_note_reply_id: pg.Col[int] = pg.pk()
    document_note_id: pg.Col[int] = pg.fk(DocumentNote, on_delete=pg.enums.OnDelete.CASCADE)
    text: pg.Col[str]

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "reply_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pg.policy_of(DocumentNote, cmd=pg.enums.PolicyCmd.SELECT),
            ),
        )


class DualDocLink(pg.Table, schema="workspace"):
    dual_doc_link_id: pg.Col[int] = pg.pk()
    primary_document_id: pg.Col[int] = pg.fk(Document, on_delete=pg.enums.OnDelete.CASCADE)
    secondary_document_id: pg.Col[int] = pg.fk(Document, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "link_read",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pg.policy_of(
                    Document, cmd=pg.enums.PolicyCmd.SELECT, via=cls.primary_document_id
                ),
            ),
        )


class RestrictiveDoc(pg.Table, schema="workspace"):
    restrictive_doc_id: pg.Col[int] = pg.pk()
    is_public: pg.Col[bool] = pg.col(default=False)
    is_active: pg.Col[bool] = pg.col(default=True)
    badge_code: pg.Col[str] = pg.col(default="open")

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy("perm_a", cmd=pg.enums.PolicyCmd.SELECT, using=cls.is_public),
            pg.Policy(
                "perm_b",
                cmd=pg.enums.PolicyCmd.SELECT,
                using=pg.exists(
                    pg.select(Member)
                    .columns(Member.member_id)
                    .where(Member.badge_code == cls.badge_code)
                    .allow_seq_scan(reason="tiny badge catalog")
                ),
            ),
            pg.Policy(
                "restr_active",
                cmd=pg.enums.PolicyCmd.SELECT,
                permissive=False,
                using=cls.is_active,
            ),
            pg.Policy(
                "all_open",
                cmd=pg.enums.PolicyCmd.ALL,
                using=cls.is_active,
            ),
            pg.Policy(
                "all_check_only",
                cmd=pg.enums.PolicyCmd.ALL,
                with_check=cls.is_active,
            ),
            pg.Policy(
                "upd_check_only",
                cmd=pg.enums.PolicyCmd.UPDATE,
                with_check=cls.is_active,
            ),
            pg.Policy(
                "upd_both",
                cmd=pg.enums.PolicyCmd.UPDATE,
                using=cls.is_public,
                with_check=cls.is_active,
            ),
        )


class RestrictiveDocChild(pg.Table, schema="workspace"):
    restrictive_doc_child_id: pg.Col[int] = pg.pk()
    restrictive_doc_id: pg.Col[int] = pg.fk(RestrictiveDoc, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __policies__(cls) -> tuple[pg.Policy, ...]:
        return (
            pg.Policy(
                "child_sel",
                cmd=pg.enums.PolicyCmd.SELECT,
                roles=(APP_ROLE,),
                using=pg.policy_of(RestrictiveDoc, cmd=pg.enums.PolicyCmd.SELECT),
            ),
            pg.Policy(
                "child_ins",
                cmd=pg.enums.PolicyCmd.INSERT,
                roles=(APP_ROLE,),
                with_check=pg.policy_of(RestrictiveDoc, cmd=pg.enums.PolicyCmd.INSERT),
            ),
            pg.Policy(
                "child_all",
                cmd=pg.enums.PolicyCmd.ALL,
                using=pg.policy_of(RestrictiveDoc, cmd=pg.enums.PolicyCmd.ALL),
                with_check=pg.policy_of(RestrictiveDoc, cmd=pg.enums.PolicyCmd.UPDATE),
            ),
        )
