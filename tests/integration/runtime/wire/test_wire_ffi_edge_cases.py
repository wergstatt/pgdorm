import asyncio
import dataclasses
import os
import struct
import sys
from datetime import date

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Dormitory, Room, RoomCategory


def _dorm(code: str) -> Dormitory:
    return Dormitory(
        code=code,
        name="Savannah Wing",
        city="Nairobi",
        country="KE",
        timezone="Africa/Nairobi",
        opened_on=date(2024, 1, 1),
    )


def _room(dorm_id: int, number: str, amenities: object) -> Room:
    return Room(
        dormitory_id=dorm_id,
        number=number,
        floor=1,
        room_category_type_id=RoomCategory.POD,
        max_guests=2,
        amenities=amenities,  # ty: ignore[invalid-argument-type]
    )


def _pg_msg(tag: bytes, payload: bytes) -> bytes:
    return tag + struct.pack("!I", len(payload) + 4) + payload


async def _serve_pg17_version(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    try:
        hdr = await reader.readexactly(8)
        msg_len = struct.unpack("!I", hdr[:4])[0]
        if msg_len > 8:
            await reader.readexactly(msg_len - 8)
        writer.write(_pg_msg(b"R", struct.pack("!I", 0)))
        writer.write(_pg_msg(b"S", b"server_version\x0017.2\x00"))
        writer.write(_pg_msg(b"Z", b"I"))
        await writer.drain()
    finally:
        writer.close()
        await writer.wait_closed()


@pytest.mark.integration
async def test_unnest_array_columns_preserve_rows_and_empty_shape(dorm_db: TestDB) -> None:
    p1, p2 = pgd.Point(1.0, 2.0), pgd.Point(3.0, 4.0)
    async with dorm_db.transaction() as tx:
        dorm_id = await tx.scalar(
            pgd.insert(Dormitory).values(_dorm("SAV1")).returning(Dormitory.dormitory_id)
        )
        assert dorm_id is not None
        await tx.copy_in(
            Room,
            [
                _room(dorm_id, "R101", ["init"]),
                _room(dorm_id, "R102", ["old"]),
                _room(dorm_id, "R103", []),
            ],
        )

        # 1. Ragged text[] rows: VALUES fallback avoids ragged-array codec error and 2D flattening.
        base_u = pgd.unnest(code=["R101", "R102"], tags=["x", "y"])
        pg_type_cls = type(base_u.column_types[0])
        u_ragged = dataclasses.replace(
            base_u,
            column_types=(pg_type_cls.parse("text"), pg_type_cls.parse("text[]")),
            column_arrays=(("R101", "R102"), (["x", "y"], ["z"])),
        )
        async with dorm_db.trace() as tr:
            ragged_rows = await tx.all(
                pgd.select(u_ragged)
                .columns(u_ragged.code, u_ragged.tags, u_ragged.ord)
                .order_by(u_ragged.ord)
            )
        assert ragged_rows == [("R101", ["x", "y"], 1), ("R102", ["z"], 2)]
        assert any("(VALUES " in st.sql for fl in tr.events for st in fl.statements)

        # 2. NULL text[] + point[] text-format-leaf array rows preserve per-row shapes cleanly.
        u_mixed = dataclasses.replace(
            pgd.unnest(code=["R101", "R102"], tags=["x", "y"], pts=["(0,0)", "(0,0)"]).as_("mixed"),
            column_types=(
                pg_type_cls.parse("text"),
                pg_type_cls.parse("text[]"),
                pg_type_cls.parse("point[]"),
            ),
            column_arrays=(
                ("R101", "R102"),
                (["u1", "u2"], None),
                ([str(p1), str(p2)], [str(p2)]),
            ),
        )
        mixed_rows = await tx.all(
            pgd.select(u_mixed)
            .columns(u_mixed.code, u_mixed.tags, u_mixed.pts, u_mixed.ord)
            .order_by(u_mixed.ord)
        )
        assert mixed_rows == [
            ("R101", ["u1", "u2"], '{"(1,2)","(3,4)"}', 1),
            ("R102", None, '{"(3,4)"}', 2),
        ]

        # 3. Rectangular 2D text[] rows in JOIN and UPDATE FROM against Dormitory Room.amenities.
        u_rect = dataclasses.replace(
            base_u.as_("r"),
            column_types=(pg_type_cls.parse("text"), pg_type_cls.parse("text[]")),
            column_arrays=(("R101", "R102"), (["k1", "k2"], ["m1", "m2"])),
        )
        joined = await tx.all(
            pgd.select(Room)
            .join(u_rect, on=Room.number == u_rect.code)
            .columns(Room.number, u_rect.tags, u_rect.ord)
            .order_by(u_rect.ord)
        )
        assert joined == [("R101", ["k1", "k2"], 1), ("R102", ["m1", "m2"], 2)]

        updated = await tx.all(
            pgd.update(Room)
            .set(amenities=u_rect.tags)
            .from_(u_rect)
            .where(Room.number == u_rect.code)
            .returning(Room.number, Room.amenities)
        )
        assert sorted(updated) == [("R101", ["k1", "k2"]), ("R102", ["m1", "m2"])]

        # 4. Zero-row array-column UNNEST emits WHERE FALSE derived relation cleanly.
        u_empty = dataclasses.replace(
            u_ragged.as_("e"),
            column_arrays=((), ()),
        )
        async with dorm_db.trace() as tr_empty:
            empty_rows = await tx.all(
                pgd.select(u_empty).columns(u_empty.code, u_empty.tags, u_empty.ord)
            )
        assert empty_rows == []
        assert any("WHERE FALSE" in st.sql for fl in tr_empty.events for st in fl.statements)
        deleted = await tx.all(
            pgd.delete(Room)
            .using(u_empty)
            .where(Room.number == u_empty.code)
            .returning(Room.number)
        )
        assert deleted == []


@pytest.mark.integration
async def test_tuple_array_parameters_and_invalid_type_rejection(dorm_db: TestDB) -> None:
    async with dorm_db.transaction() as tx:
        dorm_id = await tx.scalar(
            pgd.insert(Dormitory).values(_dorm("SAV2")).returning(Dormitory.dormitory_id)
        )
        assert dorm_id is not None
        row = await tx.one(
            pgd.insert(Room)
            .values(_room(dorm_id, "R201", ("alpha", "beta")))
            .returning(Room.number, Room.amenities)
        )
        assert row == ("R201", ["alpha", "beta"])

        n = await tx.copy_in(Room, [_room(dorm_id, "R202", ("one", "two"))])
        assert n == 1

        with pytest.raises(TypeError, match="expected list or tuple"):
            await tx.execute(pgd.insert(Room).values(_room(dorm_id, "R203", "not_a_list")))
        with pytest.raises(TypeError, match="expected list or tuple"):
            await tx.execute(pgd.insert(Room).values(_room(dorm_id, "R204", b"raw_bytes")))


@pytest.mark.integration
async def test_execute_ddl_error_attaches_sql_and_unsupported_server_attrs(
    dorm_db: TestDB,
) -> None:
    with pytest.raises(pgd.PostgresError) as exc_info:
        await pgdm.apply_ddl(
            dorm_db,
            pgdm.DropColumn(table="nonexistent_ddl_err_tbl", column="id"),
            schema="core",
        )
    err = exc_info.value
    assert err.sqlstate == "42P01"
    assert err.sql is not None
    assert "ALTER TABLE" in err.sql

    server = await asyncio.start_server(_serve_pg17_version, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        with pytest.raises(pgd.PostgresError) as ver_exc:
            await pgd.Pool.connect(
                f"postgresql://u@127.0.0.1:{port}/db?sslmode=disable", max_size=1
            )
        ver_err = ver_exc.value
        assert ver_err.sqlstate == "0A000"
        assert "18" in ver_err.message
        assert ver_err.detail is None
        assert ver_err.hint is None
        assert ver_err.schema_name is None
        assert ver_err.sql is None
        assert ver_err.position is None
        assert ver_err.stmt_index is None
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.integration
async def test_rust_trace_recorder_multi_pool_and_lazy_trace_import(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    p1 = await pgd.Pool.connect(
        dorm_db.dsn, max_size=1, search_path=dorm_db.schema, pool_mode=pg_info.pool_mode
    )
    p2 = await pgd.Pool.connect(
        dorm_db.dsn, max_size=1, search_path=dorm_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        # Warm _trace via public p1.trace() and verify multi-pool TraceRecorder filtering.
        async with p1.trace() as warm_tr:
            recorder_cls = type(warm_tr._recorder)
        cvar = sys.modules["pgdorm.runtime._primitives._trace"]._ACTIVE_TRACES
        rec_both = recorder_cls([p1._engine, p2._engine])
        rec_p1 = recorder_cls(p1._engine)
        rec_none = recorder_cls([])
        rec_all = recorder_cls(None)
        token = cvar.set((rec_both, rec_p1, rec_none, rec_all))
        try:
            assert await p1.one(pgd.select_expr(pgd.lit(1))) == (1,)
            assert await p2.one(pgd.select_expr(pgd.lit(2))) == (2,)
        finally:
            cvar.reset(token)
        assert len(rec_both.snapshot()) == 2
        assert len(rec_p1.snapshot()) == 1
        assert len(rec_none.snapshot()) == 0
        assert len(rec_all.snapshot()) == 2
    finally:
        await p1.close()
        await p2.close()

    # Untraced live query execution must never eagerly import optional dependencies.
    script = (
        "import asyncio, sys, pgdorm as pg\n"
        f"dsn, sp = {dorm_db.dsn!r}, {dorm_db.schema!r}\n"
        "async def run():\n"
        "    async with await pg.Pool.connect(dsn, max_size=1, search_path=sp) as p:\n"
        "        assert await p.one(pg.select_expr(pg.lit(7))) == (7,)\n"
        "    for mod in ('pydantic', 'pydantic_core', 'cyclopts', 'pytest', "
        "'testcontainers', 'xml.etree.ElementTree'):\n"
        "        assert mod not in sys.modules, f'{mod} imported eagerly'\n"
        "asyncio.run(run())\n"
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        script,
        env=dict(os.environ),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out_b, err_b = await proc.communicate()
    assert proc.returncode == 0, f"stderr={err_b.decode()}\nstdout={out_b.decode()}"
