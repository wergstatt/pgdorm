"""Unit and live-PG tests for schema-qualified extension operator emission."""

import psycopg
import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.ext_fixtures import (
    BareSchemaAccount,
    BoxDomainChild,
    ExtSchemaAccount,
)


@pytest.mark.unit
def test_schema_qualified_operators_only_for_declared_extension_schemas() -> None:
    # 1. Declared non-public extension schema emits OPERATOR(schema.op)
    q = pgd.compile(
        pgd.select(ExtSchemaAccount).where(
            (ExtSchemaAccount.email == "ada@x.org")
            & (ExtSchemaAccount.email != "bob@x.org")
            & (ExtSchemaAccount.email < "z")
            & ExtSchemaAccount.email.between("a", "m")
            & ExtSchemaAccount.email.not_between("n", "z")
            & ExtSchemaAccount.email.like("ada%")
            & ExtSchemaAccount.email.not_like("bob%")
            & ExtSchemaAccount.email.ilike("ADA%")
            & ExtSchemaAccount.email.startswith("ada")
            & ExtSchemaAccount.email.regex("^ada")
            & ExtSchemaAccount.email.in_any(["ada@x.org"])
            & ExtSchemaAccount.email.ne_all(["bob@x.org"])
        )
    )
    for frag in (
        "OPERATOR(ext_tools.=)",
        "OPERATOR(ext_tools.<>)",
        "OPERATOR(ext_tools.<)",
        "OPERATOR(ext_tools.>=)",
        "OPERATOR(ext_tools.<=)",
        "OPERATOR(ext_tools.~~)",
        "OPERATOR(ext_tools.!~~)",
        "OPERATOR(ext_tools.~~*)",
        "like_escape(",
        "OPERATOR(ext_tools.~)",
        "OPERATOR(ext_tools.=) ANY(",
        "OPERATOR(ext_tools.<>) ALL(",
    ):
        assert frag in q.sql, (frag, q.sql)

    # 2. concat (`||`) on citext uses pg_catalog `||`, not OPERATOR(ext_tools.||)
    q_cat = pgd.compile(pgd.select(ExtSchemaAccount).columns(ExtSchemaAccount.email.concat("!")))
    assert "OPERATOR(" not in q_cat.sql
    assert "email || $1" in q_cat.sql

    # 3. Array-level comparison uses pg_catalog `=`; array_get(1) uses OPERATOR(ext_tools.=)
    q_arr = pgd.compile(
        pgd.select(ExtSchemaAccount).where(
            (ExtSchemaAccount.aliases == ["a@x.io"])
            & (ExtSchemaAccount.aliases.array_get(1) == "a@x.io")
        )
    )
    assert "aliases = $1" in q_arr.sql
    assert "aliases[$2] OPERATOR(ext_tools.=) $3" in q_arr.sql

    # 4. Bare custom types and non-extension schema domains NEVER emit OPERATOR(...)
    q_bare = pgd.compile(pgd.select(BareSchemaAccount).where(BareSchemaAccount.email == "a"))
    assert "OPERATOR(" not in q_bare.sql
    q_dom = pgd.compile(pgd.select(BoxDomainChild).where(BoxDomainChild.bounds == "(1,1),(0,0)"))
    assert "OPERATOR(" not in q_dom.sql

    # 5. InfixOp with custom extension schema emits OPERATOR(schema.op)
    ext_vec = pgd.Extension("vector", schema="ext_vec")
    l2 = pgd.InfixOp("<->", returns=float, extension=ext_vec)
    vec_expr = pgd.cast(
        pgd.lit("[1,2]"), pgd.types.CustomType("vector(2)", extension=ext_vec), returns=str
    )
    q_vec = pgd.compile(pgd.select_expr(vec_expr.op(l2, "[3,4]")))
    assert "OPERATOR(ext_vec.<->)" in q_vec.sql


