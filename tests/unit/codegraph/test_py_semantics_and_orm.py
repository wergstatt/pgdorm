"""Unit tests for Python 3.15 semantic enrichment and pgdorm ORM AST extraction."""

import importlib
from pathlib import Path
from typing import Any

import pytest

_ext: Any = importlib.import_module("pgdorm.codegraph._extract")
_py: Any = importlib.import_module("pgdorm.codegraph._extract._py_extract")
_sem: Any = importlib.import_module("pgdorm.codegraph._extract._py_semantics")

EdgeKind = _ext.EdgeKind
NodeKind = _ext.NodeKind
ProvenanceKind = _ext.ProvenanceKind
extract_python_details = _py.extract_python_details
extract_repository = _ext.extract_repository

pytestmark = pytest.mark.unit


def test_pg_table_columns_fks_constraints_hatches_and_registry() -> None:
    src = """
import pgdorm as pg
from typing import Annotated, Optional
from uuid import UUID
from pgdorm.enums import OnDelete
from pgdorm.model import (
    Check, Col, Exclude, Index, Registry, Table, Unique,
    col, fk, jsonb, logical_fk, pk, public_id, self_fk,
)


class Room(Table, schema="dorm", read_only=True):
    room_id: Col[int] = pk()
    code: Col[str] = col(unique=True, immutable=True)
    parent_room_id: Col[int | None] = self_fk(on_delete=OnDelete.SET_NULL)
    raw_tag: int = 1


class Guest(Table, schema="dorm"):
    guest_id: Col[int] = pk()
    public_uid: Col[UUID] = public_id(server_managed=False)
    room_id: Col[int] = fk(Room, on_delete=OnDelete.CASCADE)
    external_org_id: Col[int] = logical_fk(Room, reason="cross-service org")
    notes: Col[Optional[str]] = col(default=None)
    bio: Col[Annotated[str, "meta"]] = col(default="")
    profile: Col[str] = jsonb()
    bare_col: Col[str]

    @classmethod
    def __constraints__(cls):
        return (
            Unique(cls.room_id, cls.public_uid, name="uq_guest_room"),
            Index(cls.room_id),
            Check(cls.guest_id > 0),
            Exclude((cls.room_id, "=")),
        )


DORM_REGISTRY = Registry(Room, Guest)
"""
    det = extract_python_details("python/dorm/models.py", src, root_names=("python",))
    res = det.result
    by_q = {s.qualified_name: s for s in res.symbols}

    room = by_q["dorm.models.Room"]
    assert room.kind_id == NodeKind.PG_TABLE
    assert ("schema_name", "dorm") in room.metadata
    assert ("is_read_only", True) in room.metadata

    assert by_q["dorm.models.Room.room_id"].kind_id == NodeKind.PG_COLUMN
    assert ("is_pk", True) in by_q["dorm.models.Room.room_id"].metadata
    assert ("sql_type", "bigint") in by_q["dorm.models.Room.room_id"].metadata
    assert by_q["dorm.models.Room.raw_tag"].kind_id == NodeKind.VARIABLE

    code_col = by_q["dorm.models.Room.code"]
    assert ("is_unique", True) in code_col.metadata
    assert ("sql_type", "text") in code_col.metadata

    parent_col = by_q["dorm.models.Room.parent_room_id"]
    assert ("is_fk", True) in parent_col.metadata
    assert ("is_nullable", True) in parent_col.metadata

    notes_col = by_q["dorm.models.Guest.notes"]
    assert ("is_nullable", True) in notes_col.metadata
    assert ("sql_type", "jsonb") in by_q["dorm.models.Guest.profile"].metadata
    assert by_q["dorm.models.Guest.bare_col"].kind_id == NodeKind.PG_COLUMN

    # Constraints promoted to PG_CONSTRAINT with column references.
    uq = by_q["dorm.models.Guest.uq_guest_room"]
    assert uq.kind_id == NodeKind.PG_CONSTRAINT
    assert ("constraint_kind", "unique") in uq.metadata
    assert any(
        e.source_key == uq.symbol_key
        and e.target_key == "py:dorm.models.Guest.room_id"
        and e.kind_id == EdgeKind.REFERENCES
        for e in res.edges
    )
    constraint_kinds = {
        dict(s.metadata).get("constraint_kind")
        for s in res.symbols
        if s.kind_id == NodeKind.PG_CONSTRAINT
    }
    assert constraint_kinds == {"unique", "index", "check", "exclude"}

    # FK_REFERENCES edges (regular, self_fk, logical_fk).
    fk_edges = [e for e in res.edges if e.kind_id == EdgeKind.FK_REFERENCES]
    assert any(
        e.source_key == "py:dorm.models.Guest.room_id"
        and e.target_key == "py:dorm.models.Room"
        and "CASCADE" in e.detail
        for e in fk_edges
    )
    assert any(
        e.source_key == "py:dorm.models.Room.parent_room_id"
        and e.target_key == "py:dorm.models.Room"
        for e in fk_edges
    )
    assert any(
        e.source_key == "py:dorm.models.Guest.external_org_id"
        and e.detail == "logical_fk"
        and e.confidence == 85
        for e in fk_edges
    )

    # Escape hatches on table & columns.
    hatches = {
        (e.source_key, e.detail) for e in res.edges if e.kind_id == EdgeKind.USES_ESCAPE_HATCH
    }
    assert ("py:dorm.models.Room", "read_only=True") in hatches
    assert ("py:dorm.models.Room.code", "immutable=True") in hatches
    assert ("py:dorm.models.Guest.public_uid", "server_managed=False") in hatches
    assert ("py:dorm.models.Guest.external_org_id", "cross-service org") in hatches

    # Registry registrations.
    regs = {(e.source_key, e.target_key) for e in res.edges if e.kind_id == EdgeKind.REGISTERS_IN}
    assert ("py:dorm.models.Room", "py:dorm.models.DORM_REGISTRY") in regs
    assert ("py:dorm.models.Guest", "py:dorm.models.DORM_REGISTRY") in regs


