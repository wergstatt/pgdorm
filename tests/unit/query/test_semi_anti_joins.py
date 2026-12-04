import pytest

import pgdorm as pg


class SemiDorm(pg.Table):
    semi_dorm_id: pg.Col[int] = pg.pk()
    name: pg.Col[str]


class SemiRoom(pg.Table):
    semi_room_id: pg.Col[int] = pg.pk()
    semi_dorm_id: pg.Col[int] = pg.fk(SemiDorm.semi_dorm_id, on_delete=pg.enums.OnDelete.CASCADE)
    code: pg.Col[str]


class SemiGuest(pg.Table):
    semi_guest_id: pg.Col[int] = pg.pk()
    email: pg.Col[str]


class SemiBooking(pg.Table):
    semi_booking_id: pg.Col[int] = pg.pk()
    semi_room_id: pg.Col[int] = pg.fk(SemiRoom.semi_room_id, on_delete=pg.enums.OnDelete.RESTRICT)
    semi_guest_id: pg.Col[int | None] = pg.fk(
        SemiGuest.semi_guest_id, on_delete=pg.enums.OnDelete.SET_NULL
    )
    active: pg.Col[bool] = pg.col(default=True)


class SemiTransfer(pg.Table):
    semi_transfer_id: pg.Col[int] = pg.pk()
    from_semi_room_id: pg.Col[int] = pg.fk(
        SemiRoom.semi_room_id, on_delete=pg.enums.OnDelete.RESTRICT
    )
    to_semi_room_id: pg.Col[int] = pg.fk(
        SemiRoom.semi_room_id, on_delete=pg.enums.OnDelete.RESTRICT
    )


class SemiUnindexedNote(pg.Table):
    semi_unindexed_note_id: pg.Col[int] = pg.pk()
    semi_room_id: pg.Col[int] = pg.fk(
        SemiRoom.semi_room_id, on_delete=pg.enums.OnDelete.CASCADE, auto_index=False
    )
    body: pg.Col[str]


class SemiNode(pg.Table):
    semi_node_id: pg.Col[int] = pg.pk()
    parent_semi_node_id: pg.Col[int | None] = pg.self_fk(on_delete=pg.enums.OnDelete.SET_NULL)
    label: pg.Col[str]


class SemiCompParent(pg.Table):
    semi_comp_parent_id: pg.Col[int] = pg.pk()
    tenant_id: pg.Col[int]
    item_id: pg.Col[int]
    title: pg.Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.tenant_id, cls.item_id),)


class SemiCompChild(pg.Table):
    semi_comp_child_id: pg.Col[int] = pg.pk()
    tenant_id: pg.Col[int]
    item_id: pg.Col[int]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.ForeignKey(
                (cls.tenant_id, cls.item_id),
                (SemiCompParent.tenant_id, SemiCompParent.item_id),
                on_delete=pg.enums.OnDelete.CASCADE,
            ),
        )


@pytest.mark.unit
def test_semi_and_anti_join_compile_to_indented_exists() -> None:
    q_semi = pg.compile(
        pg.select(SemiRoom).semi_join(SemiBooking, where=SemiBooking.active.is_true())
    )
    assert q_semi.sql == (
        "SELECT semi_room_id, semi_dorm_id, code\n"
        "FROM semi_room\n"
        "WHERE EXISTS (\n"
        "  SELECT 1\n"
        "  FROM semi_booking\n"
        "  WHERE semi_booking.semi_room_id = semi_room.semi_room_id"
        " AND semi_booking.active IS TRUE\n"
        ")"
    )

    q_anti = pg.compile(pg.select(SemiGuest).anti_join(SemiBooking))
    assert q_anti.sql == (
        "SELECT semi_guest_id, email\n"
        "FROM semi_guest\n"
        "WHERE NOT EXISTS (\n"
        "  SELECT 1\n"
        "  FROM semi_booking\n"
        "  WHERE semi_booking.semi_guest_id = semi_guest.semi_guest_id\n"
        ")"
    )


@pytest.mark.unit
def test_semi_join_reverse_direction_via_on_multihop_composite_and_alias() -> None:
    # Child -> parent direction
    q_rev = pg.compile(pg.select(SemiBooking).semi_join(SemiRoom, where=SemiRoom.code == "A1"))
    assert (
        "WHERE semi_room.semi_room_id = semi_booking.semi_room_id AND semi_room.code = $1"
        in q_rev.sql
    )

    # Disambiguation with via=
    q_via = pg.compile(
        pg.select(SemiRoom).semi_join(SemiTransfer, via=SemiTransfer.from_semi_room_id)
    )
    assert "semi_transfer.from_semi_room_id = semi_room.semi_room_id" in q_via.sql

    # Custom predicate with on= and CTE-rooted Select
    room_cte = pg.cte("room_cte", pg.select(SemiRoom).columns(SemiRoom.semi_room_id))
    q_cte = pg.compile(
        pg.with_(
            room_cte,
            query=pg.select(room_cte).semi_join(
                SemiBooking, on=SemiBooking.semi_room_id == room_cte.col("semi_room_id", int)
            ),
        )
    )
    assert "EXISTS (\n    SELECT 1\n    FROM semi_booking" in q_cte.sql or (
        "WHERE EXISTS (\n  SELECT 1\n  FROM semi_booking" in q_cte.sql
    )

    # Multi-hop outer join + semi_join + join_cte coverage
    q_hop = pg.compile(
        pg.select(SemiDorm)
        .join(SemiRoom)
        .join_cte(room_cte, SemiRoom.semi_room_id, room_cte.col("semi_room_id", int))
        .semi_join(SemiBooking)
    )
    assert "semi_booking.semi_room_id = semi_room.semi_room_id" in q_hop.sql

    # Composite FK correlation
    q_comp = pg.compile(pg.select(SemiCompParent).semi_join(SemiCompChild))
    assert (
        "semi_comp_child.tenant_id = semi_comp_parent.tenant_id "
        "AND semi_comp_child.item_id = semi_comp_parent.item_id"
    ) in q_comp.sql

    # CTE target is rejected with TypeError
    with pytest.raises(TypeError, match="only joins schema Tables"):
        pg.select(SemiRoom).semi_join(room_cte)  # ty: ignore[invalid-argument-type]

    # Self semi-join requires alias
    with pytest.raises(pg.QueryBuildError, match=r"requires Table\.alias"):
        pg.select(SemiNode).semi_join(SemiNode)

    child = SemiNode.alias("child")
    q_self = pg.compile(pg.select(SemiNode).anti_join(child, via=child.parent_semi_node_id))
    assert (
        "FROM semi_node AS child\n  WHERE child.parent_semi_node_id = semi_node.semi_node_id"
        in q_self.sql
    )


@pytest.mark.unit
def test_semi_join_enforces_fk_index_lint_and_chaining() -> None:
    with pytest.raises(pg.JoinLintError, match="unindexed FK"):
        pg.compile(pg.select(SemiRoom).semi_join(SemiUnindexedNote))

    q_ok = pg.compile(
        pg.select(SemiRoom)
        .semi_join(SemiUnindexedNote)
        .anti_join(SemiBooking)
        .allow_seq_scan(reason="small note table")
    )
    assert "EXISTS (\n  SELECT 1\n  FROM semi_unindexed_note" in q_ok.sql
    assert "NOT EXISTS (\n  SELECT 1\n  FROM semi_booking" in q_ok.sql