@pytest.mark.integration
@pytest.mark.pg(">=18")
async def test_citext_public_vs_custom_schema_full_query_parity(pg_db: TestDB) -> None:
    # Install citext in ext_tools (via ExtSchemaAccount) and a public citext table side by side
    # Wait: PostgreSQL allows one installation of an extension per database, so we compare
    # results across two isolated pools/phases: public schema vs ext_tools schema.
    async with await psycopg.AsyncConnection.connect(pg_db.dsn, autocommit=True) as conn:
        await conn.execute("CREATE EXTENSION IF NOT EXISTS citext SCHEMA public")
    await pg_db.create_all(BareSchemaAccount)
    await pg_db.insert_many(
        [
            BareSchemaAccount(email="Ada@Example.COM"),
            BareSchemaAccount(email="bob@example.com"),
            BareSchemaAccount(email="Zed@Example.COM"),
        ]
    )

    async def _run_suite(
        tbl: type[BareSchemaAccount | ExtSchemaAccount],
    ) -> dict[str, object]:
        a1, a2 = tbl.alias("a1"), tbl.alias("a2")
        cte = pgd.cte("c_mail", pgd.select(tbl).columns(tbl.email))
        return {
            "eq": await pg_db.all(
                pgd.select(tbl).columns(tbl.email).where(tbl.email == "ada@example.com")
            ),
            "ne": await pg_db.all(
                pgd.select(tbl)
                .columns(tbl.email)
                .where(tbl.email != "ada@example.com")
                .order_by(tbl.email.asc())
            ),
            "lt": await pg_db.all(
                pgd.select(tbl)
                .columns(tbl.email)
                .where(tbl.email < "c@example.com")
                .order_by(tbl.email.asc())
            ),
            "gt": await pg_db.all(
                pgd.select(tbl)
                .columns(tbl.email)
                .where(tbl.email > "b@example.com")
                .order_by(tbl.email.asc())
            ),
            "between": await pg_db.all(
                pgd.select(tbl)
                .columns(tbl.email)
                .where(tbl.email.between("a@example.com", "c@example.com"))
                .order_by(tbl.email.asc())
            ),
            "not_between": await pg_db.all(
                pgd.select(tbl)
                .columns(tbl.email)
                .where(tbl.email.not_between("a@example.com", "c@example.com"))
                .order_by(tbl.email.asc())
            ),
            "like": await pg_db.all(
                pgd.select(tbl).columns(tbl.email).where(tbl.email.like("ada%"))
            ),
            "not_like": await pg_db.all(
                pgd.select(tbl)
                .columns(tbl.email)
                .where(tbl.email.not_like("ada%"))
                .order_by(tbl.email.asc())
            ),
            "ilike": await pg_db.all(
                pgd.select(tbl).columns(tbl.email).where(tbl.email.ilike("ADA%"))
            ),
            "startswith": await pg_db.all(
                pgd.select(tbl).columns(tbl.email).where(tbl.email.startswith("ada"))
            ),
            "contains": await pg_db.all(
                pgd.select(tbl)
                .columns(tbl.email)
                .where(tbl.email.contains("EXAMPLE"))
                .order_by(tbl.email.asc())
            ),
            "regex": await pg_db.all(
                pgd.select(tbl).columns(tbl.email).where(tbl.email.regex("^ada@"))
            ),
            "in_any": await pg_db.all(
                pgd.select(tbl)
                .columns(tbl.email)
                .where(tbl.email.in_any(["ada@example.com", "ZED@EXAMPLE.COM"]))
                .order_by(tbl.email.asc())
            ),
            "ne_all": await pg_db.all(
                pgd.select(tbl)
                .columns(tbl.email)
                .where(tbl.email.ne_all(["ada@example.com", "zed@example.com"]))
                .order_by(tbl.email.asc())
            ),
            "join": await pg_db.all(
                pgd.select(a1)
                .join(a2, on=a1.email == a2.email)
                .columns(a1.email)
                .where(a2.email == "ADA@EXAMPLE.COM")
            ),
            "order_asc": await pg_db.all(
                pgd.select(tbl).columns(tbl.email).order_by(tbl.email.asc())
            ),
            "group_by": await pg_db.all(
                pgd.select(tbl)
                .columns(tbl.email, pgd.fn.count())
                .group_by(tbl.email)
                .order_by(tbl.email.asc())
            ),
            "cte_eq": await pg_db.all(
                pgd.select(cte)
                .columns(cte.col("email"))
                .where(cte.col("email") == "ada@example.com")
            ),
            "coalesce_eq": await pg_db.all(
                pgd.select(tbl)
                .columns(tbl.email)
                .where(pgd.fn.coalesce(tbl.email, "none@example.com") == "ada@example.com")
            ),
        }

    public_results = await _run_suite(BareSchemaAccount)

    # Reinstall citext in non-public schema `ext_tools` (NOT in search_path!)
    await pg_db.drop_all(BareSchemaAccount)
    async with await psycopg.AsyncConnection.connect(pg_db.dsn, autocommit=True) as conn:
        await conn.execute("DROP EXTENSION citext CASCADE")
    await pg_db.create_all(ExtSchemaAccount)
    async with await psycopg.AsyncConnection.connect(pg_db.dsn, autocommit=True) as conn:
        await conn.execute(
            "ALTER TABLE ext.ext_schema_account ADD CONSTRAINT uq_ext_email UNIQUE (email)"
        )
    await pg_db.insert_many(
        [
            ExtSchemaAccount(email="Ada@Example.COM", aliases=["A@x.io", "B@x.io"]),
            ExtSchemaAccount(email="bob@example.com", aliases=["C@x.io"]),
            ExtSchemaAccount(email="Zed@Example.COM", aliases=["Z@x.io"]),
        ]
    )

    ext_results = await _run_suite(ExtSchemaAccount)
    assert ext_results == public_results

    # Array element subscript on custom-schema citext[] also matches case-insensitively
    arr_match = await pg_db.all(
        pgd.select(ExtSchemaAccount)
        .columns(ExtSchemaAccount.email)
        .where(ExtSchemaAccount.aliases.array_get(1) == "a@x.io")
    )
    assert arr_match == [("Ada@Example.COM",)]

    # ON CONFLICT on unique ext_tools.citext column detects case-insensitive conflict
    inserted = await pg_db.all(
        pgd.insert(ExtSchemaAccount)
        .values(ExtSchemaAccount(email="ada@example.com", aliases=[]))
        .on_conflict_do_nothing(ExtSchemaAccount.email)
        .returning(ExtSchemaAccount.email)
    )
    assert inserted == []


