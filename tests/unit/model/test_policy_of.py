"""Unit tests for `pg.policy_of(Parent, cmd=...)` RLS policy delegation."""

from typing import Any, cast

import pytest

import pgdorm as pg
from tests.test_support.dorm import Guest, SpeciesType
from tests.test_support.rbac_fixtures import (
    APP_ROLE,
    AUDITOR_ROLE,
    Document,
    DocumentNote,
    DocumentNoteReply,
    DualDocLink,
    Member,
    RestrictiveDoc,
    RestrictiveDocChild,
    Workspace,
)

pytestmark = pytest.mark.unit


def test_policy_of_delegates_select_insert_delete_chaining_via_and_restrictive() -> None:
    by_name = {p.name: p for p in DocumentNote.__pg_resolved_policies__}
    assert by_name["note_read"].using_sql is not None
    assert "EXISTS (" in by_name["note_read"].using_sql
    assert "workspace.document" in by_name["note_read"].using_sql
    assert "document.document_id = document_note.document_id" in by_name["note_read"].using_sql
    assert by_name["note_insert"].with_check_sql is not None
    assert "EXISTS (" in by_name["note_insert"].with_check_sql
    assert by_name["note_delete"].using_sql is not None
    assert "EXISTS (" in by_name["note_delete"].using_sql

    # Multi-hop chaining: DocumentNoteReply -> DocumentNote -> Document.
    reply_pol = DocumentNoteReply.__pg_resolved_policies__[0]
    assert reply_pol.using_sql is not None
    assert reply_pol.using_sql.count("EXISTS (") >= 2
    assert "workspace.document_note" in reply_pol.using_sql
    assert "workspace.document" in reply_pol.using_sql

    # Explicit via= disambiguates multiple FKs to the same parent.
    link_pol = DualDocLink.__pg_resolved_policies__[0]
    assert link_pol.using_sql is not None
    assert "document.document_id = dual_doc_link.primary_document_id" in link_pol.using_sql

    # Permissive policies OR-combined, restrictive policies AND-combined, allow_seq_scan inherited.
    child_pols = {p.name: p for p in RestrictiveDocChild.__pg_resolved_policies__}
    sel_pol = child_pols["child_sel"]
    assert sel_pol.using_sql is not None
    assert " OR " in sel_pol.using_sql
    assert " AND " in sel_pol.using_sql
    assert any(
        sub.table == "member" and sub.allow_seq_scan_reason == "tiny badge catalog"
        for sub in sel_pol.subquery_checks
    )
    assert child_pols["child_ins"].with_check_sql is not None
    assert child_pols["child_all"].using_sql is not None
    assert child_pols["child_all"].with_check_sql is not None

    # Full Registry freeze validates delegated subqueries + closed-world membership.
    reg = pg.Registry(
        Workspace,
        Member,
        Document,
        DocumentNote,
        DocumentNoteReply,
        DualDocLink,
        RestrictiveDoc,
        RestrictiveDocChild,
        roles=(APP_ROLE, AUDITOR_ROLE),
    )
    frozen = reg.freeze()
    assert len(frozen.tables) == 8

    # Omitting parent Document from Registry fails closed-world validation.
    with pytest.raises(pg.SchemaLintError, match=r"unmanaged table 'workspace\.document'"):
        pg.Registry(DocumentNote, roles=(APP_ROLE,)).freeze()


