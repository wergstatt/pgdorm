"""Unit tests for `pg.policy_of(Parent, cmd=...)` RLS policy delegation."""

from typing import Any, cast

import pytest

import pgdorm as pgd
from tests.test_support.dorm import Guest, SpeciesType
from tests.test_support.rbac_fixtures import (
    APP_ROLE,
    APP_ROLE_GRANTS,
    AUDITOR_ROLE,
    AUDITOR_ROLE_GRANTS,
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
        roles={APP_ROLE: APP_ROLE_GRANTS, AUDITOR_ROLE: AUDITOR_ROLE_GRANTS},
    )
    frozen = reg.freeze()
    assert len(frozen.tables) == 8

    # Omitting parent Document from Registry fails closed-world validation.
    with pytest.raises(pgd.errors.SchemaLintError, match=r"unmanaged table 'workspace\.document'"):
        pgd.Registry(DocumentNote, roles={APP_ROLE: APP_ROLE_GRANTS}).freeze()


_PC = pgd.enums.PolicyCmd
_OD = pgd.enums.OnDelete


def _bad_pol_tbl(
    match: str,
    name: str,
    pol_fn: Any,
    *,
    schema: str = "workspace",
    cols: dict[str, tuple[Any, Any]] | None = None,
) -> None:
    pk = f"{''.join(f'_{ch.lower()}' if ch.isupper() else ch for ch in name).lstrip('_')}_id"
    c = cols or {}
    ns: dict[str, Any] = {
        "__annotations__": {pk: pgd.Col[int], **{k: v[0] for k, v in c.items()}},
        pk: pgd.pk(),
        **{k: v[1] for k, v in c.items()},
        "__policies__": classmethod(lambda cls: (pol_fn(cls),)),
    }
    with pytest.raises(pgd.errors.SchemaLintError, match=match):
        type(name, (pgd.Table,), ns, schema=schema)


@pytest.mark.negative_guardrail
def test_policy_of_guardrails_cycles_ambiguity_roles_and_fk_errors() -> None:
    doc_fk = (pgd.Col[int], pgd.fk(Document, on_delete=_OD.CASCADE))
    for exc, match, fn in (
        (TypeError, r"concrete pg\.Table subclass", lambda: pgd.policy_of(cast(Any, "Document"))),
        (TypeError, r"concrete pg\.Table subclass", lambda: pgd.policy_of(SpeciesType)),
        (TypeError, "cmd must be a PolicyCmd", lambda: pgd.policy_of(Document, cmd=cast(Any, "S"))),
        (TypeError, r"via=.*Col descriptor", lambda: pgd.policy_of(Document, via=cast(Any, "id"))),
        (
            pgd.errors.SchemaLintError,
            "aliased",
            lambda: pgd.policy_of(Document, via=Document.alias("d").document_id),
        ),
        (
            pgd.errors.SchemaLintError,
            r"INSERT forbids",
            lambda: pgd.Policy("b", cmd=_PC.INSERT, using=pgd.policy_of(Document, cmd=_PC.SELECT)),
        ),
    ):
        with pytest.raises(exc, match=match):
            fn()
    p_sel = pgd.policy_of(Document, cmd=_PC.SELECT)
    p_ins = pgd.policy_of(Document, cmd=_PC.INSERT)
    p_upd = pgd.policy_of(Document, cmd=_PC.UPDATE)
    _bad_pol_tbl(
        r"cyclic pg\.policy_of",
        "CyclicSelf",
        lambda c: pgd.Policy("s", cmd=_PC.SELECT, using=pgd.policy_of(c, cmd=_PC.SELECT)),
        cols={"parent_cyclic_self_id": (pgd.Col[int | None], pgd.self_fk(on_delete=_OD.SET_NULL))},
    )
    _bad_pol_tbl(
        "sharing unqualified name",
        "Document",
        lambda _c: pgd.Policy("s", cmd=_PC.SELECT, using=p_sel),
        schema="other_ns",
        cols={"orig_document_id": doc_fk},
    )
    _bad_pol_tbl(
        "found no foreign key",
        "NoFkChild",
        lambda _c: pgd.Policy("s", cmd=_PC.SELECT, roles=(APP_ROLE,), using=p_sel),
    )
    _bad_pol_tbl(
        "is ambiguous",
        "AmbigFkChild",
        lambda _c: pgd.Policy("s", cmd=_PC.SELECT, roles=(APP_ROLE,), using=p_sel),
        cols={"first_document_id": doc_fk, "second_document_id": doc_fk},
    )
    _bad_pol_tbl(
        "does not belong to",
        "WrongViaOwner",
        lambda _c: pgd.Policy(
            "s",
            cmd=_PC.SELECT,
            roles=(APP_ROLE,),
            using=pgd.policy_of(Document, cmd=_PC.SELECT, via=Guest.guest_id),
        ),
        cols={"document_id": doc_fk},
    )
    _bad_pol_tbl(
        "is not a foreign key referencing",
        "NonFkVia",
        lambda c: pgd.Policy(
            "s",
            cmd=_PC.SELECT,
            roles=(APP_ROLE,),
            using=pgd.policy_of(Document, cmd=_PC.SELECT, via=c.label),
        ),
        cols={"label": (pgd.Col[str], pgd.col())},
    )
    _bad_pol_tbl(
        "found no matching permissive policy",
        "RoleMismatchChild",
        lambda _c: pgd.Policy("s", cmd=_PC.INSERT, roles=(AUDITOR_ROLE,), with_check=p_ins),
        cols={"document_id": doc_fk},
    )
    _bad_pol_tbl(
        "found no matching permissive policy",
        "PublicToScopedChild",
        lambda _c: pgd.Policy("s", cmd=_PC.INSERT, with_check=p_ins),
        cols={"document_id": doc_fk},
    )
    _bad_pol_tbl(
        "found no matching permissive policy",
        "RestrictiveOnlyTarget",
        lambda _c: pgd.Policy("s", cmd=_PC.UPDATE, roles=(APP_ROLE,), using=p_upd),
        cols={"document_id": doc_fk},
    )
    _bad_pol_tbl(
        "found no matching permissive policy",
        "MemberChild",
        lambda _c: pgd.Policy(
            "s", cmd=_PC.SELECT, roles=(APP_ROLE,), using=pgd.policy_of(Member, cmd=_PC.SELECT)
        ),
        cols={"member_id": (pgd.Col[int], pgd.fk(Member, on_delete=_OD.CASCADE))},
    )
