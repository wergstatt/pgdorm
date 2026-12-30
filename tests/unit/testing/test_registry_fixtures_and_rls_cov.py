"""Unit tests for Registry preservation in testing fixtures and policy_of RLS coverage."""

import importlib
from dataclasses import replace
from typing import Any

import pytest

import pgdorm as pgd
from pgdorm.testing import TemplateDatabase, assert_rls_coverage, make_db_fixtures
from tests.test_support.dorm import Dormitory, Region
from tests.test_support.rbac_fixtures import (
    APP_ROLE,
    Document,
    DocumentNote,
    DocumentNoteReply,
    DualDocLink,
    Member,
    RestrictiveDocChild,
    Workspace,
)

pytestmark = pytest.mark.unit


def test_template_and_fixtures_preserve_registry_roles_and_extensions() -> None:
    tpl_mod: Any = importlib.import_module("pgdorm.testing._template")
    schema = pgd.Registry(
        Workspace,
        Member,
        Document,
        DocumentNote,
        roles={APP_ROLE: (pgd.Grant.schema("workspace"),)},
        extensions=(pgd.Extension("btree_gist"),),
    )
    frozen = schema.freeze()

    assert tpl_mod._normalize_schema_targets(schema) == (schema,)
    assert tpl_mod._normalize_schema_targets(frozen) == (frozen,)
    assert tpl_mod._normalize_schema_targets((Region, Dormitory)) == (Region, Dormitory)

    tpl = TemplateDatabase("postgresql://localhost/test", tables=schema)
    assert tpl._tables == (schema,)

    tpl_frozen = TemplateDatabase("postgresql://localhost/test", tables=frozen)
    assert tpl_frozen._tables == (frozen,)

    fixtures = make_db_fixtures(schema)
    assert set(fixtures) == {"pg_dsn", "pg_template", "db"}


async def test_apply_tables_and_setup_passes_registry_intact() -> None:
    tpl_mod: Any = importlib.import_module("pgdorm.testing._template")
    schema = pgd.Registry(
        Workspace,
        Document,
        roles={APP_ROLE: (pgd.Grant.schema("workspace"),)},
        extensions=(pgd.Extension("pg_trgm"),),
    )
    captured: list[tuple[object, ...]] = []

    class _FakePool:
        async def create_all(self, *targets: object) -> list[str]:
            captured.append(targets)
            return []

    await tpl_mod._apply_tables_and_setup(_FakePool(), (schema,), None)
    assert captured == [(schema,)]


def test_rls_cov_resolves_policy_of_chains_and_distinguishes_errors() -> None:
    rls_mod: Any = importlib.import_module("pgdorm.testing._rls_cov")

    # 2-table delegation (DocumentNote -> Document)
    note_pols = rls_mod._matching_using_policies(DocumentNote, APP_ROLE, ("note_read",))
    assert len(note_pols) == 1
    note_expr = rls_mod._resolve_policy_using_expr(DocumentNote, note_pols[0])
    assert note_expr is not None
    note_sql = pgd.compile(pgd.select(DocumentNote).columns(pgd.fn.count().filter(note_expr))).sql
    assert "EXISTS" in note_sql
    assert "document" in note_sql

    # 3-table delegation chain (DocumentNoteReply -> DocumentNote -> Document)
    reply_pols = rls_mod._matching_using_policies(DocumentNoteReply, APP_ROLE, ("reply_read",))
    assert len(reply_pols) == 1
    reply_expr = rls_mod._resolve_policy_using_expr(DocumentNoteReply, reply_pols[0])
    assert reply_expr is not None
    reply_sql = pgd.compile(
        pgd.select(DocumentNoteReply).columns(pgd.fn.count().filter(reply_expr))
    ).sql
    assert reply_sql.count("EXISTS") == 3
    assert "document_note" in reply_sql
    assert "document" in reply_sql
    assert "member" in reply_sql

    # Explicit via= FK disambiguation (DualDocLink -> Document via primary_document_id)
    link_pols = rls_mod._matching_using_policies(DualDocLink, APP_ROLE, ("link_read",))
    link_expr = rls_mod._resolve_policy_using_expr(DualDocLink, link_pols[0])
    assert link_expr is not None
    link_sql = pgd.compile(pgd.select(DualDocLink).columns(pgd.fn.count().filter(link_expr))).sql
    assert "primary_document_id" in link_sql

    # Restrictive + permissive parent policy combination (RestrictiveDocChild -> RestrictiveDoc)
    res_pols = rls_mod._matching_using_policies(RestrictiveDocChild, APP_ROLE, None)
    assert res_pols
    for pol in res_pols:
        assert rls_mod._resolve_policy_using_expr(RestrictiveDocChild, pol) is not None