@pytest.mark.negative_guardrail
def test_policy_of_guardrails_cycles_ambiguity_roles_and_fk_errors() -> None:
    # Invalid policy_of arguments.
    with pytest.raises(TypeError, match=r"concrete pg\.Table subclass"):
        pg.policy_of(cast(Any, "Document"))
    with pytest.raises(TypeError, match=r"concrete pg\.Table subclass"):
        pg.policy_of(SpeciesType)
    with pytest.raises(TypeError, match="cmd must be a PolicyCmd"):
        pg.policy_of(Document, cmd=cast(Any, "SELECT"))
    with pytest.raises(TypeError, match=r"via=.*expects a Col descriptor"):
        pg.policy_of(Document, via=cast(Any, "document_id"))
    with pytest.raises(pg.SchemaLintError, match="does not accept aliased column"):
        pg.policy_of(Document, via=Document.alias("d").document_id)

    # Clause rule enforcement still applies when passing PolicyOf.
    with pytest.raises(pg.SchemaLintError, match=r"PolicyCmd\.INSERT forbids `using`"):
        pg.Policy(
            "bad_ins",
            cmd=pg.enums.PolicyCmd.INSERT,
            using=pg.policy_of(Document, cmd=pg.enums.PolicyCmd.SELECT),
        )

    # Cyclic self-delegation rejected.
    with pytest.raises(pg.SchemaLintError, match=r"cyclic pg\.policy_of"):

        class CyclicSelf(pg.Table, schema="workspace"):
            cyclic_self_id: pg.Col[int] = pg.pk()
            parent_cyclic_self_id: pg.Col[int | None] = pg.self_fk(
                on_delete=pg.enums.OnDelete.SET_NULL
            )

            @classmethod
            def __policies__(cls) -> tuple[pg.Policy, ...]:
                return (
                    pg.Policy(
                        "self_del",
                        cmd=pg.enums.PolicyCmd.SELECT,
                        using=pg.policy_of(cls, cmd=pg.enums.PolicyCmd.SELECT),
                    ),
                )

    # Same unqualified table name across schemas rejected cleanly.
    def _define_same_name_child(ws_doc: type[pg.Table]) -> None:
        with pytest.raises(pg.SchemaLintError, match="sharing unqualified name"):

            class Document(pg.Table, schema="other_ns"):
                document_id: pg.Col[int] = pg.pk()
                orig_document_id: pg.Col[int] = pg.fk(ws_doc, on_delete=pg.enums.OnDelete.CASCADE)

                @classmethod
                def __policies__(cls) -> tuple[pg.Policy, ...]:
                    return (
                        pg.Policy(
                            "same_name",
                            cmd=pg.enums.PolicyCmd.SELECT,
                            using=pg.policy_of(ws_doc, cmd=pg.enums.PolicyCmd.SELECT),
                        ),
                    )

    _define_same_name_child(Document)

    # Missing FK, ambiguous FKs, wrong via= owner, non-FK via=.
    with pytest.raises(pg.SchemaLintError, match="found no foreign key"):

        class NoFkChild(pg.Table, schema="workspace"):
            no_fk_child_id: pg.Col[int] = pg.pk()

            @classmethod
            def __policies__(cls) -> tuple[pg.Policy, ...]:
                return (
                    pg.Policy(
                        "no_fk",
                        cmd=pg.enums.PolicyCmd.SELECT,
                        roles=(APP_ROLE,),
                        using=pg.policy_of(Document, cmd=pg.enums.PolicyCmd.SELECT),
                    ),
                )

    with pytest.raises(pg.SchemaLintError, match="is ambiguous"):

        class AmbigFkChild(pg.Table, schema="workspace"):
            ambig_fk_child_id: pg.Col[int] = pg.pk()
            first_document_id: pg.Col[int] = pg.fk(Document, on_delete=pg.enums.OnDelete.CASCADE)
            second_document_id: pg.Col[int] = pg.fk(Document, on_delete=pg.enums.OnDelete.CASCADE)

            @classmethod
            def __policies__(cls) -> tuple[pg.Policy, ...]:
                return (
                    pg.Policy(
                        "ambig_fk",
                        cmd=pg.enums.PolicyCmd.SELECT,
                        roles=(APP_ROLE,),
                        using=pg.policy_of(Document, cmd=pg.enums.PolicyCmd.SELECT),
                    ),
                )

    with pytest.raises(pg.SchemaLintError, match="does not belong to"):

        class WrongViaOwner(pg.Table, schema="workspace"):
            wrong_via_owner_id: pg.Col[int] = pg.pk()
            document_id: pg.Col[int] = pg.fk(Document, on_delete=pg.enums.OnDelete.CASCADE)

            @classmethod
            def __policies__(cls) -> tuple[pg.Policy, ...]:
                return (
                    pg.Policy(
                        "bad_via_owner",
                        cmd=pg.enums.PolicyCmd.SELECT,
                        roles=(APP_ROLE,),
                        using=pg.policy_of(
                            Document, cmd=pg.enums.PolicyCmd.SELECT, via=Guest.guest_id
                        ),
                    ),
                )

    with pytest.raises(pg.SchemaLintError, match="is not a foreign key referencing"):

        class NonFkVia(pg.Table, schema="workspace"):
            non_fk_via_id: pg.Col[int] = pg.pk()
            label: pg.Col[str]

            @classmethod
            def __policies__(cls) -> tuple[pg.Policy, ...]:
                return (
                    pg.Policy(
                        "bad_via_col",
                        cmd=pg.enums.PolicyCmd.SELECT,
                        roles=(APP_ROLE,),
                        using=pg.policy_of(Document, cmd=pg.enums.PolicyCmd.SELECT, via=cls.label),
                    ),
                )

    # No matching permissive policy for target cmd / role mismatch (including PUBLIC vs scoped).
    with pytest.raises(pg.SchemaLintError, match="found no matching permissive policy"):

        class RoleMismatchChild(pg.Table, schema="workspace"):
            role_mismatch_child_id: pg.Col[int] = pg.pk()
            document_id: pg.Col[int] = pg.fk(Document, on_delete=pg.enums.OnDelete.CASCADE)

            @classmethod
            def __policies__(cls) -> tuple[pg.Policy, ...]:
                return (
                    pg.Policy(
                        "wrong_role",
                        cmd=pg.enums.PolicyCmd.INSERT,
                        roles=(AUDITOR_ROLE,),
                        with_check=pg.policy_of(Document, cmd=pg.enums.PolicyCmd.INSERT),
                    ),
                )

    with pytest.raises(pg.SchemaLintError, match="found no matching permissive policy"):

        class PublicToScopedChild(pg.Table, schema="workspace"):
            public_to_scoped_child_id: pg.Col[int] = pg.pk()
            document_id: pg.Col[int] = pg.fk(Document, on_delete=pg.enums.OnDelete.CASCADE)

            @classmethod
            def __policies__(cls) -> tuple[pg.Policy, ...]:
                return (
                    pg.Policy(
                        "pub_mismatch",
                        cmd=pg.enums.PolicyCmd.INSERT,
                        with_check=pg.policy_of(Document, cmd=pg.enums.PolicyCmd.INSERT),
                    ),
                )

    # Parent has only a restrictive policy for UPDATE (no permissive policy).
    with pytest.raises(pg.SchemaLintError, match="found no matching permissive policy"):

        class RestrictiveOnlyTarget(pg.Table, schema="workspace"):
            restrictive_only_target_id: pg.Col[int] = pg.pk()
            document_id: pg.Col[int] = pg.fk(Document, on_delete=pg.enums.OnDelete.CASCADE)

            @classmethod
            def __policies__(cls) -> tuple[pg.Policy, ...]:
                return (
                    pg.Policy(
                        "no_permissive_upd",
                        cmd=pg.enums.PolicyCmd.UPDATE,
                        roles=(APP_ROLE,),
                        using=pg.policy_of(Document, cmd=pg.enums.PolicyCmd.UPDATE),
                    ),
                )

    # Parent has no policies at all.
    with pytest.raises(pg.SchemaLintError, match="found no matching permissive policy"):

        class MemberChild(pg.Table, schema="workspace"):
            member_child_id: pg.Col[int] = pg.pk()
            member_id: pg.Col[int] = pg.fk(Member, on_delete=pg.enums.OnDelete.CASCADE)

            @classmethod
            def __policies__(cls) -> tuple[pg.Policy, ...]:
                return (
                    pg.Policy(
                        "no_parent_pol",
                        cmd=pg.enums.PolicyCmd.SELECT,
                        roles=(APP_ROLE,),
                        using=pg.policy_of(Member, cmd=pg.enums.PolicyCmd.SELECT),
                    ),
                )
