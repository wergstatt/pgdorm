import importlib
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.testing import (
    PG18_IMAGE,
    PgContainerInfo,
    SqlCoverageConfig,
    TemplateDatabase,
    assert_compiles,
    make_syrupy_extension,
    postgres_container,
    sql_coverage,
)
from tests.test_support import write_or_check_readme
from tests.test_support.dorm import (
    Bath,
    Booking,
    CardPayment,
    CleaningTask,
    DoorEventDefault,
    Dormitory,
    Guest,
    Payment,
    Region,
    Room,
    RoomCategory,
    RoomFixture,
    SecurityDeskLog,
    SecurityShift,
    Species,
    SpeciesType,
    Task,
)


def test_assert_compiles_metadata_and_mismatch() -> None:
    stmt = pgd.select(SecurityShift).where(SecurityShift.security_shift_id == 42)
    expected_sql = (
        "SELECT security_shift_id, shift_code, closed_at\n"
        "FROM security.security_shift\n"
        "WHERE security_shift_id = $1"
    )
    compiled = assert_compiles(
        stmt,
        expected_sql,
        param_types=("BIGINT",),
        search_path="security",
        cacheable=True,
        requires_pg19=False,
    )
    assert compiled.param_types == ("BIGINT",)
    assert assert_compiles(stmt, expected_sql, search_path="security").sql == expected_sql

    with pytest.raises(AssertionError, match="Compiled SQL mismatch") as single_err:
        assert_compiles(pgd.select_expr(pgd.lit(1)), "SELECT 2")
    assert "--- diff ---" not in str(single_err.value)
    with pytest.raises(AssertionError, match="--- diff ---") as multi_err:
        assert_compiles(stmt, "SELECT 1")
    assert "-SELECT 1" in str(multi_err.value)
    assert "+SELECT security_shift_id" in str(multi_err.value)
    with pytest.raises(AssertionError, match="param_types mismatch"):
        assert_compiles(stmt, expected_sql, param_types=("TEXT",), search_path="security")
    with pytest.raises(AssertionError, match="cacheable mismatch"):
        assert_compiles(stmt, expected_sql, cacheable=False, search_path="security")
    with pytest.raises(AssertionError, match="requires_pg19 mismatch"):
        assert_compiles(stmt, expected_sql, requires_pg19=True, search_path="security")

    # Verify assert_compiles stays active under `python -O` (no stripped runtime asserts).
    opt_check = subprocess.run(
        [
            sys.executable,
            "-O",
            "-c",
            "import pgdorm as pgd\n"
            "from pgdorm.testing import assert_compiles\n"
            "q = pgd.select_expr(pgd.lit(1))\n"
            "try:\n"
            "    assert_compiles(q, 'SELECT 2')\n"
            "except AssertionError:\n"
            "    pass\n"
            "else:\n"
            "    raise SystemExit('assert_compiles did not fail under -O')\n",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert opt_check.returncode == 0, opt_check.stderr


def test_syrupy_extension_and_readme_checks(tmp_path: Path) -> None:
    ext_cls = make_syrupy_extension()
    ext = ext_cls()

    class _Loc:
        snapshot_name = "test_foo[pg18]"

    assert ext_cls.get_snapshot_name(test_location=_Loc()) == "test_foo"
    assert ext_cls.get_snapshot_name(test_location=_Loc(), index="named") == "test_foo[named]"
    assert ext_cls.get_snapshot_name(test_location=_Loc(), index=2) == "test_foo.2"
    assert "<datetime(naive)>" in ext.serialize(
        SecurityShift(shift_code="S1", closed_at=datetime(2026, 1, 1, 0, 0))
    )
    assert ext.serialize(datetime(2026, 1, 1, 0, 0, tzinfo=UTC)) == "<datetime(UTC)>"
    plus_two = timezone(timedelta(hours=2))
    assert "UTC+02:00" in ext.serialize(datetime(2026, 1, 1, 0, 0, tzinfo=plus_two))
    assert ext.serialize(uuid4()) == "<UUID(v4)>"
    assert ext.serialize(pgd.types.Range(empty=True)) == "Range(empty)"
    assert (
        ext.serialize(pgd.types.Range(lower=1, upper=5, lower_inc=False, upper_inc=True))
        == "Range((1, 5])"
    )
    assert ext.serialize((Species.SAVANNA, 1)) == "(SpeciesType.SAVANNA, 1)"
    assert ext.serialize([pgd.types.Range(lower=1, upper=2)]) == "[Range([1, 2))]"

    empty_room = Room(
        dormitory_id=1,
        number="101",
        floor=1,
        room_category_type_id=RoomCategory.BUNK,
        max_weight_kg=2000,
        max_guests=2,
        amenities=[],
    )
    full_room = Room(
        dormitory_id=1,
        number="102",
        floor=1,
        room_category_type_id=RoomCategory.BUNK,
        max_weight_kg=2000,
        max_guests=2,
        amenities=["mud_spa"],
    )
    serialized_rooms = ext.serialize([empty_room, full_room])
    assert "amenities: list = []" in serialized_rooms
    assert "amenities: list[str] = ['mud_spa']" in serialized_rooms
    assert ext.serialize("plain") == "'plain'"

    readme_p = tmp_path / "README.md"
    with pytest.raises(AssertionError, match="Missing generated artifact"):
        write_or_check_readme(readme_p, "# hi\n", update=False, check=True)
    write_or_check_readme(readme_p, "# hi\n", update=True, check=False)
    write_or_check_readme(readme_p, "# hi\n", update=False, check=True)
    write_or_check_readme(readme_p, "# hi\n", update=False, check=False)
    with pytest.raises(AssertionError, match="Artifact drift"):
        write_or_check_readme(readme_p, "# changed\n", update=False, check=True)


def test_explain_plan_structure_summary_and_snapshot_serializer() -> None:
    import json

    raw_plan = [
        {
            "Plan": {
                "Node Type": "Sort",
                "Total Cost": 12.5,
                "Sort Key": ["t_0123456789ab.sample.sample_id"],
                "Plans": [
                    {
                        "Node Type": "Nested Loop",
                        "Join Type": "Inner",
                        "Parent Relationship": "Outer",
                        "Total Cost": 10.0,
                        "Plans": [
                            {
                                "Node Type": "Index Scan",
                                "Scan Direction": "Backward",
                                "Index Name": "sample_pkey",
                                "Relation Name": "sample",
                                "Parent Relationship": "Outer",
                                "Index Cond": "(sample_id = 1)",
                                "Total Cost": 4.0,
                            },
                            {
                                "Node Type": "Seq Scan",
                                "Relation Name": "other",
                                "Parent Relationship": "Inner",
                                "Filter": "(x = 2)",
                                "Total Cost": 2.0,
                            },
                        ],
                    }
                ],
            }
        }
    ]
    plan = pgt.ExplainPlan(
        "SELECT sample_id\n\nFROM t_0123456789ab.sample",
        json.dumps(raw_plan),
    )
    assert "Sort -> Nested Loop -> Index Scan using sample_pkey -> Seq Scan on other" in (
        plan.summary()
    )
    tree = plan.format_structure()
    assert "Nested Loop (Inner)" in tree
    assert "[Backward]" in tree
    assert "sort_key:" in tree
    ext = make_syrupy_extension()()
    rendered = ext.serialize(plan)
    assert rendered.startswith("ExplainPlan(")
    assert '"t_0123456789ab"' not in rendered
    with pytest.raises(ValueError, match="Invalid EXPLAIN"):
        pgt.ExplainPlan("SELECT 1", "{}")
    with pytest.raises(ValueError, match="Invalid EXPLAIN"):
        pgt.ExplainPlan("SELECT 1", "[{}]")
    minimal = pgt.ExplainPlan("SELECT 1", '[{"Plan": {"Node Type": "Result", "Plans": ["skip"]}}]')
    assert minimal.total_cost == 0.0
    assert minimal.root.plans == ()
    assert minimal.planning_time_ms is None
    assert minimal.execution_time_ms is None
    assert minimal.actual_rows is None
    assert minimal.shared_hit_blocks is None
    assert minimal.shared_read_blocks is None
    assert minimal.temp_read_blocks is None
    assert minimal.temp_written_blocks is None
    with pytest.raises(ValueError, match="requires buffer counters"):
        minimal.assert_no_temp_spill()
    with pytest.raises(AssertionError, match="Index Only Scan"):
        minimal.assert_index_only_scan("ix__sample__code")

    analyzed = pgt.ExplainPlan(
        "SELECT code, label FROM item WHERE code = $1",
        json.dumps(
            [
                {
                    "Planning Time": 0.14,
                    "Execution Time": 0.03,
                    "Plan": {
                        "Node Type": "Index Only Scan",
                        "Relation Name": "item",
                        "Index Name": "ix__item__code__cov",
                        "Total Cost": 4.2,
                        "Plan Rows": 1,
                        "Actual Rows": 1.0,
                        "Actual Loops": 1,
                        "Actual Total Time": 0.02,
                        "Rows Removed by Filter": 0.0,
                        "Heap Fetches": 0,
                        "Shared Hit Blocks": 3,
                        "Shared Read Blocks": 0,
                        "Temp Read Blocks": 0,
                        "Temp Written Blocks": 0,
                        "Index Cond": "(code = 'C5'::text)",
                    },
                }
            ]
        ),
    )
    assert analyzed.planning_time_ms == 0.14
    assert analyzed.execution_time_ms == 0.03
    assert analyzed.actual_rows == 1.0
    assert analyzed.shared_hit_blocks == 3
    assert analyzed.shared_read_blocks == 0
    assert analyzed.temp_read_blocks == 0
    assert analyzed.temp_written_blocks == 0
    assert analyzed.root.plan_rows == 1
    assert analyzed.root.actual_loops == 1
    assert analyzed.root.actual_total_time_ms == 0.02
    assert analyzed.root.rows_removed_by_filter == 0
    assert analyzed.root.heap_fetches == 0
    analyzed.assert_index_only_scan("ix__item__code__cov")
    analyzed.assert_no_temp_spill()
    # format_structure() stays strictly timing- and buffer-free for deterministic snapshots.
    assert "0.14" not in analyzed.format_structure()
    assert "Shared Hit" not in analyzed.format_structure()

    spilled = pgt.ExplainPlan(
        "SELECT * FROM item ORDER BY label",
        json.dumps(
            [
                {
                    "Plan": {
                        "Node Type": "Sort",
                        "Temp Read Blocks": 4,
                        "Temp Written Blocks": 8,
                        "Total Cost": 99.0,
                    }
                }
            ]
        ),
    )
    with pytest.raises(AssertionError, match=r"Sort\(read=4, written=8\)"):
        spilled.assert_no_temp_spill()

    # Boolean JSON values must never be coerced into int/float metrics.
    weird = pgt.ExplainPlan(
        "SELECT 1",
        '[{"Plan": {"Node Type": "Result", "Total Cost": true, '
        '"Plan Rows": true, "Actual Rows": false}}]',
    )
    assert weird.total_cost == 0.0
    assert weird.root.plan_rows is None
    assert weird.actual_rows is None


def test_postgres_container_helper_and_lazy_import(monkeypatch: pytest.MonkeyPatch) -> None:
    res = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, pgdorm.testing; assert 'testcontainers' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert PG18_IMAGE == "postgres:18-alpine"
    assert callable(postgres_container)
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:9")
    ctr = postgres_container(command="postgres -c fsync=off")
    assert ctr.image == PG18_IMAGE
    assert ctr.username == "postgres"
    assert ctr.password == "pgdorm_test_password"
    assert ctr.dbname == "pgdorm"
    assert ctr.port == 5432
    assert ctr.driver == ""
    assert ctr._command == "postgres -c fsync=off"
    # Fluent builders queue lazily without contacting Docker; unknown/dunder attrs fail cleanly.
    assert ctr.with_env("PGDORM_LAZY", "1") is ctr
    assert ctr.waiting_for(object()) is ctr
    assert not hasattr(ctr, "__nonexistent_dunder__")
    assert not hasattr(ctr, "with_nonexistent_option")
    # Stopping/exiting an unstarted container is a no-op; entering tries to connect to Docker.
    ctr.stop()
    ctr.__exit__(None, None, None)
    with pytest.raises(Exception, match=r"."), ctr:
        pass  # pragma: no cover


async def test_template_database_unentered_clone_raises() -> None:
    tpl = TemplateDatabase("postgresql://u:p@127.0.0.1:5432/db")
    assert tpl.name is None
    await tpl.__aexit__(None, None, None)
    with pytest.raises(RuntimeError, match="must be entered"):
        async with tpl.clone():
            pass  # pragma: no cover


def test_pg_container_info_and_sql_coverage_context() -> None:
    direct = PgContainerInfo(
        major_version=19,
        host="127.0.0.1",
        port=5432,
        user="postgres",
        password="secret",
        database="pgdorm",
    )
    assert direct.dsn == "postgresql://postgres:secret@127.0.0.1:5432/pgdorm"
    assert direct.pool_mode is pgd.enums.PoolMode.DIRECT
    assert direct.is_external is False

    bouncer = PgContainerInfo(
        major_version=19,
        host="127.0.0.1",
        port=6432,
        user="postgres",
        password="secret",
        database="pgdorm",
        pgbouncer=True,
    )
    assert bouncer.pool_mode is pgd.enums.PoolMode.TRANSACTION

    overridden = PgContainerInfo(
        major_version=19,
        host="127.0.0.1",
        port=6432,
        user="postgres",
        password="secret",
        database="pgdorm",
        pgbouncer=True,
        dsn_override="postgresql://ext/db",
        pool_mode_override=pgd.enums.PoolMode.DIRECT,
    )
    assert overridden.dsn == "postgresql://ext/db"
    assert overridden.pool_mode is pgd.enums.PoolMode.DIRECT
    assert overridden.is_external is True

    with sql_coverage(SqlCoverageConfig(sources=("pgdorm.testing",))) as recorder:
        report = recorder.report()
    assert report.total_branches == 0


def test_order_tables_for_reset_dedup_exclude_cti_and_cycles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pgdorm.model import ResolvedForeignKey

    testing_mod = importlib.import_module("pgdorm.testing")
    order_for_reset = testing_mod._order_tables_for_reset

    # Deduplicates STI variants/repeats, skips TypeTable/abstract/read_only, honors exclude.
    deduped = order_for_reset(
        (
            CardPayment,
            Payment,
            Guest,
            Guest,
            SpeciesType,
            DoorEventDefault,
            SecurityDeskLog,
        ),
        (Guest,),
        default_schema="core",
    )
    assert deduped == (Payment,)

    # STI variants deduplicate onto their root physical table; 1:1 FK child orders before parent.
    assert order_for_reset((Task, CleaningTask), (), default_schema="core") == (Task,)
    assert order_for_reset((RoomFixture, Bath), (), default_schema="core") == (Bath, RoomFixture)

    # Multi-dependency child waits for all parents (Booking depends on Dormitory + Guest).
    multi = order_for_reset((Region, Dormitory, Guest, Booking), (), default_schema="core")
    assert multi.index(Booking) < multi.index(Dormitory) < multi.index(Region)
    assert multi.index(Booking) < multi.index(Guest)

    # Synthetic mutual FK cycle is broken deterministically without looping.
    cycle_fk = ResolvedForeignKey(
        name="fk_region_dormitory_id__dormitory",
        columns=("region_id",),
        ref_schema="core",
        ref_table="dormitory",
        ref_columns=("dormitory_id",),
    )
    monkeypatch.setattr(Region, "__pg_resolved_fks__", (cycle_fk,))
    assert order_for_reset((Region, Dormitory), (), default_schema="core") == (Dormitory, Region)


def test_shared_postgres_dsn_xdist_coordination_and_make_db_fixtures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import time

    testing_mod = importlib.import_module("pgdorm.testing")
    shared_dsn = testing_mod._shared_postgres_dsn
    shared_state_cls = testing_mod._SharedPgState
    get_cli_flag = testing_mod._get_cli_flag

    # 1. Explicit DSN & PGDORM_TEST_DSN env bypass container startup.
    with shared_dsn(tmp_path, dsn="postgresql://u:p@127.0.0.1:5432/explicit") as url:
        assert url == "postgresql://u:p@127.0.0.1:5432/explicit"

    monkeypatch.setenv("PGDORM_TEST_DSN", "postgresql://u:p@127.0.0.1:5432/from_env")
    with shared_dsn(tmp_path) as url:
        assert url == "postgresql://u:p@127.0.0.1:5432/from_env"
    monkeypatch.delenv("PGDORM_TEST_DSN")

    # 2. Single-process master starts and stops once.
    events: list[str] = []

    def _stop() -> None:
        events.append("stop")

    def _starter() -> tuple[str, Callable[[], None]]:
        events.append("start")
        return ("postgresql://postgres:pw@127.0.0.1:54321/pgdorm", _stop)

    with shared_dsn(tmp_path, worker_id="master", _starter=_starter) as url:
        assert url == "postgresql://postgres:pw@127.0.0.1:54321/pgdorm"
        assert events == ["start"]
    assert events == ["start", "stop"]

    # 3. Multi-worker xdist shares one container, refcounts accurately, and waits for peer exit.
    events.clear()
    gw1_entered = threading.Event()
    gw1_exited = threading.Event()
    gw1_seen: list[str] = []

    def _run_gw1() -> None:
        with shared_dsn(tmp_path, worker_id="gw1", _starter=_starter) as peer_url:
            gw1_seen.append(peer_url)
            gw1_entered.set()
            time.sleep(0.12)
        gw1_exited.set()

    with shared_dsn(tmp_path, worker_id="gw0", _starter=_starter) as owner_url:
        assert owner_url == "postgresql://postgres:pw@127.0.0.1:54321/pgdorm"
        t = threading.Thread(target=_run_gw1)
        t.start()
        assert gw1_entered.wait(timeout=5.0)
        assert events == ["start"]
    t.join(timeout=5.0)
    assert gw1_exited.is_set()
    assert gw1_seen == [owner_url]
    assert events == ["start", "stop"]

    # 4. _SharedPgState validation & _get_cli_flag fallback paths.
    with pytest.raises(TypeError, match="Expected JSON object"):
        shared_state_cls.from_json("[]")

    assert get_cli_flag(object(), "--pgdorm-dsn", "fallback") == "fallback"

    class _BadOpt:
        def getoption(self, _name: str) -> object:
            raise ValueError("unknown option")

    assert get_cli_flag(_BadOpt(), "--pgdorm-dsn", "fallback") == "fallback"

    class _GoodOpt:
        def getoption(self, _name: str) -> object:
            return "postgresql://cli/db"

    assert get_cli_flag(_GoodOpt(), "--pgdorm-dsn", None) == "postgresql://cli/db"

    # 5. make_db_fixtures returns the 3-fixture dictionary ready for `globals().update(...)`.
    fixtures = testing_mod.make_db_fixtures(tables=(Region,))
    assert set(fixtures) == {"pg_dsn", "pg_template", "db"}
    reg_fixtures = testing_mod.make_db_fixtures(pgd.Registry(Region))
    frozen_fixtures = testing_mod.make_db_fixtures(pgd.Registry(Region).freeze())
    assert set(reg_fixtures) == set(frozen_fixtures) == {"pg_dsn", "pg_template", "db"}
