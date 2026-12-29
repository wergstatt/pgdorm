import pytest

import pgdorm as pgd
from tests.test_support.dorm import Guest, Species, StageGuestFeed


def test_merge_expr_values_and_on_validation() -> None:
    # 1. SQL Expr in when_matched_update and when_not_matched_insert (kwargs + Assign + by_name)
    stmt = (
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(
            Guest.first_name.to(pgd.func("upper", StageGuestFeed.first_name, returns=str)),
            last_name=StageGuestFeed.last_name,
            country=pgd.func("coalesce", StageGuestFeed.country, Guest.country),
        )
        .when_not_matched_insert(
            email=StageGuestFeed.email,
            first_name=pgd.func("upper", StageGuestFeed.first_name),
            last_name=StageGuestFeed.last_name,
        )
    )
    sql = pgd.compile(stmt).sql
    assert "first_name = upper(s.first_name)" in sql
    assert "last_name = s.last_name" in sql
    assert "country = coalesce(s.country, t.country)" in sql
    assert "VALUES (s.email, upper(s.first_name), s.last_name)" in sql

    # 1b. Target.col on .to(...) RHS preserves target alias `t.` while kwargs bind source `s.`
    sub_src = pgd.select(Guest).columns(
        Guest.email, (Guest.peanut_points + 10).alias("peanut_points")
    )
    target_rhs_sql = pgd.compile(
        pgd.merge(Guest)
        .using(sub_src)
        .on(Guest.email)
        .when_matched_update(Guest.peanut_points.to(Guest.peanut_points))
    ).sql
    assert "peanut_points = t.peanut_points" in target_rhs_sql
    self_expr_sql = pgd.compile(
        pgd.merge(Guest)
        .using(Guest)
        .on(Guest.email)
        .when_matched_update(Guest.peanut_points.to(Guest.peanut_points + 1))
    ).sql
    assert "peanut_points = t.peanut_points + $1" in self_expr_sql

    # 2. by_name=True with SQL Expr override
    bn_sql = pgd.compile(
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(by_name=True, first_name=pgd.func("lower", StageGuestFeed.first_name))
        .when_not_matched_insert(
            by_name=True, first_name=pgd.func("lower", StageGuestFeed.first_name)
        )
    ).sql
    assert "first_name = lower(s.first_name)" in bn_sql

    # 3. using_rows with SQL Expr referencing source table column
    unnest_sql = pgd.compile(
        pgd.merge(Guest)
        .using_rows(
            [
                StageGuestFeed(
                    email="a@herd.org",
                    first_name="Alpha",
                    last_name="Herd",
                    species_type_id=Species.SAVANNA,
                )
            ]
        )
        .on(Guest.email)
        .when_matched_update(first_name=pgd.func("upper", StageGuestFeed.first_name))
    ).sql
    assert "first_name = upper(s.first_name)" in unnest_sql

    m = pgd.merge(Guest).using(StageGuestFeed)
    for match, bad_on in (
        (
            r"use \.on\(Target\.col\) or \.on\(\(Target\.col, Source\.col\)\)",
            Guest.email == StageGuestFeed.email,
        ),
        (r"Merge\.on", (Guest.email, "email")),
        (r"Merge\.on", "email"),
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match=match):
            m.on(bad_on)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="requires a source column or SQL Expr"):
        m.on(Guest.email).when_matched_update(first_name="literal")  # ty: ignore[invalid-argument-type]


