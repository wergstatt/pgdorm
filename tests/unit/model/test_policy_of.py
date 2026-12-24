"""Unit tests for `pg.policy_of(Parent, cmd=...)` RLS policy delegation."""

from typing import Any, cast

import pytest

import pgdorm as pgd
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
    reg = pgd.Registry(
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
    with pytest.raises(pgd.SchemaLintError, match=r"unmanaged table 'workspace\.document'"):
        pgd.Registry(DocumentNote, roles=(APP_ROLE,)).freeze()


@pytest.mark.negative_guardrail
def test_policy_of_guardrails_cycles_ambiguity_roles_and_fk_errors() -> None:
    # Invalid policy_of arguments.
    with pytest.raises(TypeError, match=r"concrete pg\.Table subclass"):
        pgd.policy_of(cast(Any, "Document"))
    with pytest.raises(TypeError, match=r"concrete pg\.Table subclass"):
        pgd.policy_of(SpeciesType)
    with pytest.raises(TypeError, match="cmd must be a PolicyCmd"):
        pgd.policy_of(Document, cmd=cast(Any, "SELECT"))
    with pytest.raises(TypeError, match=r"via=.*expects a Col descriptor"):
        pgd.policy_of(Document, via=cast(Any, "document_id"))
    with pytest.raises(pgd.SchemaLintError, match="does not accept aliased column"):
        pgd.policy_of(Document, via=Document.alias("d").document_id)

    # Clause rule enforcement still applies when passing PolicyOf.
    with pytest.raises(pgd.SchemaLintError, match=r"PolicyCmd\.INSERT forbids `using`"):
        pgd.Policy(
            "bad_ins",
            cmd=pgd.enums.PolicyCmd.INSERT,
            using=pgd.policy_of(Document, cmd=pgd.enums.PolicyCmd.SELECT),
        )

    # Cyclic self-delegation rejected.
    with pytest.raises(pgd.SchemaLintError, match=r"cyclic pg\.policy_of"):

        class CyclicSelf(pgd.Table, schema="workspace"):
            cyclic_self_id: pgd.Col[int] = pgd.pk()
            parent_cyclic_self_id: pgd.Col[int | None] = pgd.self_fk(
                on_delete=pgd.enums.OnDelete.SET_NULL
            )

            @classmethod
            def __policies__(cls) -> tuple[pgd.Policy, ...]:
                return (
                    pgd.Policy(
                        "self_del",
                        cmd=pgd.enums.PolicyCmd.SELECT,
                        using=pgd.policy_of(cls, cmd=pgd.enums.PolicyCmd.SELECT),
                    ),
                )

    # Same unqualified table name across schemas rejected cleanly.
    def _define_same_name_child(ws_doc: type[pgd.Table]) -> None:
        with pytest.raises(pgd.SchemaLintError, match="sharing unqualified name"):

            class Document(pgd.Table, schema="other_ns"):
                document_id: pgd.Col[int] = pgd.pk()
                orig_document_id: pgd.Col[int] = pgd.fk(
                    ws_doc, on_delete=pgd.enums.OnDelete.CASCADE
                )

                @classmethod
                def __policies__(cls) -> tuple[pgd.Policy, ...]:
                    return (
                        pgd.Policy(
                            "same_name",
                            cmd=pgd.enums.PolicyCmd.SELECT,
                            using=pgd.policy_of(ws_doc, cmd=pgd.enums.PolicyCmd.SELECT),
                        ),
                    )

    _define_same_name_child(Document)

    # Missing FK, ambiguous FKs, wrong via= owner, non-FK via=.
    with pytest.raises(pgd.SchemaLintError, match="found no foreign key"):

        class NoFkChild(pgd.Table, schema="workspace"):
            no_fk_child_id: pgd.Col[int] = pgd.pk()

            @classmethod
            def __policies__(cls) -> tuple[pgd.Policy, ...]:
                return (
                    pgd.Policy(
                        "no_fk",
                        cmd=pgd.enums.PolicyCmd.SELECT,
                        roles=(APP_ROLE,),
                        using=pgd.policy_of(Document, cmd=pgd.enums.PolicyCmd.SELECT),
                    ),
                )

    with pytest.raises(pgd.SchemaLintError, match="is ambiguous"):

        class AmbigFkChild(pgd.Table, schema="workspace"):
            ambig_fk_child_id: pgd.Col[int] = pgd.pk()
            first_document_id: pgd.Col[int] = pgd.fk(Document, on_delete=pgd.enums.OnDelete.CASCADE)
            second_document_id: pgd.Col[int] = pgd.fk(
                Document, on_delete=pgd.enums.OnDelete.CASCADE
            )

            @classmethod
            def __policies__(cls) -> tuple[pgd.Policy, ...]:
                return (
                    pgd.Policy(
                        "ambig_fk",
                        cmd=pgd.enums.PolicyCmd.SELECT,
                        roles=(APP_ROLE,),
                        using=pgd.policy_of(Document, cmd=pgd.enums.PolicyCmd.SELECT),
                    ),
                )

    with pytest.raises(pgd.SchemaLintError, match="does not belong to"):

        class WrongViaOwner(pgd.Table, schema="workspace"):
            wrong_via_owner_id: pgd.Col[int] = pgd.pk()
            document_id: pgd.Col[int] = pgd.fk(Document, on_delete=pgd.enums.OnDelete.CASCADE)

            @classmethod
            def __policies__(cls) -> tuple[pgd.Policy, ...]:
                return (
                    pgd.Policy(
                        "bad_via_owner",
                        cmd=pgd.enums.PolicyCmd.SELECT,
                        roles=(APP_ROLE,),
                        using=pgd.policy_of(
                            Document, cmd=pgd.enums.PolicyCmd.SELECT, via=Guest.guest_id
                        ),
                    ),
                )

    with pytest.raises(pgd.SchemaLintError, match="is not a foreign key referencing"):

        class NonFkVia(pgd.Table, schema="workspace"):
            non_fk_via_id: pgd.Col[int] = pgd.pk()
            label: pgd.Col[str]

            @classmethod
            def __policies__(cls) -> tuple[pgd.Policy, ...]:
                return (
                    pgd.Policy(
                        "bad_via_col",
                        cmd=pgd.enums.PolicyCmd.SELECT,
                        roles=(APP_ROLE,),
                        using=pgd.policy_of(
                            Document, cmd=pgd.enums.PolicyCmd.SELECT, via=cls.label
                        ),
                    ),
                )

    # No matching permissive policy for target cmd / role mismatch (including PUBLIC vs scoped).
    with pytest.raises(pgd.SchemaLintError, match="found no matching permissive policy"):

        class RoleMismatchChild(pgd.Table, schema="workspace"):
            role_mismatch_child_id: pgd.Col[int] = pgd.pk()
            document_id: pgd.Col[int] = pgd.fk(Document, on_delete=pgd.enums.OnDelete.CASCADE)

            @classmethod
            def __policies__(cls) -> tuple[pgd.Policy, ...]:
                return (
                    pgd.Policy(
                        "wrong_role",
                        cmd=pgd.enums.PolicyCmd.INSERT,
                        roles=(AUDITOR_ROLE,),
                        with_check=pgd.policy_of(Document, cmd=pgd.enums.PolicyCmd.INSERT),
                    ),
                )

    with pytest.raises(pgd.SchemaLintError, match="found no matching permissive policy"):

        class PublicToScopedChild(pgd.Table, schema="workspace"):
            public_to_scoped_child_id: pgd.Col[int] = pgd.pk()
            document_id: pgd.Col[int] = pgd.fk(Document, on_delete=pgd.enums.OnDelete.CASCADE)

            @classmethod
            def __policies__(cls) -> tuple[pgd.Policy, ...]:
                return (
                    pgd.Policy(
                        "pub_mismatch",
                        cmd=pgd.enums.PolicyCmd.INSERT,
                        with_check=pgd.policy_of(Document, cmd=pgd.enums.PolicyCmd.INSERT),
                    ),
                )

    # Parent has only a restrictive policy for UPDATE (no permissive policy).
    with pytest.raises(pgd.SchemaLintError, match="found no matching permissive policy"):

        class RestrictiveOnlyTarget(pgd.Table, schema="workspace"):
            restrictive_only_target_id: pgd.Col[int] = pgd.pk()
            document_id: pgd.Col[int] = pgd.fk(Document, on_delete=pgd.enums.OnDelete.CASCADE)

            @classmethod
            def __policies__(cls) -> tuple[pgd.Policy, ...]:
                return (
                    pgd.Policy(
                        "no_permissive_upd",
                        cmd=pgd.enums.PolicyCmd.UPDATE,
                        roles=(APP_ROLE,),
                        using=pgd.policy_of(Document, cmd=pgd.enums.PolicyCmd.UPDATE),
                    ),
                )

    # Parent has no policies at all.
    with pytest.raises(pgd.SchemaLintError, match="found no matching permissive policy"):

        class MemberChild(pgd.Table, schema="workspace"):
            member_child_id: pgd.Col[int] = pgd.pk()
            member_id: pgd.Col[int] = pgd.fk(Member, on_delete=pgd.enums.OnDelete.CASCADE)

            @classmethod
            def __policies__(cls) -> tuple[pgd.Policy, ...]:
                return (
                    pgd.Policy(
                        "no_parent_pol",
                        cmd=pgd.enums.PolicyCmd.SELECT,
                        roles=(APP_ROLE,),
                        using=pgd.policy_of(Member, cmd=pgd.enums.PolicyCmd.SELECT),
                    ),
                )
