"""Unit tests for compile-time duplicate source/join alias guardrails across SELECT and DML."""

import pytest

import pgdorm as pgd
from tests.test_support.dorm import Guest, Region, Room

pytestmark = pytest.mark.unit


def test_select_rejects_duplicate_unnest_lateral_cte_and_table_aliases() -> None:
    u1 = pgd.unnest(gid=[1, 2])
    u2 = pgd.unnest(pts=[10, 20])
    c_reg = pgd.cte("active_regions", pgd.select(Region).columns(Region.region_id))

    # 1. Two default-aliased UnnestSource joins ("u").
    with pytest.raises(
        pgd.errors.QueryBuildError, match=r"Duplicate join alias.*UnnestSource\.as_"
    ):
        (
            pgd.select(Guest)
            .join(u1, on=Guest.guest_id == u1.gid)
            .join(u2, on=Guest.peanut_points == u2.pts)
        )

    # 2. UnnestSource colliding with root Table name or root UnnestSource.
    u_shadow = pgd.unnest(gid=[1]).as_("guest")
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Duplicate join alias 'guest'"):
        pgd.select(Guest).join(u_shadow, on=Guest.guest_id == u_shadow.gid)
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Duplicate join alias 'u'"):
        pgd.select(u1).join(u2, on=u1.gid == u2.pts)

    # 3. Duplicate LATERAL alias and LATERAL colliding with root Table.
    lat_a = pgd.lateral(pgd.select(Room).where(Room.room_id == 1), alias="lat_room")
    lat_b = pgd.lateral(pgd.select(Room).where(Room.room_id == 2), alias="lat_room")
    with pytest.raises(
        pgd.errors.QueryBuildError, match=r"Duplicate join alias 'lat_room'.*pg\.lateral"
    ):
        pgd.select(Guest).join_lateral(lat_a).join_lateral(lat_b)

    lat_shadow = pgd.lateral(pgd.select(Room), alias="guest")
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Duplicate join alias 'guest'"):
        pgd.select(Guest).join_lateral(lat_shadow)

    # 4. Duplicate CTE join via both join_cte() and join(cte, on=...), and CTE-rooted self-join.
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Duplicate join alias 'active_regions'"):
        (
            pgd.select(Region)
            .join_cte(c_reg, Region.region_id, c_reg[Region.region_id])
            .join_cte(c_reg, Region.parent_region_id, c_reg[Region.region_id])
        )
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Duplicate join alias 'active_regions'"):
        (
            pgd.select(Region)
            .join(c_reg, on=Region.region_id == c_reg[Region.region_id])
            .join(c_reg, on=Region.parent_region_id == c_reg[Region.region_id])
        )
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Duplicate join alias 'active_regions'"):
        pgd.select(c_reg).join_cte(c_reg, c_reg[Region.region_id], c_reg[Region.region_id])

    # 5. Disambiguated aliases compile cleanly.
    u_a = pgd.unnest(gid=[1]).as_("u_a")
    u_b = pgd.unnest(pts=[5]).as_("u_b")
    lat_c = pgd.lateral(pgd.select(Room).where(Room.room_id == 1), alias="lat_b")
    ok_sel = pgd.compile(
        pgd.select(Guest)
        .join(u_a, on=Guest.guest_id == u_a.gid)
        .join(u_b, on=Guest.peanut_points == u_b.pts)
        .join_lateral(lat_a)
        .join_lateral(lat_c)
    )
    assert "AS u_a(" in ok_sel.sql
    assert "AS u_b(" in ok_sel.sql
    assert "AS lat_room" in ok_sel.sql
    assert "AS lat_b" in ok_sel.sql

    # 6. Table-less scalar SELECT skips source qualifiers and rejects semi_join cleanly.
    with pytest.raises(TypeError, match="table-less Select"):
        pgd.select_expr(pgd.lit(1)).semi_join(Guest)


def test_update_from_and_delete_using_reject_duplicate_and_target_aliases() -> None:
    u1 = pgd.unnest(gid=[1])
    u2 = pgd.unnest(pts=[50])
    c_reg = pgd.cte("c_reg", pgd.select(Region).columns(Region.region_id))

    # UPDATE ... FROM collisions: duplicate unnest, target table shadow, duplicate CTE, target self.
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Duplicate FROM/USING alias 'u'"):
        pgd.compile(
            pgd.update(Guest)
            .set(peanut_points=u2.pts)
            .from_(u1, u2)
            .where(Guest.guest_id == u1.gid)
        )
    u_shadow = pgd.unnest(gid=[1], pts=[50]).as_("guest")
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Duplicate FROM/USING alias 'guest'"):
        pgd.compile(
            pgd.update(Guest)
            .set(peanut_points=u_shadow.pts)
            .from_(u_shadow)
            .where(Guest.guest_id == u_shadow.gid)
        )
    with pytest.raises(
        pgd.errors.QueryBuildError, match=r"Duplicate FROM/USING alias 'guest'.*Table\.alias"
    ):
        pgd.compile(pgd.update(Guest).set(peanut_points=1).from_(Guest).where(Guest.guest_id == 1))
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Duplicate FROM/USING alias 'c_reg'"):
        pgd.compile(
            pgd.update(Guest)
            .set(peanut_points=1)
            .from_(c_reg, c_reg)
            .where(Guest.guest_id == c_reg[Region.region_id])
        )

    # DELETE ... USING collisions: duplicate unnest, target table self, target alias shadow.
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Duplicate FROM/USING alias 'u'"):
        pgd.compile(pgd.delete(Guest).using(u1, u2).where(Guest.guest_id == u1.gid))
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Duplicate FROM/USING alias 'guest'"):
        pgd.compile(pgd.delete(Guest).using(Guest).where(Guest.guest_id == 1))
    with pytest.raises(pgd.errors.QueryBuildError, match=r"Duplicate FROM/USING alias 'guest'"):
        pgd.compile(pgd.delete(Guest).using(u_shadow).where(Guest.guest_id == u_shadow.gid))

    # Disambiguated FROM/USING aliases compile cleanly.
    g_src = Guest.alias("g_src")
    u_a = pgd.unnest(gid=[1]).as_("u_a")
    u_b = pgd.unnest(pts=[50]).as_("u_b")
    ok_upd = pgd.compile(
        pgd.update(Guest)
        .set(peanut_points=u_b.pts)
        .from_(u_a, u_b, g_src)
        .where((Guest.guest_id == u_a.gid) & (Guest.email == g_src.email))
    )
    assert "AS u_a(" in ok_upd.sql
    assert "AS u_b(" in ok_upd.sql
    assert "desk.guest AS g_src" in ok_upd.sql
