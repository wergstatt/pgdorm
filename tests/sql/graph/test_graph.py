from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.sql.graph.schema import BudgetItem, OrgNode, Project


async def test_recursive_cte_set_ops_lateral_chunked_and_split_query(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(OrgNode, Project, BudgetItem)

    root = await pg_db.one(pg.insert(OrgNode).values(OrgNode(name="HQ")).returning(OrgNode))
    eng = await pg_db.one(
        pg.insert(OrgNode)
        .values(OrgNode(name="Engineering", parent_id=root.org_node_id))
        .returning(OrgNode)
    )
    core = await pg_db.one(
        pg.insert(OrgNode)
        .values(OrgNode(name="CoreDB", parent_id=eng.org_node_id))
        .returning(OrgNode)
    )
    sales = await pg_db.one(
        pg.insert(OrgNode)
        .values(OrgNode(name="Sales", parent_id=root.org_node_id))
        .returning(OrgNode)
    )

    await pg_db.execute(
        pg.insert_many(
            Project,
            [
                Project(org_node_id=eng.org_node_id, title="PG18 Wire"),
                Project(org_node_id=eng.org_node_id, title="Arrow Stream"),
                Project(org_node_id=sales.org_node_id, title="Enterprise Launch"),
            ],
        )
    )
    await pg_db.execute(
        pg.insert_many(
            BudgetItem,
            [
                BudgetItem(org_node_id=eng.org_node_id, label="Servers", cents=50_000),
                BudgetItem(org_node_id=sales.org_node_id, label="Events", cents=20_000),
                BudgetItem(org_node_id=sales.org_node_id, label="Travel", cents=10_000),
            ],
        )
    )

    # 1. SELECT-only CTE enforcement: DML inside `pg.cte()` is forbidden!
    bad_dml: Any = pg.delete(OrgNode).where(OrgNode.org_node_id == 1)
    with pytest.raises(TypeError, match="only supports SELECT queries"):
        pg.cte("bad", bad_dml)

    # 2. WITH RECURSIVE + PG 14 SEARCH DEPTH FIRST + CYCLE protection (100% pure ORM, zero raw SQL!)
    org_tree = pg.recursive_cte(
        "org_tree",
        base=pg.select(OrgNode)
        .columns(OrgNode.org_node_id, OrgNode.name, OrgNode.parent_id)
        .where(OrgNode.parent_id.is_null()),
        step=lambda self_ref: (
            pg.select(OrgNode)
            .columns(OrgNode.org_node_id, OrgNode.name, OrgNode.parent_id)
            .join_cte(self_ref, OrgNode.parent_id, self_ref.col("org_node_id"))
        ),
        columns=("org_node_id", "name", "parent_id"),
        search=("depth", ("org_node_id",), "order_col"),
        cycle=(("org_node_id",), "is_cycle", "path"),
    )
    q_tree = pg.with_(
        org_tree,
        query=(
            pg.select(org_tree)
            .columns(org_tree.col("name"), org_tree.col("is_cycle"))
            .order_by(org_tree.col("order_col").asc())
        ),
    ).tag("sql.org_tree_recursive")
    tree_rows = await pg_db.all(q_tree)
    assert tree_rows == [
        ("HQ", False),
        ("Engineering", False),
        ("CoreDB", False),
        ("Sales", False),
    ]

    # 3. Set operations (UNION ALL / INTERSECT / EXCEPT) with parameter renumbering!
    q_union = (
        pg.union_all(
            pg.select(OrgNode).columns(OrgNode.name).where(OrgNode.org_node_id == root.org_node_id),
            pg.select(OrgNode).columns(OrgNode.name).where(OrgNode.org_node_id == core.org_node_id),
        )
        .order_by(pg.col_ref("name").asc())
        .tag("sql.union_orgs")
    )
    assert await pg_db.all(q_union) == [("CoreDB",), ("HQ",)]

    # 4. LATERAL JSONB with 60 fields -> proves 50-field chunking (`||`) defeats PG's 100-arg cliff!
    sixty_fields: list[tuple[str, str]] = [
        ("title", "title"),
        *((f"k{i}", "title") for i in range(59)),
    ]
    q_lat = (
        pg.lateral_jsonb(
            OrgNode,
            Project,
            on=(OrgNode.org_node_id, Project.org_node_id),
            fields=sixty_fields,
            alias="projects_json",
            parent_cols=(OrgNode.name,),
            child_order_by=(Project.project_id.asc(),),
        )
        .where(OrgNode.parent_id == root.org_node_id)
        .order_by(OrgNode.org_node_id.asc())
        .tag("sql.lateral_chunked_jsonb")
    )
    compiled_lat = pg_db.compile(q_lat)
    assert compiled_lat.sql.count("jsonb_build_object(") == 2
    assert " || " in compiled_lat.sql

    lat_rows: list[tuple[Any, ...]] = await pg_db.all(q_lat)
    assert len(lat_rows) == 2
    eng_name, eng_projects = lat_rows[0]
    assert eng_name == "Engineering"
    assert len(eng_projects) == 2
    assert eng_projects[0]["title"] == "PG18 Wire"
    assert eng_projects[0]["k58"] == "PG18 Wire"

    # 5. 1-RTT pipelined SplitQuery under REPEATABLE READ (2 RTTs for parent + 2 child tables!)
    projects_rel = pg.SplitRelation(
        name="projects",
        child_table=Project,
        child_fk=Project.org_node_id,
        parent_key=OrgNode.org_node_id,
        order_by=(Project.project_id.asc(),),
    )
    budgets_rel = pg.SplitRelation(
        name="budgets",
        child_table=BudgetItem,
        child_fk=BudgetItem.org_node_id,
        parent_key=OrgNode.org_node_id,
        order_by=(BudgetItem.budget_item_id.asc(),),
    )
    async with pg_db.trace() as tr_split:
        split = await pg_db.split_load(
            pg.select(OrgNode)
            .where(OrgNode.parent_id == root.org_node_id)
            .order_by(OrgNode.org_node_id.asc())
            .tag("sql.split_parents"),
            relations=(projects_rel, budgets_rel),
            dedup=True,
        )
    # Wave 1: BEGIN REPEATABLE READ READ ONLY + parent SELECT (1 RTT)
    # Wave 2: BOTH child `= ANY($1)` SELECTs + COMMIT fused in 1 RTT => 2 RTTs total!
    assert tr_split.rtts == 2
    assert [p.name for p in split.parents] == ["Engineering", "Sales"]
    assert [pr.title for pr in split.for_parent(projects_rel, eng.org_node_id)] == [
        "PG18 Wire",
        "Arrow Stream",
    ]
    assert [b.label for b in split.for_parent(budgets_rel, sales.org_node_id)] == [
        "Events",
        "Travel",
    ]

    if pg_info.major_version == 18:
        plan_tree = await pg_db.explain(q_tree, disable_seqscan=True)
        plan_lat = await pg_db.explain(q_lat, disable_seqscan=True)
        readme_md, schema_svg = render_scenario_readme(
            title="CTEs (`WITH RECURSIVE`), Set Ops, Chunked `LATERAL` JSONB & `SplitQuery`",
            overview=(
                "Graph and multi-collection query primitives: SELECT-only `pg.cte()` / "
                "`pg.recursive_cte()` with PG 14 `SEARCH` & `CYCLE`, set operations "
                "(`union_all`, `intersect`, `except_`) with automatic parameter renumbering, "
                "`LATERAL` JSONB aggregation chunked at 50 fields (`||`) to bypass PG's "
                "100-argument `FUNC_MAX_ARGS` limit, and snapshot-consistent 2-RTT `SplitQuery` "
                "under `REPEATABLE READ READ ONLY`."
            ),
            tables=[OrgNode, Project, BudgetItem],
            records=[
                SpecRecord(
                    test_name="org_tree_recursive",
                    sql=plan_tree.sql,
                    rtts=1,
                    plan_summary=plan_tree.summary(),
                ),
                SpecRecord(
                    test_name="lateral_chunked_jsonb",
                    sql=plan_lat.sql,
                    rtts=1,
                    plan_summary=plan_lat.summary(),
                ),
            ],
            test_file="test_graph.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )


async def test_set_op_chaining_lateral_limit_and_split_edges(pg_db: TestDB) -> None:
    await pg_db.create_all(OrgNode, Project, BudgetItem)
    eng = await pg_db.one(pg.insert(OrgNode).values(OrgNode(name="Engineering")).returning(OrgNode))
    await pg_db.one(pg.insert(OrgNode).values(OrgNode(name="Sales")).returning(OrgNode))
    await pg_db.execute(
        pg.insert_many(
            Project,
            [
                Project(org_node_id=eng.org_node_id, title="Alpha"),
                Project(org_node_id=eng.org_node_id, title="Beta"),
            ],
        )
    )

    # SetOp standalone & method chaining: union, union_all, intersect, except_, + .limit()
    q_eng = pg.select(OrgNode).columns(OrgNode.name).where(OrgNode.name == "Engineering")
    q_all = pg.select(OrgNode).columns(OrgNode.name)

    assert sorted(str(r[0]) for r in await pg_db.all(pg.union(q_eng, q_all))) == [
        "Engineering",
        "Sales",
    ]
    assert [r[0] for r in await pg_db.all(pg.intersect(q_eng, q_all))] == ["Engineering"]
    assert [r[0] for r in await pg_db.all(pg.except_(q_all, q_eng))] == ["Sales"]

    chained = pg.union(q_eng, q_all).union(q_eng).union_all(q_eng).limit(2)
    assert len(await pg_db.all(chained)) == 2
    assert [r[0] for r in await pg_db.all(pg.union(q_eng, q_all).intersect(q_eng))] == [
        "Engineering"
    ]
    assert [r[0] for r in await pg_db.all(pg.union(q_all, q_eng).except_(q_eng))] == ["Sales"]

    # Non-recursive pg.cte() + pg.with_(..., query=SetOp) and hydrated WithQuery/SetOp[OrgNode]
    c_nodes = pg.cte("c_nodes", pg.select(OrgNode).columns(OrgNode.name))
    w_q = pg.with_(c_nodes, query=pg.union(q_eng, q_all).limit(1))
    assert len(await pg_db.all(w_q)) == 1
    assert c_nodes.col("name", str)._col_ref == ("c_nodes", "name")
    hydrated_with = await pg_db.all(
        pg.with_(c_nodes, query=pg.select(OrgNode).where(OrgNode.name == "Engineering"))
    )
    assert [n.name for n in hydrated_with] == ["Engineering"]
    hydrated_union = await pg_db.all(
        pg.union_all(
            pg.select(OrgNode).where(OrgNode.name == "Engineering"),
            pg.select(OrgNode).where(OrgNode.name == "Sales"),
        )
    )
    assert sorted(n.name for n in hydrated_union) == ["Engineering", "Sales"]

    # lateral_jsonb with bare Col field, limit=1, and tag(...)
    lat = (
        pg.lateral_jsonb(
            parent=OrgNode,
            child=Project,
            on=(Project.org_node_id, OrgNode.org_node_id),
            fields=[Project.title],
            alias="projects",
            child_order_by=(Project.project_id.asc(),),
        )
        .where(OrgNode.org_node_id == eng.org_node_id)
        .limit(1)
        .tag("graph.lat_bare_limit")
    )
    lat_rows = await pg_db.all(lat)
    assert len(lat_rows) == 1
    projects = lat_rows[0][-1]
    assert isinstance(projects, list)
    titles: list[pg.PgValue] = []
    for proj in projects:
        assert isinstance(proj, dict)
        titles.append(proj["title"])
    assert titles == ["Alpha", "Beta"]

    # Unfiltered lateral_jsonb with limit + tag (direct non-CTE SQL path)
    lat_unfiltered = (
        pg.lateral_jsonb(
            parent=OrgNode,
            child=Project,
            on=(Project.org_node_id, OrgNode.org_node_id),
            fields=[Project.title],
            alias="projects",
        )
        .order_by(OrgNode.org_node_id.asc())
        .limit(1)
        .tag("graph.lat_unfiltered")
    )
    assert len(await pg_db.all(lat_unfiltered)) == 1

    # SplitQuery with filtered child `where=` and empty-parent short-circuit
    alpha_rel = pg.SplitRelation(
        name="alpha_only",
        child_table=Project,
        child_fk=Project.org_node_id,
        parent_key=OrgNode.org_node_id,
        where=Project.title == "Alpha",
    )
    filtered_split = await pg_db.split_load(
        pg.select(OrgNode).where(OrgNode.org_node_id == eng.org_node_id),
        relations=(alpha_rel,),
    )
    assert [p.title for p in filtered_split.for_parent(alpha_rel, eng.org_node_id)] == ["Alpha"]

    # QueryTrace.format_report() + ExplainPlan inspection helpers
    async with pg_db.trace() as tr_rep:
        await pg_db.all(pg.select(OrgNode).order_by(OrgNode.org_node_id.desc()))
    report_txt = tr_rep.format_report()
    assert "pgdorm Trace" in report_txt and "Flush 1" in report_txt

    plan_desc = await pg_db.explain(
        pg.select(OrgNode).order_by(OrgNode.org_node_id.desc()), disable_seqscan=True
    )
    assert plan_desc.total_cost >= 0.0
    assert len(plan_desc.node_types) >= 1
    assert "Backward" in plan_desc.format_structure()
    with pytest.raises(AssertionError, match="Expected index"):
        plan_desc.assert_uses_index("nonexistent_idx_xyz")

    plan_seq = await pg_db.explain(pg.select(OrgNode), disable_seqscan=False)
    with pytest.raises(AssertionError, match="Unexpected Seq Scan"):
        plan_seq.assert_no_seq_scan()

    plan_del = await pg_db.explain(
        pg.delete(OrgNode).where(OrgNode.org_node_id == -999), disable_seqscan=True
    )
    assert "(Delete)" in plan_del.format_structure()

    # SplitQuery with dedup=False and on a strict_pk=False table without PK
    class NoPkNote(pg.Table, name="no_pk_note", strict_pk=False):
        org_node_id: pg.Col[int] = pg.fk(OrgNode.org_node_id)
        body: pg.Col[str] = pg.col()

    await pg_db.create_all(NoPkNote)
    await pg_db.execute(
        pg.insert(NoPkNote).values(NoPkNote(org_node_id=eng.org_node_id, body="hi"))
    )
    notes_rel = pg.SplitRelation(
        name="notes",
        child_table=NoPkNote,
        child_fk=NoPkNote.org_node_id,
        parent_key=OrgNode.org_node_id,
    )
    no_pk_split = await pg_db.split_load(
        pg.select(OrgNode).where(OrgNode.org_node_id == eng.org_node_id),
        relations=(notes_rel,),
        dedup=True,
    )
    assert [n.body for n in no_pk_split.for_parent(notes_rel, eng.org_node_id)] == ["hi"]

    proj_rel = pg.SplitRelation(
        name="projects",
        child_table=Project,
        child_fk=Project.org_node_id,
        parent_key=OrgNode.org_node_id,
    )
    no_dedup_split = await pg_db.split_load(
        pg.select(OrgNode).where(OrgNode.org_node_id == eng.org_node_id),
        relations=(proj_rel,),
        dedup=False,
    )
    assert len(no_dedup_split.for_parent(proj_rel, eng.org_node_id)) == 2

    # SplitQuery empty parents short-circuits cleanly (1 RTT, no child wave needed!)
    empty_split = await pg_db.split_load(
        pg.select(OrgNode).where(OrgNode.name == "NoSuchOrg"),
        relations=(proj_rel,),
    )
    assert empty_split.parents == ()
    assert empty_split.for_parent(proj_rel, eng.org_node_id) == []