async def test_rls_cov_distinguishes_no_policy_vs_cannot_be_checked() -> None:
    other_role = pgd.Role("unrelated_role")
    with pytest.raises(ValueError, match="No RLS USING policies"):
        await assert_rls_coverage(
            object(),  # ty: ignore[invalid-argument-type]
            DocumentNote,
            role=other_role,
        )

    # A policy with SQL text but neither using_expr nor using_delegate raises "cannot be checked"
    orig_meta = DocumentNote.__pg_meta__
    uncheckable = replace(orig_meta.resolved_policies[0], using_expr=None, using_delegate=None)
    DocumentNote.__pg_meta__ = replace(orig_meta, resolved_policies=(uncheckable,))
    try:
        with pytest.raises(ValueError, match="cannot be checked"):
            await assert_rls_coverage(
                object(),  # ty: ignore[invalid-argument-type]
                DocumentNote,
                role=APP_ROLE,
            )
    finally:
        DocumentNote.__pg_meta__ = orig_meta


def test_rls_cov_delegate_edge_branches() -> None:
    rls_mod: Any = importlib.import_module("pgdorm.testing._rls_cov")

    # Role subset check when parent is restricted and child is PUBLIC or empty
    assert rls_mod._policy_matches_delegate_roles(("app_role",), ()) is False
    assert rls_mod._policy_matches_delegate_roles(("app_role",), ("PUBLIC",)) is False

    # Ambiguous multi-FK without via= returns None
    assert rls_mod._find_delegate_fk(DualDocLink, Document, None) is None

    # INSERT/UPDATE prefer with_check_expr, then with_check_delegate, then using_expr
    doc_pol = Document.__pg_meta__.resolved_policies[0]
    wc_expr = Document.document_id > 0
    pol_wc = replace(doc_pol, with_check_expr=wc_expr, with_check_delegate=None)
    assert (
        rls_mod._resolve_parent_clause_expr(
            Document, pol_wc, pgd.enums.PolicyCmd.INSERT, frozenset()
        )
        is not None
    )
    assert rls_mod._parent_has_applicable_clause(pol_wc, pgd.enums.PolicyCmd.INSERT) is True

    note_pol = DocumentNote.__pg_meta__.resolved_policies[0]
    pol_wc_del = replace(
        note_pol, with_check_expr=None, with_check_delegate=note_pol.using_delegate
    )
    assert (
        rls_mod._resolve_parent_clause_expr(
            DocumentNote, pol_wc_del, pgd.enums.PolicyCmd.UPDATE, frozenset()
        )
        is not None
    )
    pol_no_wc = replace(doc_pol, with_check_expr=None, with_check_delegate=None)
    assert (
        rls_mod._resolve_parent_clause_expr(
            Document, pol_no_wc, pgd.enums.PolicyCmd.INSERT, frozenset()
        )
        is not None
    )

    # _combine_parent_policy_exprs: role mismatch skipped, unresolvable parent returns None,
    # no permissive policies returns None
    orig_doc_meta = Document.__pg_meta__
    try:
        restricted_pol = replace(doc_pol, roles=(APP_ROLE.name,))
        Document.__pg_meta__ = replace(orig_doc_meta, resolved_policies=(restricted_pol,))
        assert (
            rls_mod._combine_parent_policy_exprs(
                Document, ("other_role",), pgd.enums.PolicyCmd.SELECT, frozenset()
            )
            is None
        )
        sql_only_pol = replace(doc_pol, using_expr=None, using_delegate=None, using_sql="true")
        Document.__pg_meta__ = replace(orig_doc_meta, resolved_policies=(sql_only_pol,))
        assert (
            rls_mod._combine_parent_policy_exprs(
                Document, (APP_ROLE.name,), pgd.enums.PolicyCmd.SELECT, frozenset()
            )
            is None
        )
        # Delegate to unresolvable parent returns None
        assert (
            rls_mod._resolve_delegate_expr(
                DocumentNote, note_pol, note_pol.using_delegate, frozenset()
            )
            is None
        )
    finally:
        Document.__pg_meta__ = orig_doc_meta

    # _resolve_delegate_expr defensive checks: non-delegate, cycle/non-Table, missing FK
    assert rls_mod._resolve_delegate_expr(DocumentNote, note_pol, object(), frozenset()) is None
    assert (
        rls_mod._resolve_delegate_expr(
            DocumentNote, note_pol, note_pol.using_delegate, frozenset({Document})
        )
        is None
    )
    assert note_pol.using_delegate is not None
    bad_del = replace(note_pol.using_delegate, target=Region)
    assert rls_mod._resolve_delegate_expr(DocumentNote, note_pol, bad_del, frozenset()) is None