@pytest.mark.integration
@pytest.mark.pg(">=18")
async def test_ltree_in_custom_schema_operators_execute_live(pg_db: TestDB) -> None:
    async with await psycopg.AsyncConnection.connect(pg_db.dsn, autocommit=True) as conn:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS ext_lt")
        await conn.execute("CREATE EXTENSION ltree SCHEMA ext_lt")

    lt_ext = pgd.Extension("ltree", schema="ext_lt")
    lt_type = pgd.types.CustomType("ltree", extension=lt_ext)
    lt_concat_op = pgd.InfixOp("||", returns=str, extension=lt_ext)
    root = pgd.cast(pgd.lit("Top.Science"), lt_type, returns=str)
    leaf = pgd.cast(pgd.lit("Top.Science.Astronomy"), lt_type, returns=str)

    row = await pg_db.one(
        pgd.select_expr(
            root.ltree_ancestor_of("Top.Science.Astronomy"),
            leaf.ltree_descendant_of("Top.Science"),
            leaf.ltree_match("*.Science.*"),
            pgd.cast(root.ltree_concat("Physics"), str),
            pgd.cast(root.op(lt_concat_op, "Biology"), str),
            root == "Top.Science",
            root != "Top.Art",
            root.in_any(["Top.Science", "Top.Art"]),
        )
    )
    assert row == (True, True, True, "Top.Science.Physics", "Top.Science.Biology", True, True, True)