def test_merge_not_matched_by_source_and_conditional_clauses() -> None:
    sql_all = pgd.compile(
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(
            Guest.peanut_points.to(StageGuestFeed.peanut_points),
            where=StageGuestFeed.peanut_points > 0,
        )
        .when_matched_delete(where=StageGuestFeed.peanut_points < 0)
        .when_matched_do_nothing()
        .when_matched_do_nothing(where=StageGuestFeed.peanut_points == 0)
        .when_not_matched_insert(
            by_name=True,
            where=StageGuestFeed.peanut_points >= 0,
        )
        .when_not_matched_do_nothing(where=StageGuestFeed.peanut_points < 0)
        .when_not_matched_by_source_delete(where=Guest.peanut_points == 0)
        .when_not_matched_by_source_update(
            Guest.peanut_points.to(pgd.lit(0)),
            first_name=Guest.last_name,
            where=Guest.peanut_points > 0,
        )
        .when_not_matched_by_source_do_nothing()
        .when_not_matched_by_source_do_nothing(where=Guest.peanut_points < 0)
        .returning(pgd.fn.merge_action(), Guest.email)
    ).sql
    assert "WHEN MATCHED AND s.peanut_points > $1 THEN" in sql_all
    assert "WHEN MATCHED AND s.peanut_points < $2 THEN\n  DELETE" in sql_all
    assert "WHEN MATCHED THEN\n  DO NOTHING" in sql_all
    assert "WHEN MATCHED AND s.peanut_points = $3 THEN\n  DO NOTHING" in sql_all
    assert "WHEN NOT MATCHED AND s.peanut_points >= $4 THEN\n  INSERT" in sql_all
    assert "WHEN NOT MATCHED AND s.peanut_points < $5 THEN\n  DO NOTHING" in sql_all
    assert "WHEN NOT MATCHED BY SOURCE AND t.peanut_points = $6 THEN\n  DELETE" in sql_all
    assert (
        "WHEN NOT MATCHED BY SOURCE AND t.peanut_points > $7 THEN\n"
        "  UPDATE SET\n"
        "    peanut_points = $8,\n"
        "    first_name = t.last_name" in sql_all
    )
    assert "WHEN NOT MATCHED BY SOURCE THEN\n  DO NOTHING" in sql_all
    assert "WHEN NOT MATCHED BY SOURCE AND t.peanut_points < $9 THEN\n  DO NOTHING" in sql_all

    with pytest.raises(pgd.errors.UnsafeDmlError, match="WHEN NOT MATCHED BY SOURCE DELETE"):
        pgd.compile(
            pgd.merge(Guest)
            .using(StageGuestFeed)
            .on(Guest.email)
            .when_not_matched_by_source_delete()
        )
    with pytest.raises(pgd.errors.UnsafeDmlError, match="WHEN NOT MATCHED BY SOURCE UPDATE"):
        pgd.compile(
            pgd.merge(Guest)
            .using(StageGuestFeed)
            .on(Guest.email)
            .when_not_matched_by_source_update(Guest.peanut_points.to(0))
        )
    sql_uncond = pgd.compile(
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_not_matched_by_source_delete()
        .allow_full_table(reason="full feed sync")
    ).sql
    assert "WHEN NOT MATCHED BY SOURCE THEN\n  DELETE" in sql_uncond

    with pytest.raises(
        pgd.errors.QueryBuildError,
        match=r"when_not_matched_by_source_update cannot reference source column",
    ):
        pgd.merge(Guest).using(StageGuestFeed).on(Guest.email).when_not_matched_by_source_update(
            first_name=StageGuestFeed.first_name
        )


@pytest.mark.parametrize(
    ("bad_source", "expected_type"),
    [
        (pgd.unnest(email=["a@herd.org"]), "UnnestSource"),
        ("stage_guest_feed", "str"),
        (42, "int"),
        (pgd.Table, "TableMeta"),
        (
            StageGuestFeed(
                email="a@herd.org",
                first_name="A",
                last_name="B",
                species_type_id=Species.SAVANNA,
            ),
            "StageGuestFeed",
        ),
    ],
)
def test_merge_using_rejects_unsupported_sources_eagerly(
    bad_source: object, expected_type: str
) -> None:
    with pytest.raises(
        pgd.errors.QueryBuildError,
        match=(
            rf"Merge\.using\(\.\.\.\) expects a pg\.Table subclass, Select, or CTE, "
            rf"got {expected_type}"
        ),
    ):
        pgd.merge(Guest).using(bad_source)  # ty: ignore[no-matching-overload]


def test_merge_sparse_unset_and_custom_type_unnest_casts() -> None:
    import importlib

    from pgdorm.query import UnnestSource
    from tests.test_support.dorm import Room, RoomCategoryType
    from tests.test_support.model_fixtures import SoftDeleteNote, VectorDoc

    frozendict_cls = importlib.import_module("pgdorm._compat").frozendict

    # 1. Sparse Merge.using_rows() omits column with UNSET default -> binds NULL without crashing
    m_sparse = pgd.compile(
        pgd.merge(SoftDeleteNote)
        .using_rows(
            [
                SoftDeleteNote(body="a"),
                SoftDeleteNote(soft_delete_note_id=2, body="b"),
            ]
        )
        .on(SoftDeleteNote.soft_delete_note_id)
        .when_matched_update(by_name=True)
    )
    assert "FROM unnest(" in m_sparse.sql
    assert m_sparse.params[1] == [None, 2]

    # 2. Custom-type (oid == 0) UNNEST casts emitted across update_many, merge.using_rows, unnest
    v1 = VectorDoc(
        vector_doc_id=1, embedding="[0.1,0.2,0.3,0.4,0.5,0.6,0.7,0.8]", bounds="((0,0),(1,1))"
    )
    um = pgd.compile(pgd.update_many(VectorDoc, [v1], fields=[VectorDoc.embedding]))
    assert "cast($2 AS vector(8)[])" in um.sql

    mr = pgd.compile(
        pgd.merge(VectorDoc)
        .using_rows([v1])
        .on(VectorDoc.vector_doc_id)
        .when_matched_update(by_name=True)
    )
    assert "cast($2 AS vector(8)[])" in mr.sql
    assert "cast($3 AS geometry(Polygon, 4326)[])" in mr.sql

    u_custom = UnnestSource(
        columns=frozendict_cls({"id": (1,), "tag": ("a.b",)}),
        col_types=frozendict_cls({"id": "int8", "tag": "custom:ltree"}),
    )
    q_u = pgd.compile(pgd.select(u_custom))
    assert "unnest($1, cast($2 AS ltree[]))" in q_u.sql

    # 3. Array-column rows fall back cleanly to VALUES in merge.using_rows and insert_many
    rm = Room(
        dormitory_id=1,
        number="101",
        room_category_type_id=RoomCategoryType.BUNK,
        floor=1,
        max_weight_kg=5000,
        max_guests=2,
        amenities=["hay"],
    )
    m_arr = pgd.compile(
        pgd.merge(Room).using_rows([rm]).on(Room.number).when_matched_update(by_name=True)
    )
    assert "VALUES\n" in m_arr.sql
    im_arr = pgd.compile(pgd.insert(Room).values([rm]))
    assert "VALUES (" in im_arr.sql

    # 4. Merge using Select (table-rooted and scalar select_expr) remaps aliases cleanly
    sub_feed = pgd.select(StageGuestFeed).columns(StageGuestFeed.email, StageGuestFeed.first_name)
    m_sub = pgd.compile(
        pgd.merge(Guest)
        .using(sub_feed)
        .on(Guest.email)
        .when_matched_update(first_name=StageGuestFeed.first_name)
    )
    assert "first_name = s.first_name" in m_sub.sql
    m_scalar_sub = pgd.compile(
        pgd.merge(Guest)
        .using(
            pgd.select_expr(
                pgd.lit("a@herd.org").alias("email"), pgd.lit("Ada").alias("first_name")
            )
        )
        .on(Guest.email)
        .when_matched_update(by_name=True)
    )
    assert "first_name = s.first_name" in m_scalar_sub.sql