def test_query_reads_writes_columns_contexts_and_hatches() -> None:
    src = """
import pgdorm as pg
from pgdorm.runtime import Pool, Transaction, with_rls
from dorm.models import Guest, Room


async def read_guests(pool: Pool) -> list[object]:
    async with pool.pipeline() as pipe:
        q = (
            pg.select(Guest)
            .join(Room)
            .left_join(Room)
            .from_(Guest)
            .columns(Guest.guest_id, Room.code)
            .where(Guest.room_id == Room.room_id)
            .order_by(Guest.guest_id)
            .allow_seq_scan(reason="full export")
            .allow_unprobeable("special")
        )
        pipe.add(q)
    return []


async def write_tx(pool: Pool) -> None:
    async with pool.transaction() as tx:
        async with tx.savepoint():
            await tx.execute(
                pg.insert(Guest(notes="hi")).on_conflict_do_update(
                    Guest.guest_id, notes="hi2", by_name=True
                )
            )
            await tx.execute(pg.insert_many(Guest, [Guest(notes="bulk")]))
            await tx.execute(pg.update(Guest).set(notes="upd").where(Guest.guest_id == 1))
            await tx.execute(pg.delete(Guest).where(Guest.guest_id == 2))


async def helper_in_tx(tx: Transaction) -> None:
    await tx.execute(pg.insert(Guest).values(notes="v"))


async def rls_and_external(pool: Pool) -> None:
    async with with_rls(pool, tenant_id=1):
        pg.select_expr(Guest.guest_id)
    pg.run_external_sql_tx(pool, reason="legacy proc")
"""
    det = extract_python_details("python/dorm/service.py", src, root_names=("python",))
    edges = det.result.edges

    reads_tbl = {(e.source_key, e.target_key) for e in edges if e.kind_id == EdgeKind.READS_TABLE}
    assert ("py:dorm.service.read_guests", "py:dorm.models.Guest") in reads_tbl
    assert ("py:dorm.service.read_guests", "py:dorm.models.Room") in reads_tbl

    writes_tbl = {
        (e.source_key, e.target_key, e.detail) for e in edges if e.kind_id == EdgeKind.WRITES_TABLE
    }
    assert ("py:dorm.service.write_tx", "py:dorm.models.Guest", "transaction") in writes_tbl
    assert ("py:dorm.service.helper_in_tx", "py:dorm.models.Guest", "transaction") in writes_tbl

    reads_col = {(e.source_key, e.target_key) for e in edges if e.kind_id == EdgeKind.READS_COLUMN}
    assert ("py:dorm.service.read_guests", "py:dorm.models.Guest.guest_id") in reads_col
    assert ("py:dorm.service.read_guests", "py:dorm.models.Room.code") in reads_col
    assert ("py:dorm.service.rls_and_external", "py:dorm.models.Guest.guest_id") in reads_col

    writes_col = {
        (e.source_key, e.target_key) for e in edges if e.kind_id == EdgeKind.WRITES_COLUMN
    }
    assert ("py:dorm.service.write_tx", "py:dorm.models.Guest.notes") in writes_col
    assert ("py:dorm.service.helper_in_tx", "py:dorm.models.Guest.notes") in writes_col

    ctxs = {(e.source_key, e.detail) for e in edges if e.kind_id == EdgeKind.WITHIN_CONTEXT}
    assert ("py:dorm.service.read_guests", "pipeline") in ctxs
    assert ("py:dorm.service.write_tx", "transaction") in ctxs
    assert ("py:dorm.service.helper_in_tx", "transaction") in ctxs
    assert ("py:dorm.service.rls_and_external", "rls") in ctxs

    hatches = {
        (e.source_key, e.target_key, e.detail)
        for e in edges
        if e.kind_id == EdgeKind.USES_ESCAPE_HATCH
    }
    assert ("py:dorm.service.read_guests", "hatch:allow_seq_scan", "full export") in hatches
    assert ("py:dorm.service.read_guests", "hatch:allow_unprobeable", "special") in hatches
    assert (
        "py:dorm.service.rls_and_external",
        "hatch:run_external_sql_tx",
        "legacy proc",
    ) in hatches


