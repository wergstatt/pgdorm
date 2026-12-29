"""Live PostgreSQL 19 integration tests for dynamic extension types, arrays, schemas, and safety."""

import json
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

import psycopg
import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.enums import JsonMode
from pgdorm.testing import TestDB, sql_coverage
from tests.test_support.codecs_ddl_fixtures import (
    AccountWithAllCustom,
    AccountWithCi,
    AccountWithCis,
    AccountWithDom,
    AccountWithDoms,
    AccountWithStatus,
    AccountWithStatuses,
    CustomAccount,
    CustomInvoice,
    DomBundle,
    DomBundleFlatDto,
    DomBundleTreeDto,
    DomCatalog,
    DomCatalogTreeDto,
    DomCatalogWithDtos,
    DomCatalogWithTables,
    DomLineItem,
    DomLineItemDto,
    InvoiceAllCustom,
    InvoiceCiOnly,
    InvoiceCisOnly,
    InvoiceDomOnly,
    InvoiceDomsOnly,
    InvoiceStatus,
    InvoiceStatusesOnly,
    InvoiceStatusOnly,
)
from tests.test_support.dorm import Region
from tests.test_support.ext_fixtures import (
    CITEXT_CUSTOM_SCHEMA_EXT,
    LTREE_CONCAT,
    BareSchemaAccount,
    BoxDomainChild,
    BoxDomainParent,
    BoxDomainParentRow,
    ExtSchemaAccount,
    LtreeItem,
    LtreeVal,
    PathStrDto,
)


