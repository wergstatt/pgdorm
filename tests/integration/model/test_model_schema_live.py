"""Live PostgreSQL integration tests for model-schema ergonomics and defaults."""

import json
from dataclasses import dataclass

import psycopg
from pydantic import TypeAdapter

import pgdorm as pgd
from pgdorm.enums import JsonMode
from pgdorm.testing import TestDB
from tests.test_support.model_schema_fixtures import (
    ExternalDoc,
    ExternalDocNote,
    ModelAlias,
    PlainDefaultTask,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class ExternalDocWithNotes:
    external_doc_id: int
    _version: int
    notes: list[ExternalDocNote]


@dataclass(frozen=True, kw_only=True, slots=True)
class ExternalDocNoteWithDoc:
    external_doc_note_id: int
    body: str
    docs: list[ExternalDoc]


async def test_read_only_leading_underscore_column_read_alias_include_and_json(
    pg_db: TestDB,
) -> None:
    async with await psycopg.AsyncConnection.connect(
        pg_db.dsn, autocommit=True, prepare_threshold=None
    ) as conn:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS ext")
        await conn.execute(
            "CREATE TABLE ext.external_doc "
            "(external_doc_id bigint PRIMARY KEY, _version bigint NOT NULL)"
        )
        await conn.execute(
            "INSERT INTO ext.external_doc (external_doc_id, _version) VALUES (1, 2), (2, 5)"
        )
    await pg_db.create_all(ExternalDocNote)
    await pg_db.insert(ExternalDocNote(external_doc_id=1, body="first"))

    rows = await pg_db.all(
        pgd.select(ExternalDoc)
        .order_by(ExternalDoc.external_doc_id.asc())
        .allow_seq_scan(reason="tiny read-only underscore-column test table")
    )
    assert rows == [
        ExternalDoc(external_doc_id=1, _version=2),
        ExternalDoc(external_doc_id=2, _version=5),
    ]
    assert rows[0]._version == 2

    # Aliased query
    d = ExternalDoc.alias("d")
    aliased_rows = await pg_db.all(
        pgd.select(d)
        .where(d._version == 2)
        .allow_seq_scan(reason="tiny read-only underscore-column alias test")
    )
    assert aliased_rows == [ExternalDoc(external_doc_id=1, _version=2)]

    # include() with ExternalDoc as parent AND as included child
    docs_with_notes = await pg_db.all(
        pgd.select(ExternalDoc)
        .where(ExternalDoc.external_doc_id == 1)
        .include(
            ExternalDocNote,
            on=ExternalDocNote.external_doc_id == ExternalDoc.external_doc_id,
            alias="notes",
        )
        .into(ExternalDocWithNotes)
        .allow_seq_scan(reason="tiny include underscore-column parent test")
    )
    assert len(docs_with_notes) == 1
    assert docs_with_notes[0]._version == 2
    assert [n.body for n in docs_with_notes[0].notes] == ["first"]

    notes_with_docs = await pg_db.all(
        pgd.select(ExternalDocNote)
        .include(
            ExternalDoc,
            on=ExternalDoc.external_doc_id == ExternalDocNote.external_doc_id,
            alias="docs",
        )
        .into(ExternalDocNoteWithDoc)
        .allow_seq_scan(reason="tiny include underscore-column child test")
    )
    assert len(notes_with_docs) == 1
    assert notes_with_docs[0].body == "first"
    assert notes_with_docs[0].docs == [ExternalDoc(external_doc_id=1, _version=2)]

    # JSON (SERVER and CLIENT) + Pydantic serialization
    for mode in (JsonMode.SERVER, JsonMode.CLIENT):
        payload = await pg_db.json(
            pgd.select(ExternalDoc)
            .where(ExternalDoc.external_doc_id == 1)
            .allow_seq_scan(reason="tiny json underscore-column test"),
            mode=mode,
        )
        assert json.loads(payload) == [{"external_doc_id": 1, "_version": 2}]

    assert TypeAdapter(ExternalDoc).dump_python(rows[0]) == {
        "external_doc_id": 1,
        "_version": 2,
    }


async def test_table_with_alias_column_self_joins_via_top_level_alias(pg_db: TestDB) -> None:
    await pg_db.create_all(ModelAlias)
    await pg_db.insert(
        [
            ModelAlias(alias="champion", target_version=3),
            ModelAlias(alias="prod", target_version=3),
            ModelAlias(alias="staging", target_version=4),
        ]
    )

    other = pgd.alias(ModelAlias, "other")
    pairs = await pg_db.all(
        pgd.select(ModelAlias)
        .join(
            other,
            on=(
                (ModelAlias.target_version == other.target_version)
                & (ModelAlias.alias < other.alias)
            ),
        )
        .columns(ModelAlias.alias.alias("lhs"), other.alias.alias("rhs"))
        .allow_seq_scan(reason="tiny self-join alias-column test")
    )
    assert pairs == [("champion", "prod")]


async def test_plain_column_default_persists_in_pg_catalog_and_insert(pg_db: TestDB) -> None:
    await pg_db.create_all(PlainDefaultTask)
    inserted = await pg_db.insert(PlainDefaultTask())
    assert inserted.status == "new"
    assert inserted.priority == 1
    assert inserted.note is None

    # Verify PostgreSQL actually recorded the DEFAULT expressions in pg_attrdef
    async with await psycopg.AsyncConnection.connect(
        pg_db.dsn, autocommit=True, prepare_threshold=None
    ) as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT a.attname, pg_get_expr(d.adbin, d.adrelid) "
                "FROM pg_attribute a "
                "JOIN pg_class c ON c.oid = a.attrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
                "WHERE n.nspname = 'ext' AND c.relname = 'plain_default_task' "
                "ORDER BY a.attname"
            )
            defaults = dict(await cur.fetchall())
    assert defaults == {"priority": "1", "status": "'new'::text"}

    # Verify a raw INSERT omitting status/priority uses the server DEFAULT
    async with await psycopg.AsyncConnection.connect(
        pg_db.dsn, autocommit=True, prepare_threshold=None
    ) as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO ext.plain_default_task DEFAULT VALUES RETURNING status, priority"
            )
            assert await cur.fetchone() == ("new", 1)