def test_python_semantics_type_only_imports_entrypoints_properties_and_complexity() -> None:
    src = """
from typing import Annotated, TYPE_CHECKING
import pytest
from app.types import OnlyType, MetaTag
from app.runtime import Helper

if TYPE_CHECKING:
    from app.lazy_types import GuardedType
    import typing as t_mod


type AliasRef = Annotated[OnlyType, MetaTag]


class Service:
    @property
    def label(self) -> OnlyType:
        return Helper()

    def complex_method(self, a: int, b: int, *args: int, **kwargs: int) -> int:
        total = 0
        if a > 0 and b > 0:
            for i in range(a):
                if i % 2 == 0:
                    total += i
                elif i == 3:
                    total += 1
                else:
                    total -= 1
            else:
                total += 1
        while total > 10:
            total -= 1
        else:
            total += 0
        try:
            with Helper():
                match a:
                    case 1:
                        total += 1
        except ValueError:
            total = 0
        finally:
            total += 0
        def nested() -> int:
            return 1 if a else 0
        vals = [x for x in range(3) if x > 0]
        fn = lambda z: z + 1
        return total + nested() + len(vals) + fn(b)


@app.get("/guests")
async def list_guests(limit: Annotated[int, MetaTag] = 10) -> list[OnlyType]:
    return []


@app.post(path="/guests")
async def create_guest() -> None:
    return None


@cli.command(name="sync")
def cli_sync() -> None:
    return None


@cli.default
def cli_root() -> None:
    return None


@pytest.fixture
def sample_fixture() -> int:
    return 1


def test_smoke() -> None:
    assert True
"""
    det = extract_python_details("python/app/api.py", src, root_names=("python",))
    res = det.result
    by_name = {s.name: s for s in res.symbols}

    assert ("is_property", True) in by_name["label"].metadata
    assert by_name["complex_method"].param_count == 4
    assert (by_name["complex_method"].cognitive_complexity or 0) >= 15

    assert by_name["list_guests"].kind_id == NodeKind.ENTRYPOINT
    assert ("entrypoint_kind", "route") in by_name["list_guests"].metadata
    assert ("route_path", "/guests") in by_name["list_guests"].metadata
    assert ("route_path", "/guests") in by_name["create_guest"].metadata
    assert ("entrypoint_kind", "cli") in by_name["cli_sync"].metadata
    assert ("entrypoint_kind", "cli") in by_name["cli_root"].metadata
    assert ("entrypoint_kind", "fixture") in by_name["sample_fixture"].metadata
    assert ("entrypoint_kind", "test") in by_name["test_smoke"].metadata

    type_only = {e.target_key for e in res.edges if e.kind_id == EdgeKind.TYPE_ONLY_IMPORT}
    assert "py:app.types.OnlyType" in type_only
    assert "py:app.types.MetaTag" in type_only
    assert "py:app.lazy_types.GuardedType" in type_only
    assert "py:typing" in type_only
    assert "py:app.runtime.Helper" not in type_only

    type_refs = {
        (e.source_key, e.target_key)
        for e in res.edges
        if e.kind_id == EdgeKind.REFERENCES and e.provenance_id == ProvenanceKind.TYPE_RESOLVED
    }
    assert ("py:app.api.list_guests", "py:app.types.OnlyType") in type_refs
    assert ("py:app.api.list_guests", "py:app.types.MetaTag") in type_refs
    assert ("py:app.api.AliasRef", "py:app.types.OnlyType") in type_refs


