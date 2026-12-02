"""LangGraph BaseStore upstream behavioral conformance contract against live PG 18."""

import pytest
from langgraph.store.base import GetOp, Item, ListNamespacesOp, PutOp, SearchItem, SearchOp

from pgdorm.testing import PgContainerInfo, TestDB
from tests.cases.langgraph_store.store import PgdormStore
from tests.test_support.ladder import schema_pool

pytestmark = [pytest.mark.cases, pytest.mark.integration]


async def test_langgraph_store_conformance_abatch_filter_upsert_delete(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    """Verify BaseStore contract: upsert overwrite, filter search, namespaces, and delete."""
    async with schema_pool(pg_info, pg_db.schema) as pool:
        store = PgdormStore(pool)
        await store.setup()

        # Fused batch: 3 puts + 1 get + 1 filtered search + 1 list_namespaces in one call.
        results = await store.abatch(
            [
                PutOp(("org", "eng", "prefs"), "theme", {"mode": "dark", "font": "mono"}),
                PutOp(("org", "eng", "prefs"), "layout", {"mode": "compact", "font": "sans"}),
                PutOp(("org", "sales", "prefs"), "theme", {"mode": "light", "font": "sans"}),
                GetOp(("org", "eng", "prefs"), "theme"),
                SearchOp(("org", "eng"), filter={"mode": "dark"}, limit=10, offset=0),
                ListNamespacesOp(max_depth=2, limit=10, offset=0),
            ]
        )
        assert results[0] is None
        assert results[1] is None
        assert results[2] is None
        got = results[3]
        assert isinstance(got, Item)
        assert got.value == {"mode": "dark", "font": "mono"}
        searched = results[4]
        assert isinstance(searched, list)
        assert len(searched) == 1
        assert isinstance(searched[0], SearchItem)
        assert searched[0].key == "theme"
        assert results[5] == [("org", "eng"), ("org", "sales")]

        # Upsert overwrites existing key in place.
        await store.aput(("org", "eng", "prefs"), "theme", {"mode": "solarized"})
        updated = await store.aget(("org", "eng", "prefs"), "theme")
        assert updated is not None
        assert updated.value == {"mode": "solarized"}

        # Delete via PutOp(value=None).
        await store.abatch([PutOp(("org", "eng", "prefs"), "layout", None)])
        assert await store.aget(("org", "eng", "prefs"), "layout") is None