def test_merge_not_matched_by_source_scopes_sti_and_default_filter_and_coverage() -> None:
    from pgdorm.testing import inspect_coverage
    from tests.test_support.model_fixtures import (
        ReadParityCardPay,
        SoftDeleteCardPay,
        SoftDeleteNote,
    )

    with pytest.raises(pgd.errors.QueryBuildError):
        pgd.merge(SoftDeleteNote).unfiltered(reason="   ")

    # 1. STI variant only (with on_never + allow_full_table)
    feed_sti = pgd.select_expr(pgd.lit("R1").alias("ref"))
    m_sti = (
        pgd.merge(ReadParityCardPay)
        .using(feed_sti)
        .on_never()
        .when_not_matched_by_source_delete()
        .allow_full_table(reason="sync STI variant")
    )
    sql_sti = pgd.compile(m_sti).sql
    assert "ON FALSE" in sql_sti
    assert (
        "WHEN NOT MATCHED BY SOURCE AND t.read_parity_kind_type_id = $2 THEN\n  DELETE" in sql_sti
    )
    probe_sti = inspect_coverage(m_sti).probe_sql
    assert probe_sti is not None
    assert "t.read_parity_kind_type_id = $2" in probe_sti

    # 2. __default_filter__ only (filtered vs .unfiltered(reason=...))
    feed_note = pgd.select_expr(
        pgd.lit(1).alias("soft_delete_note_id"), pgd.lit("hi").alias("body")
    )
    m_df = (
        pgd.merge(SoftDeleteNote)
        .using(feed_note)
        .on(SoftDeleteNote.soft_delete_note_id)
        .when_not_matched_by_source_update(
            SoftDeleteNote.body.to("archived"),
            where=(SoftDeleteNote.body == "a") | (SoftDeleteNote.body == "b"),
        )
    )
    sql_df = pgd.compile(m_df).sql
    assert (
        "WHEN NOT MATCHED BY SOURCE AND (t.body = $3 OR t.body = $4) AND t.deleted_at IS NULL THEN"
        in sql_df
    )
    probe_df = inspect_coverage(m_df).probe_sql
    assert probe_df is not None
    assert "t.deleted_at IS NULL" in probe_df

    sql_unf = pgd.compile(m_df.unfiltered(reason="reconcile soft-deleted notes")).sql
    assert "deleted_at IS NULL" not in sql_unf

    # 3. Combined STI + __default_filter__ with .unfiltered(reason=...) keeps STI discriminator!
    feed_both = pgd.select_expr(pgd.lit("C1").alias("ref"))
    m_both_unf = (
        pgd.merge(SoftDeleteCardPay)
        .using(feed_both)
        .on(SoftDeleteCardPay.ref)
        .when_matched_do_nothing()
        .when_not_matched_by_source_delete(where=SoftDeleteCardPay.ref.is_not_null())
        .unfiltered(reason="purge soft-deleted card rows too")
    )
    sql_both_unf = pgd.compile(m_both_unf).sql
    assert "deleted_at IS NULL" not in sql_both_unf
    assert "t.read_parity_kind_type_id = $2" in sql_both_unf
    assert (
        "WHEN NOT MATCHED BY SOURCE AND t.ref IS NOT NULL AND t.read_parity_kind_type_id = $3 THEN"
        in sql_both_unf
    )
    probe_both_unf = inspect_coverage(m_both_unf).probe_sql
    assert probe_both_unf is not None
    assert "deleted_at IS NULL" not in probe_both_unf
    assert "t.read_parity_kind_type_id =" in probe_both_unf