def test_cross_file_facade_column_and_registry_linking(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.maturin]\npython-source = "python"\n', encoding="utf-8"
    )
    pkg = tmp_path / "python" / "shop"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("from ._models import Order\n", encoding="utf-8")
    (pkg / "_models.py").write_text(
        "import pgdorm as pg\n\n"
        "class Order(pg.Table):\n"
        "    order_id: pg.Col[int] = pg.pk()\n"
        "    total_cents: pg.Col[int] = pg.col()\n",
        encoding="utf-8",
    )
    (pkg / "ops.py").write_text(
        "import pgdorm as pg\n"
        "from shop import Order\n\n"
        "SHOP_REG = pg.Registry(Order)\n\n"
        "def fetch_totals():\n"
        "    return pg.select(Order).columns(Order.total_cents)\n",
        encoding="utf-8",
    )
    res = extract_repository(tmp_path)
    assert any(
        e.kind_id == EdgeKind.READS_COLUMN
        and e.source_key == "py:shop.ops.fetch_totals"
        and e.target_key == "py:shop._models.Order.total_cents"
        for e in res.edges
    )
    assert any(
        e.kind_id == EdgeKind.REGISTERS_IN
        and e.source_key == "py:shop._models.Order"
        and e.target_key == "py:shop.ops.SHOP_REG"
        for e in res.edges
    )