async def test_extension_arrays_aggregates_expressions_and_text_builtins_live(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(LtreeItem)

    inserted = await pg_db.all(
        pgd.insert(LtreeItem)
        .values(
            [
                LtreeItem(path="a.b", paths=["a.b", "a.b.c"], tags=["Alpha", "Beta"]),
                LtreeItem(path="a.d", paths=["a.d"], tags=["Gamma"]),
            ],
        )
        .returning(LtreeItem)
    )
    assert [r.paths for r in inserted] == [["a.b", "a.b.c"], ["a.d"]]
    assert [r.tags for r in inserted] == [["Alpha", "Beta"], ["Gamma"]]

    # SELECT array columns & in_any
    rows = await pg_db.all(
        pgd.select(LtreeItem)
        .where(LtreeItem.path.in_any(["a.b", "a.d"]))
        .order_by(LtreeItem.ltree_item_id)
    )
    assert [r.paths for r in rows] == [["a.b", "a.b.c"], ["a.d"]]
    assert [r.tags for r in rows] == [["Alpha", "Beta"], ["Gamma"]]

    # array_agg over extension column returns Python list[str], not raw PG array literal
    agg_paths = await pg_db.scalar(pgd.select(LtreeItem).columns(pgd.fn.array_agg(LtreeItem.path)))
    assert agg_paths == ["a.b", "a.d"]

    # Extension functions & operators return str (text format), never raw binary bytes
    lca_val = await pg_db.scalar(
        pgd.select(LtreeItem)
        .columns(pgd.func("lca", LtreeItem.paths, returns=str))
        .where(LtreeItem.path == "a.b")
    )
    assert lca_val == "a"
    assert isinstance(lca_val, str)

    concat_rows = await pg_db.all(
        pgd.select(LtreeItem)
        .columns(
            LtreeItem.path.ltree_concat("leaf"),
            LtreeItem.path.op(LTREE_CONCAT, "tail"),
        )
        .order_by(LtreeItem.ltree_item_id)
    )
    assert concat_rows == [("a.b.leaf", "a.b.tail"), ("a.d.leaf", "a.d.tail")]

    # CTE propagating extension expression stays in text format
    cte = pgd.cte(
        "lca_cte",
        pgd.select(LtreeItem)
        .columns(pgd.func("lca", LtreeItem.paths, returns=str).alias("root"))
        .where(LtreeItem.path == "a.b"),
    )
    cte_val = await pg_db.scalar(pgd.select(cte).columns(cte.col("root")))
    assert cte_val == "a"
    assert isinstance(cte_val, str)

    # Text-only built-ins (tsquery / regconfig / jsonpath) decode as str, never raw bytes
    [(q1, q2, q3, q4, cfg, jp)] = await pg_db.all(
        pgd.select_expr(
            pgd.fn.plainto_tsquery("savanna dorm"),
            pgd.fn.to_tsquery("savanna & dorm"),
            pgd.fn.phraseto_tsquery("savanna dorm"),
            pgd.fn.websearch_to_tsquery("savanna -forest"),
            pgd.lit("english", pg_type="regconfig"),
            pgd.lit("$.a", pg_type="jsonpath"),
        )
    )
    assert all(isinstance(v, str) for v in (q1, q2, q3, q4, cfg, jp))
    assert all(isinstance(q, str) and "savanna" in q for q in (q1, q2, q3, q4))
    assert cfg == "english"
    assert jp == "$.a"

    # Streaming extension array columns preserves Python list[str], and non-str DTO skips guard
    streamed = [
        row
        async for batch in pg_db.stream(
            pgd.select(LtreeItem).order_by(LtreeItem.ltree_item_id), batch_size=1
        )
        for row in batch
    ]
    assert [r.paths for r in streamed] == [["a.b", "a.b.c"], ["a.d"]]

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _IdOnlyDto:
        ltree_item_id: int

    streamed_ids = [
        row.ltree_item_id
        async for batch in pg_db.stream(
            pgd.select(LtreeItem)
            .columns(LtreeItem.ltree_item_id)
            .order_by(LtreeItem.ltree_item_id)
            .into(_IdOnlyDto),
            batch_size=2,
        )
        for row in batch
    ]
    assert streamed_ids == [r.ltree_item_id for r in inserted]


async def test_raw_binary_bytes_rejected_for_str_columns_live(pg_db: TestDB) -> None:
    await pg_db.create_all(LtreeItem)

    # Unannotated extension function declared returns=str must raise TypeError, never leak bytes
    with pytest.raises(TypeError, match="raw binary bytes"):
        await pg_db.scalar(pgd.select_expr(pgd.func("text2ltree", "a.b", returns=str)))

    # Same guard applies before Pydantic BaseModel DTO coercion (would otherwise decode UTF-8 bytes)
    with pytest.raises(TypeError, match="raw binary bytes"):
        await pg_db.one(
            pgd.select_expr(pgd.func("text2ltree", "a.b").alias("path")).into(PathStrDto)
        )

    # Same guard applies in streaming mode for both tuple and BaseModel DTO hydration
    with pytest.raises(TypeError, match="raw binary bytes"):
        async for _ in pg_db.stream(
            pgd.select_expr(pgd.func("text2ltree", "a.b", returns=str)), batch_size=1
        ):
            pass  # pragma: no cover

    with pytest.raises(TypeError, match="raw binary bytes"):
        async for _ in pg_db.stream(
            pgd.select_expr(pgd.func("text2ltree", "a.b").alias("path")).into(PathStrDto),
            batch_size=1,
        ):
            pass  # pragma: no cover

    # Built-in bytea returned for returns=str also raises TypeError
    with pytest.raises(TypeError, match="raw binary bytes"):
        await pg_db.scalar(pgd.select_expr(pgd.func("decode", "6869", "hex", returns=str)))

    # Declaring the proper extension type or bytes succeeds cleanly
    ltree_ok = await pg_db.scalar(pgd.select_expr(pgd.func("text2ltree", "a.b", returns=LtreeVal)))
    assert ltree_ok == "a.b"
    assert isinstance(ltree_ok, str)

    bytes_ok = await pg_db.scalar(pgd.select_expr(pgd.func("decode", "6869", "hex", returns=bytes)))
    assert bytes_ok == b"hi"


async def test_custom_schema_extension_ddl_queries_and_zero_drift_live(pg_db: TestDB) -> None:
    await pg_db.create_all(ExtSchemaAccount)
    await pg_db.create_all(pgd.Registry(BareSchemaAccount, extensions=(CITEXT_CUSTOM_SCHEMA_EXT,)))

    accounts = await pg_db.all(
        pgd.insert(ExtSchemaAccount)
        .values(
            [
                ExtSchemaAccount(email="Ada@Example.COM", aliases=["A@x.io", "B@x.io"]),
                ExtSchemaAccount(email="Bob@Example.COM", aliases=["C@x.io"]),
            ],
        )
        .returning(ExtSchemaAccount)
    )
    assert [a.aliases for a in accounts] == [["A@x.io", "B@x.io"], ["C@x.io"]]

    # Equality, in_any, ilike, and array_agg over non-public schema extension
    found = await pg_db.all(
        pgd.select(ExtSchemaAccount).where(ExtSchemaAccount.email == "Ada@Example.COM")
    )
    assert [a.email for a in found] == ["Ada@Example.COM"]

    by_any = await pg_db.all(
        pgd.select(ExtSchemaAccount)
        .where(ExtSchemaAccount.email.in_any(["Ada@Example.COM", "Bob@Example.COM"]))
        .order_by(ExtSchemaAccount.ext_schema_account_id)
    )
    assert [a.email for a in by_any] == ["Ada@Example.COM", "Bob@Example.COM"]

    by_ilike = await pg_db.all(
        pgd.select(ExtSchemaAccount).where(ExtSchemaAccount.email.ilike("ada%"))
    )
    assert [a.email for a in by_ilike] == ["Ada@Example.COM"]

    agg_emails = await pg_db.scalar(
        pgd.select(ExtSchemaAccount).columns(pgd.fn.array_agg(ExtSchemaAccount.email))
    )
    assert agg_emails == ["Ada@Example.COM", "Bob@Example.COM"]

    # With ext_tools on search_path, PostgreSQL resolves ext_tools.citext's case-insensitive `=`
    async with await pgd.Pool.connect(
        pg_db.dsn,
        max_size=1,
        search_path=["public", "ext_tools"],
        pool_mode=pg_db.pool_mode,
    ) as sp:
        ci_found = await sp.all(
            pgd.select(ExtSchemaAccount).where(ExtSchemaAccount.email == "ada@example.com")
        )
        assert [a.email for a in ci_found] == ["Ada@Example.COM"]

    bare = await pg_db.insert(BareSchemaAccount(email="Grace@Example.COM"))
    assert bare.email == "Grace@Example.COM"

    # Migration planner confirms zero drift for custom-schema extension types
    await pg_db.drop_all(BareSchemaAccount)
    plan = await pgdm.plan_migration(pg_db, pgd.Registry(ExtSchemaAccount))
    assert plan.steps == ()


async def test_dynamic_non_comma_typdelim_arrays_unnest_and_include_live(pg_db: TestDB) -> None:
    async with await psycopg.AsyncConnection.connect(pg_db.dsn, autocommit=True) as conn:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS ext")
        await conn.execute("CREATE DOMAIN ext.box_domain AS box")
        cur = await conn.execute(
            "SELECT typdelim FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
            "WHERE n.nspname = 'ext' AND t.typname = 'box_domain'"
        )
        row = await cur.fetchone()
        assert row == (";",)

    await pg_db.create_all(BoxDomainParent, BoxDomainChild)
    parent = await pg_db.insert(BoxDomainParent(label="Zone A"))

    b1, b2, b3 = "(2,2),(0,0)", "(5,5),(1,1)", "(9,9),(3,3)"
    # 2 rows -> UNNEST array binding with ';' typdelim; 3 rows -> VALUES binding
    children = await pg_db.all(
        pgd.insert(BoxDomainChild)
        .values(
            [
                BoxDomainChild(
                    box_domain_parent_id=parent.box_domain_parent_id,
                    bounds=b1,
                    bounds_list=[b1, b2],
                ),
                BoxDomainChild(
                    box_domain_parent_id=parent.box_domain_parent_id,
                    bounds=b2,
                    bounds_list=[b2, b3],
                ),
            ],
        )
        .returning(BoxDomainChild)
    )
    assert [c.bounds for c in children] == [b1, b2]
    assert [c.bounds_list for c in children] == [[b1, b2], [b2, b3]]

    # in_any uses dynamic ';' typdelim from pg_type
    matched = await pg_db.all(
        pgd.select(BoxDomainChild)
        .where(BoxDomainChild.bounds.in_any([b1, b2]))
        .order_by(BoxDomainChild.box_domain_child_id)
    )
    assert [c.bounds for c in matched] == [b1, b2]

    # array_agg over non-comma typdelim type decodes cleanly as Python list[str]
    agg = await pg_db.scalar(
        pgd.select(BoxDomainChild).columns(pgd.fn.array_agg(BoxDomainChild.bounds))
    )
    assert agg == [b1, b2]

    # Select.include() hydrates non-comma custom scalar and array columns cleanly
    included = await pg_db.one(
        pgd.select(BoxDomainParent)
        .include(
            pgd.include(
                BoxDomainChild, alias="children", order_by=BoxDomainChild.box_domain_child_id
            )
        )
        .where(BoxDomainParent.box_domain_parent_id == parent.box_domain_parent_id)
        .into(BoxDomainParentRow)
    )
    assert [c.bounds for c in included.children] == [b1, b2]
    assert [c.bounds_list for c in included.children] == [[b1, b2], [b2, b3]]


async def test_extension_oid_discovery_zero_extra_rtts_and_recreate_invalidation_live(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(Region, LtreeItem)
    await pg_db.insert(Region(code="EXT", name="ExtCheck"))
    await pg_db.insert(LtreeItem(path="x.y", paths=["x.y", "x.z"], tags=["One"]))

    async with await pgd.Pool.connect(pg_db.dsn, max_size=1, pool_mode=pg_db.pool_mode) as pool:
        # 1. Built-in-only query performs 0 pg_type lookups (1 RTT)
        async with pool.trace() as tr_builtin:
            regs = await pool.all(pgd.select(Region))
        assert len(regs) == 1
        assert tr_builtin.rtts == 1

        # 2. First extension query discovers OIDs once; second query has 0 extra RTTs
        first = await pool.all(pgd.select(LtreeItem))
        assert first[0].paths == ["x.y", "x.z"]
        async with pool.trace() as tr_warm:
            second = await pool.all(pgd.select(LtreeItem))
        assert second[0].paths == ["x.y", "x.z"]
        assert tr_warm.rtts == 1

        # 3. DROP EXTENSION CASCADE + CREATE EXTENSION mid-pool via an external connection
        #    assigns brand-new OIDs. First run an unprepared query (triggers on-the-fly
        #    sync_unknown_result_oids + refresh_cursor_loaders), then re-run the already-prepared
        #    SELECT (triggers stale-plan invalidation + retry).
        async with await psycopg.AsyncConnection.connect(pg_db.dsn, autocommit=True) as conn:
            await conn.execute("DROP TABLE ext.ltree_item")
            await conn.execute("DROP EXTENSION ltree CASCADE")
            await conn.execute("CREATE EXTENSION ltree")
        await pg_db.create_all(LtreeItem)
        await pg_db.insert(LtreeItem(path="m.n", paths=["m.n", "m.p"], tags=["Two"]))

        agg_after = await pool.scalar(
            pgd.select(LtreeItem).columns(pgd.fn.array_agg(LtreeItem.path))
        )
        assert agg_after == ["m.n"]
        after_recreate = await pool.all(pgd.select(LtreeItem))
        assert after_recreate[0].paths == ["m.n", "m.p"]


async def test_include_enum_citext_domain_and_arrays_single_and_multi_col_live(
    pg_db: TestDB,
) -> None:
    """`include()` hydrates enum, citext, domain, and arrays of each on cold pools."""
    async with await psycopg.AsyncConnection.connect(pg_db.dsn, autocommit=True) as conn:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS codecs_inc")
        await conn.execute("CREATE EXTENSION IF NOT EXISTS citext")
        await conn.execute("CREATE TYPE codecs_inc.invoice_status AS ENUM ('open', 'paid')")
        await conn.execute(
            "CREATE DOMAIN codecs_inc.email_domain AS text CHECK (length(VALUE) > 0)"
        )

    await pg_db.create_all(CustomAccount, CustomInvoice)
    acc_full = await pg_db.insert(CustomAccount(name="WithInvoices"))
    acc_empty = await pg_db.insert(CustomAccount(name="EmptyAccount"))
    await pg_db.insert(
        [
            CustomInvoice(
                custom_account_id=acc_full.custom_account_id,
                status=InvoiceStatus.OPEN,
                statuses=[InvoiceStatus.OPEN, InvoiceStatus.PAID],
                ci="Ab",
                cis=["Ab", "cd"],
                email_dom="a@savanna.org",
                email_doms=["a@savanna.org", "b@savanna.org"],
            ),
            CustomInvoice(
                custom_account_id=acc_full.custom_account_id,
                status=InvoiceStatus.PAID,
                statuses=[InvoiceStatus.PAID],
                ci="cd",
                cis=["ef"],
                email_dom="c@savanna.org",
                email_doms=["c@savanna.org"],
            ),
        ],
    )

    # Fresh cold pool with zero pre-discovered extension OIDs.
    async with await pgd.Pool.connect(pg_db.dsn, max_size=2, pool_mode=pg_db.pool_mode) as pool:
        base = (
            pgd.select(CustomAccount)
            .include(
                pgd.include(
                    CustomInvoice, alias="invoices", order_by=CustomInvoice.custom_invoice_id
                )
            )
            .order_by(CustomAccount.custom_account_id)
        )

        # Single-column include DTOs for enum, citext, domain, and arrays of each.
        assert await pool.all(base.into(AccountWithStatus)) == [
            AccountWithStatus(
                custom_account_id=acc_full.custom_account_id,
                invoices=[
                    InvoiceStatusOnly(status=InvoiceStatus.OPEN),
                    InvoiceStatusOnly(status=InvoiceStatus.PAID),
                ],
            ),
            AccountWithStatus(custom_account_id=acc_empty.custom_account_id, invoices=[]),
        ]
        assert await pool.all(base.into(AccountWithStatuses)) == [
            AccountWithStatuses(
                custom_account_id=acc_full.custom_account_id,
                invoices=[
                    InvoiceStatusesOnly(statuses=[InvoiceStatus.OPEN, InvoiceStatus.PAID]),
                    InvoiceStatusesOnly(statuses=[InvoiceStatus.PAID]),
                ],
            ),
            AccountWithStatuses(custom_account_id=acc_empty.custom_account_id, invoices=[]),
        ]
        assert await pool.all(base.into(AccountWithCi)) == [
            AccountWithCi(
                custom_account_id=acc_full.custom_account_id,
                invoices=[InvoiceCiOnly(ci="Ab"), InvoiceCiOnly(ci="cd")],
            ),
            AccountWithCi(custom_account_id=acc_empty.custom_account_id, invoices=[]),
        ]
        assert await pool.all(base.into(AccountWithCis)) == [
            AccountWithCis(
                custom_account_id=acc_full.custom_account_id,
                invoices=[InvoiceCisOnly(cis=["Ab", "cd"]), InvoiceCisOnly(cis=["ef"])],
            ),
            AccountWithCis(custom_account_id=acc_empty.custom_account_id, invoices=[]),
        ]
        assert await pool.all(base.into(AccountWithDom)) == [
            AccountWithDom(
                custom_account_id=acc_full.custom_account_id,
                invoices=[
                    InvoiceDomOnly(email_dom="a@savanna.org"),
                    InvoiceDomOnly(email_dom="c@savanna.org"),
                ],
            ),
            AccountWithDom(custom_account_id=acc_empty.custom_account_id, invoices=[]),
        ]
        assert await pool.all(base.into(AccountWithDoms)) == [
            AccountWithDoms(
                custom_account_id=acc_full.custom_account_id,
                invoices=[
                    InvoiceDomsOnly(email_doms=["a@savanna.org", "b@savanna.org"]),
                    InvoiceDomsOnly(email_doms=["c@savanna.org"]),
                ],
            ),
            AccountWithDoms(custom_account_id=acc_empty.custom_account_id, invoices=[]),
        ]

        # Multi-column include DTO combining all 6 custom scalar and array columns.
        assert await pool.all(base.into(AccountWithAllCustom)) == [
            AccountWithAllCustom(
                custom_account_id=acc_full.custom_account_id,
                invoices=[
                    InvoiceAllCustom(
                        status=InvoiceStatus.OPEN,
                        statuses=[InvoiceStatus.OPEN, InvoiceStatus.PAID],
                        ci="Ab",
                        cis=["Ab", "cd"],
                        email_dom="a@savanna.org",
                        email_doms=["a@savanna.org", "b@savanna.org"],
                    ),
                    InvoiceAllCustom(
                        status=InvoiceStatus.PAID,
                        statuses=[InvoiceStatus.PAID],
                        ci="cd",
                        cis=["ef"],
                        email_dom="c@savanna.org",
                        email_doms=["c@savanna.org"],
                    ),
                ],
            ),
            AccountWithAllCustom(custom_account_id=acc_empty.custom_account_id, invoices=[]),
        ]


async def test_non_text_domains_arrays_and_multi_level_includes_live(
    pg_db: TestDB,
) -> None:
    """Domains over integer (including nested domain), numeric, and uuid decode natively."""
    async with await psycopg.AsyncConnection.connect(pg_db.dsn, autocommit=True) as conn:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS codecs_dom")
        await conn.execute("CREATE DOMAIN codecs_dom.pos_int_dom AS integer CHECK (VALUE > 0)")
        await conn.execute("CREATE DOMAIN codecs_dom.nested_int_dom AS codecs_dom.pos_int_dom")
        await conn.execute(
            "CREATE DOMAIN codecs_dom.pos_num_dom AS numeric(10, 2) CHECK (VALUE > 0)"
        )
        await conn.execute("CREATE DOMAIN codecs_dom.uuid_dom AS uuid")

    await pg_db.create_all(DomCatalog, DomBundle, DomLineItem)
    cat_full = await pg_db.insert(DomCatalog(title="Savanna Gear"))
    cat_empty = await pg_db.insert(DomCatalog(title="Empty Shelf"))

    u1 = UUID("11111111-2222-3333-4444-555555555555")
    u2 = UUID("66666666-7777-8888-9999-aaaaaaaaaaaa")
    u3 = UUID("bbbbbbbb-cccc-dddd-eeee-ffffffffffff")

    b_main, b_no_items = await pg_db.all(
        pgd.insert(DomBundle)
        .values(
            [
                DomBundle(
                    dom_catalog_id=cat_full.dom_catalog_id,
                    qty=42,
                    qtys=[1, 2],
                    nested_qty=7,
                    nested_qtys=[10, 20],
                    token=u1,
                    tokens=[u1, u2],
                ),
                DomBundle(
                    dom_catalog_id=cat_full.dom_catalog_id,
                    qty=9,
                    qtys=[3],
                    nested_qty=5,
                    nested_qtys=[30],
                    token=u3,
                    tokens=[u3],
                ),
            ],
        )
        .returning(DomBundle)
    )
    assert type(b_main.qty) is int
    assert b_main.qty == 42
    assert b_main.qtys == [1, 2]
    assert [type(x) for x in b_main.qtys] == [int, int]
    assert b_main.nested_qtys == [10, 20]
    assert [type(x) for x in b_main.nested_qtys] == [int, int]
    assert b_main.token == u1
    assert b_main.tokens == [u1, u2]

    li1 = await pg_db.insert(
        DomLineItem(
            dom_bundle_id=b_main.dom_bundle_id,
            units=3,
            unit_batches=[3, 6],
            price=Decimal("19.95"),
            price_tiers=[Decimal("19.95"), Decimal("14.50")],
        )
    )
    assert type(li1.units) is int
    assert li1.unit_batches == [3, 6]
    assert li1.price == Decimal("19.95")
    assert li1.price_tiers == [Decimal("19.95"), Decimal("14.50")]

    # Fresh cold pool: unprepared array_agg, scalar/array SELECT, 1-level & 2-level include(), JSON
    async with await pgd.Pool.connect(pg_db.dsn, max_size=2, pool_mode=pg_db.pool_mode) as pool:
        agg_prices = await pool.scalar(
            pgd.select(DomLineItem).columns(pgd.fn.array_agg(DomLineItem.price))
        )
        assert agg_prices == [Decimal("19.95")]

        rows = await pool.all(pgd.select(DomBundle).order_by(DomBundle.dom_bundle_id))
        assert [r.qtys for r in rows] == [[1, 2], [3]]
        assert [r.nested_qtys for r in rows] == [[10, 20], [30]]
        assert [r.tokens for r in rows] == [[u1, u2], [u3]]

        q_direct = pgd.select(DomBundle).order_by(DomBundle.dom_bundle_id)
        assert json.loads(await pool.json(q_direct, mode=JsonMode.CLIENT)) == json.loads(
            await pool.json(q_direct, mode=JsonMode.SERVER)
        )

        # 1-level Select.include() into Table children and @dataclass DTO children + JsonMode parity
        q_inc_base = (
            pgd.select(DomCatalog)
            .include(
                pgd.include(DomBundle, alias="bundles", order_by=DomBundle.dom_bundle_id.asc())
            )
            .order_by(DomCatalog.dom_catalog_id.asc())
        )
        q_tbl = q_inc_base.into(DomCatalogWithTables)
        q_dto = q_inc_base.into(DomCatalogWithDtos)

        tbl_cats = await pool.all(q_tbl)
        assert len(tbl_cats) == 2
        assert tbl_cats[1].bundles == []
        inc_b0 = tbl_cats[0].bundles[0]
        assert type(inc_b0.qty) is int
        assert inc_b0.qty == 42
        assert inc_b0.qtys == [1, 2]
        assert [type(x) for x in inc_b0.qtys] == [int, int]
        assert inc_b0.nested_qty == 7
        assert inc_b0.nested_qtys == [10, 20]
        assert inc_b0.token == u1
        assert inc_b0.tokens == [u1, u2]

        dto_cats = await pool.all(q_dto)
        assert dto_cats == [
            DomCatalogWithDtos(
                dom_catalog_id=cat_full.dom_catalog_id,
                title="Savanna Gear",
                bundles=[
                    DomBundleFlatDto(
                        dom_bundle_id=b_main.dom_bundle_id,
                        qty=42,
                        qtys=[1, 2],
                        nested_qty=7,
                        nested_qtys=[10, 20],
                        token=u1,
                        tokens=[u1, u2],
                    ),
                    DomBundleFlatDto(
                        dom_bundle_id=b_no_items.dom_bundle_id,
                        qty=9,
                        qtys=[3],
                        nested_qty=5,
                        nested_qtys=[30],
                        token=u3,
                        tokens=[u3],
                    ),
                ],
            ),
            DomCatalogWithDtos(
                dom_catalog_id=cat_empty.dom_catalog_id, title="Empty Shelf", bundles=[]
            ),
        ]
        for q_one_lvl in (q_tbl, q_dto):
            cli_1 = json.loads(await pool.json(q_one_lvl, mode=JsonMode.CLIENT))
            srv_1 = json.loads(await pool.json(q_one_lvl, mode=JsonMode.SERVER))
            assert cli_1 == srv_1
            assert cli_1[0]["bundles"][0]["qty"] == 42
            assert cli_1[0]["bundles"][0]["qtys"] == [1, 2]

        # 2-level nested Select.include() across all(), JsonMode.CLIENT, and JsonMode.SERVER
        q_tree = (
            pgd.select(DomCatalog)
            .include(
                pgd.include(
                    DomBundle, alias="bundles", order_by=DomBundle.dom_bundle_id.asc()
                ).include(
                    pgd.include(
                        DomLineItem, alias="items", order_by=DomLineItem.dom_line_item_id.asc()
                    )
                )
            )
            .order_by(DomCatalog.dom_catalog_id.asc())
            .into(DomCatalogTreeDto)
        )
        with sql_coverage() as cov:
            trees = await pool.all(q_tree)
        assert cov.report().coverage_pct == 100.0
        assert trees == [
            DomCatalogTreeDto(
                dom_catalog_id=cat_full.dom_catalog_id,
                title="Savanna Gear",
                bundles=[
                    DomBundleTreeDto(
                        dom_bundle_id=b_main.dom_bundle_id,
                        qty=42,
                        qtys=[1, 2],
                        token=u1,
                        tokens=[u1, u2],
                        items=[
                            DomLineItemDto(
                                dom_line_item_id=li1.dom_line_item_id,
                                units=3,
                                unit_batches=[3, 6],
                                price=Decimal("19.95"),
                                price_tiers=[Decimal("19.95"), Decimal("14.50")],
                            )
                        ],
                    ),
                    DomBundleTreeDto(
                        dom_bundle_id=b_no_items.dom_bundle_id,
                        qty=9,
                        qtys=[3],
                        token=u3,
                        tokens=[u3],
                        items=[],
                    ),
                ],
            ),
            DomCatalogTreeDto(
                dom_catalog_id=cat_empty.dom_catalog_id, title="Empty Shelf", bundles=[]
            ),
        ]
        cli_tree = json.loads(await pool.json(q_tree, mode=JsonMode.CLIENT))
        srv_tree = json.loads(await pool.json(q_tree, mode=JsonMode.SERVER))
        assert cli_tree[0]["bundles"][0]["qty"] == srv_tree[0]["bundles"][0]["qty"] == 42
        assert cli_tree[0]["bundles"][0]["qtys"] == srv_tree[0]["bundles"][0]["qtys"] == [1, 2]
        cli_item = cli_tree[0]["bundles"][0]["items"][0]
        srv_item = srv_tree[0]["bundles"][0]["items"][0]
        assert cli_item["units"] == srv_item["units"] == 3
        assert cli_item["unit_batches"] == srv_item["unit_batches"] == [3, 6]
        assert (
            Decimal(str(cli_item["price"])) == Decimal(str(srv_item["price"])) == Decimal("19.95")
        )
        assert [Decimal(str(x)) for x in cli_item["price_tiers"]] == [
            Decimal(str(x)) for x in srv_item["price_tiers"]
        ]