def test_orm_and_semantics_edge_cases() -> None:
    src = """
import pgdorm as pg
from dorm.models import Guest
from app.pkg import sub

class Plain:
    x: int = 1

class WeirdTable(pg.Table, other_kw=1):
    a: pg.Col[int | str] = col()
    b: pg.Col[None | None] = pg.col()
    c: pg.Col[list[str]] = pg.col()
    d: list[int] = [1]
    e: pg.Col[int] = pg.fk(get_target())
    self.attr: int = 2

    @classmethod
    def __constraints__(cls):
        helper()
        return (Unique(cls.a),)

REG_ANN: object = pg.Registry(WeirdTable, 123)
obj.reg = pg.Registry(WeirdTable)

@get_dec()()
def decorated_dynamic():
    return

@app.get(tags=["x"])
def empty_route():
    return None

@other_dec(x=1)
def non_ep(a: sub.Thing, b: sub.Thing) -> None:
    with ctx_var:
        pass
    with get_ctx()():
        pass
    pg.insert(get_row()())
    pg.insert().values(x=1)
    pg.insert(get_tbl()).values(x=1)
    pg.update(get_tbl()()).set(x=1)
    obj.set(x=1)
    pg.insert_many(Guest)
    pg.insert_many(get_tbl(), [])
    pg.select(Guest).join(plain_var).columns(
        Guest._hidden, obj.x, Plain.x, UnknownClass.col, Guest.name, k=Guest.name
    )
    pg.select(get_mod().tbl)
    pg.select(mod.lower_col)
    WeirdTable(a=1)
    chain().set(x=1)
    def inner():
        return 1
    return None
"""
    det = extract_python_details("python/dorm/edges.py", src, root_names=("python",))
    by_name = {s.name: s for s in det.result.symbols}
    assert by_name["empty_route"].kind_id == NodeKind.ENTRYPOINT
    assert "route_path" not in dict(by_name["empty_route"].metadata)
    assert by_name["WeirdTable"].kind_id == NodeKind.PG_TABLE
    assert any(s.kind_id == NodeKind.PG_CONSTRAINT for s in det.result.symbols)
    assert any(
        e.kind_id == EdgeKind.WRITES_COLUMN and e.target_key == "py:dorm.edges.WeirdTable.a"
        for e in det.result.edges
    )
    assert any(
        e.kind_id == EdgeKind.REFERENCES and e.target_key == "py:app.pkg.sub.Thing"
        for e in det.result.edges
    )
    # Direct unit checks for _py_semantics helpers on non-matching inputs.
    assert _sem._resolve_dotted("plain", {}) == "plain"
    assert _sem._first_str_arg(None) == ""
    import ast as _ast

    f_node = _ast.parse("class C:\n    @get_dec()()\n    def m(self): return\n").body[0]
    assert isinstance(f_node, _ast.ClassDef)
    m_node = f_node.body[0]
    assert isinstance(m_node, _ast.FunctionDef)
    assert _sem.has_property_decorator(m_node) is False
    assert _sem.detect_entrypoint(m_node, {}) is None
    assert _sem._expr_complexity(None, 0) == 0


def test_abstract_table_subclasses_insert_many_and_imported_model_kwargs() -> None:
    src = """
import pgdorm as pg
from shop.models import Order

class BaseDomainTable(pg.Table, abstract=True, schema="grid"):
    pass

class Substation(BaseDomainTable):
    substation_id: pg.Col[int] = pg.pk()
    code: pg.Col[str] = pg.col()

def persist(rows):
    item = Order(total_cents=500)
    pg.insert_many(Substation, rows)
    return item
"""
    det = extract_python_details("python/grid/models.py", src, root_names=("python",))
    by_name = {s.name: s for s in det.result.symbols}
    assert by_name["BaseDomainTable"].kind_id == NodeKind.CLASS
    assert by_name["Substation"].kind_id == NodeKind.PG_TABLE
    assert by_name["code"].kind_id == NodeKind.PG_COLUMN

    writes_tbl = {e.target_key for e in det.result.edges if e.kind_id == EdgeKind.WRITES_TABLE}
    assert "py:grid.models.Substation" in writes_tbl
    assert "py:rows" not in writes_tbl

    writes_col = {e.target_key for e in det.result.edges if e.kind_id == EdgeKind.WRITES_COLUMN}
    assert "py:shop.models.Order.total_cents" in writes_col
