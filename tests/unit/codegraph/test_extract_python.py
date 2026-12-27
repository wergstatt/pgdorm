"""Unit tests for the Python 3.15 AST extractor (`_extract/_py_extract.py`)."""

import importlib
import sys
from pathlib import Path
from typing import Any

_ext: Any = importlib.import_module("pgdorm.codegraph._extract")
_py: Any = importlib.import_module("pgdorm.codegraph._extract._py_extract")
_types: Any = importlib.import_module("pgdorm.codegraph._extract._types")
EdgeKind = _ext.EdgeKind
LanguageKind = _ext.LanguageKind
NodeKind = _ext.NodeKind
extract_python_file = _ext.extract_python_file
detect_python_roots = _py.detect_python_roots
extract_python_details = _py.extract_python_details
module_name_for_path = _py.module_name_for_path
detect_language = _types.detect_language


def test_detect_language_and_python_roots(tmp_path: Path) -> None:
    assert detect_language("a.py") == LanguageKind.PYTHON
    assert detect_language("a.pyi") == LanguageKind.PYTHON
    assert detect_language("a.rs") is None
    assert detect_language("guide.md") == LanguageKind.MARKDOWN
    assert detect_language("README.txt") is None
    assert detect_language("a.ts") is None

    assert detect_python_roots(tmp_path) == ()

    bad = tmp_path / "pyproject.toml"
    bad.write_text("[tool.hatch\nbroken", encoding="utf-8")
    assert detect_python_roots(tmp_path) == ()

    bad.write_text(
        """
[tool.hatch.build.targets.wheel]
packages = ["python/pgdorm"]

[tool.pyright]
extraPaths = ["python", "tools", 123, ""]

[tool.pytest.ini_options]
pythonpath = ["examples"]

[tool.setuptools.packages.find]
where = ["src", "python"]
""",
        encoding="utf-8",
    )
    assert detect_python_roots(tmp_path) == ("python", "tools", "examples", "src")

    # Non-dict intermediate table gracefully returns empty.
    bad.write_text('tool = "not-a-table"\n', encoding="utf-8")
    assert detect_python_roots(tmp_path) == ()

    # Existing `python/` and `tools/` directories are auto-detected without pyproject.toml entries.
    (tmp_path / "python").mkdir()
    (tmp_path / "tools").mkdir()
    assert detect_python_roots(tmp_path) == ("python", "tools")


def test_module_name_for_path_variants() -> None:
    assert module_name_for_path("python/pkg/mod.py", ("python",)) == "pkg.mod"
    assert module_name_for_path("python/pkg/__init__.py", ("python",)) == "pkg"
    assert module_name_for_path("python/pkg/_native.pyi", ("python",)) == "pkg._native"
    assert module_name_for_path("standalone.py", ()) == "standalone"
    assert module_name_for_path("other/a.txt", ("python",)) == "other.a.txt"
    assert module_name_for_path("__init__.py", ()) == ""


def test_extract_python_pep810_pep695_and_pgdorm_semantics() -> None:
    lazy_kw = "lazy " if sys.version_info >= (3, 15) else ""
    src = f"""
import pgdorm as pgd
import os.path
{lazy_kw}import json as j
{lazy_kw}from pathlib import Path as P
from . import helper as h
from .sub import *
from .* import ignored_star
from pkg.models import Item as ItemAlias

type UserId = int
type Pair[T] = tuple[T, T]

COUNT: int = 1
raw_val = helper()
a, b = (1, 2)
__all__ = ["User", "fetch_users", 42]
__all__ = not_a_list()


class BaseEntity:
    pass


class User(pgd.Table):
    async def greet(self) -> str:
        return j.dumps({{"ok": True}})


class StatusType(pgd.TypeTable):
    pass


class Child(BaseEntity, get_base()):
    def build(self) -> User:
        return User()


def fetch_users() -> object:
    return pgd.select(User)


async def mutate() -> None:
    pgd.insert(User)
    pgd.update(StatusType)
    pgd.delete(User)
    pgd.merge(User)
    pgd.select(123)
    pgd.select(get_tbl())
    pgd.select(bare_name)
    select(User)
    pgd.select(User.col_ref)
    get_cb()()
    os.path.join("a", "b")
    h.ping()
    P("x")
    ItemAlias()
"""
    src = src.replace("from .* import ignored_star\n", "from . import *\n")
    det = extract_python_details("python/app/users.py", src, root_names=("python",))
    res = det.result

    sym_by_name = {s.name: s for s in res.symbols}
    assert sym_by_name["User"].kind_id == NodeKind.PG_TABLE
    assert sym_by_name["StatusType"].kind_id == NodeKind.PG_TABLE
    assert sym_by_name["BaseEntity"].kind_id == NodeKind.CLASS
    assert sym_by_name["greet"].kind_id == NodeKind.METHOD
    assert sym_by_name["UserId"].kind_id == NodeKind.TYPE_ALIAS
    assert sym_by_name["COUNT"].kind_id == NodeKind.VARIABLE
    assert sym_by_name["fetch_users"].kind_id == NodeKind.FUNCTION
    assert sym_by_name["mutate"].kind_id == NodeKind.FUNCTION
    assert det.aliases["pgd"] == "pgdorm"
    assert det.aliases["j"] == "json"
    assert det.aliases["P"] == "pathlib.Path"
    assert det.exported_names == frozenset({"User", "fetch_users"})

    reads = [e for e in res.edges if e.kind_id == EdgeKind.READS_TABLE]
    writes = [e for e in res.edges if e.kind_id == EdgeKind.WRITES_TABLE]
    assert {e.target_key for e in reads} >= {"py:app.users.User"}
    assert {e.target_key for e in writes} >= {"py:app.users.User", "py:app.users.StatusType"}
    assert any(
        e.kind_id == EdgeKind.EXTENDS and e.target_key == "py:pgdorm.Table" for e in res.edges
    )
    assert any(e.kind_id == EdgeKind.INSTANTIATES for e in res.edges)
    assert any(e.kind_id == EdgeKind.CALLS and e.target_key == "py:json.dumps" for e in res.edges)
    assert any(e.kind_id == EdgeKind.IMPORTS and e.target_key == "py:app.sub" for e in res.edges)
    assert any(e.kind_id == EdgeKind.IMPORTS and e.target_key == "py:app.helper" for e in res.edges)


def test_extract_python_init_reexports_and_relative_overflow() -> None:
    src = """
from ..deep import thing as th
from ...too_high import outer
from .core import Engine
from . import *
import bare

PUBLIC_CONST = 7
_PRIVATE = 9
"""
    det = extract_python_details("pkg/__init__.py", src)
    assert det.reexports == {
        "th": "deep.thing",
        "outer": "too_high.outer",
        "Engine": "pkg.core.Engine",
    }
    assert det.aliases["bare"] == "bare"
    assert det.exported_names == frozenset({"PUBLIC_CONST"})

    # Relative import with module=None and level=2 inside a regular module.
    mod_det = extract_python_details("a/b.py", "from .. import c\n")
    assert mod_det.aliases["c"] == "c"


def test_extract_python_bare_module_and_syntax_error() -> None:
    # No module name (standalone root file) + plain class without bases + no-args function.
    res = extract_python_file(
        "script.py",
        "class Plain:\n    X = 1\ndef noop():\n    return 1\n"
        "if __name__ == '__main__':\n    pass\n",
        module_name="",
    )
    assert any(s.qualified_name == "Plain" and s.signature == "class Plain" for s in res.symbols)
    assert any(s.signature == "def noop()" for s in res.symbols)

    # Empty relative import inside a top-level file with module_name="" hits empty-base branch.
    bare_star = extract_python_file("top.py", "from . import *\n", module_name="")
    assert not any(e.kind_id == EdgeKind.IMPORTS for e in bare_star.edges)

    # SyntaxError gracefully returns FILE node with 0 other symbols/edges.
    broken = extract_python_file("broken.py", "def bad(:\n    pass\n")
    assert len(broken.files) == 1
    assert len(broken.symbols) == 1
    assert broken.symbols[0].kind_id == NodeKind.FILE
    assert broken.edges == ()

    # Null byte ValueError also handled cleanly.
    nul = extract_python_file("nul.py", "x = 1\x00y = 2")
    assert len(nul.symbols) == 1
    assert nul.symbols[0].kind_id == NodeKind.FILE


def test_forward_calls_class_attrs_and_imported_refs() -> None:
    src = """
from app.constants import DIAGRAMS
from app import submod

def ping_a():
    submod.run()
    return ping_b(), Later(), DIAGRAMS

def ping_b():
    return DIAGRAMS

type LaterId = int
LATER_FLAG: bool = True

class Later:
    __pg_external_partition__: object | None = None
    DEFAULT_MODE = "range"
    def work(self):
        return ping_b()
"""
    det = extract_python_details("python/app/svc.py", src, root_names=("python",))
    res = det.result
    sym_by_q = {s.qualified_name: s for s in res.symbols}
    assert sym_by_q["app.svc.Later.__pg_external_partition__"].kind_id == NodeKind.VARIABLE
    assert sym_by_q["app.svc.Later.DEFAULT_MODE"].kind_id == NodeKind.VARIABLE
    assert any(
        e.kind_id == EdgeKind.CONTAINS
        and e.source_key == "py:app.svc.Later"
        and e.target_key == "py:app.svc.Later.__pg_external_partition__"
        for e in res.edges
    )
    assert any(
        e.kind_id == EdgeKind.CALLS
        and e.source_key == "py:app.svc.ping_a"
        and e.target_key == "py:app.svc.ping_b"
        for e in res.edges
    )
    assert any(
        e.kind_id == EdgeKind.INSTANTIATES
        and e.source_key == "py:app.svc.ping_a"
        and e.target_key == "py:app.svc.Later"
        for e in res.edges
    )
    refs = {(e.source_key, e.target_key) for e in res.edges if e.kind_id == EdgeKind.REFERENCES}
    assert ("py:app.svc.ping_a", "py:app.constants.DIAGRAMS") in refs
    assert ("py:app.svc.ping_b", "py:app.constants.DIAGRAMS") in refs
    assert not any(tgt == "py:app.submod" for _, tgt in refs)

    # `import X as Y` inside `__init__.py` registers a package re-export.
    init_det = extract_python_details(
        "python/pkg/__init__.py", "import pkg.enums as enums\n", root_names=("python",)
    )
    assert init_det.reexports == {"enums": "pkg.enums"}


def test_writable_cte_atomic_grouping_and_sync_ast_builder_tagging() -> None:
    src = """
import pgdorm as pgd

class Parent(pgd.Table):
    parent_id: pgd.Col[int] = pgd.pk()

class Child(pgd.Table):
    child_id: pgd.Col[int] = pgd.pk()


async def single_var_writable_cte(pool) -> None:
    inp = pgd.cte("inp", pgd.select(Parent))
    ins: object = pgd.cte("ins", pgd.merge(Parent).returning(Parent.parent_id))
    a, b = pgd.cte("tup", pgd.select(Parent)), 1
    stmt = pgd.with_(inp, ins, query=pgd.insert(Child).values(child_id=1))
    await pool.all(stmt)


async def two_writable_ctes(pool) -> None:
    await pool.all(
        pgd.with_(
            pgd.cte("p1", pgd.insert(Parent).values(parent_id=1)),
            query=pgd.insert(Child).values(child_id=1),
        )
    )
    await pool.all(
        pgd.with_(
            pgd.cte("p2", pgd.delete(Parent)),
            query=pgd.insert(Child).values(child_id=2),
        )
    )


def pure_sync_builder():
    opts = {}
    opts.update({"k": 1})
    return pgd.insert(Parent).values(parent_id=1), pgd.insert(Child).values(child_id=2)


def sync_executor_writer(conn) -> None:
    conn.insert(Parent(parent_id=1))
    conn.insert(Child(child_id=2))


def sync_tx_builder(pool) -> None:
    with pool.transaction():
        pgd.insert(Parent).values(parent_id=1)
"""
    det = extract_python_details("python/app/wcte.py", src, root_names=("python",))
    writes = [
        (
            e.source_key.rsplit(".", maxsplit=1)[-1],
            e.target_key.rsplit(".", maxsplit=1)[-1],
            e.detail,
        )
        for e in det.result.edges
        if e.kind_id == EdgeKind.WRITES_TABLE
    ]

    var_cte = [d for fn, _, d in writes if fn == "single_var_writable_cte"]
    assert len(var_cte) == 2
    assert var_cte[0] == var_cte[1]
    assert var_cte[0].startswith("cte:")

    two_cte = [d for fn, _, d in writes if fn == "two_writable_ctes"]
    assert len(two_cte) == 4
    assert len(set(two_cte)) == 2
    assert all(d.startswith("cte:") for d in two_cte)

    builder = [(t, d) for fn, t, d in writes if fn == "pure_sync_builder"]
    assert builder == [("Parent", "builder"), ("Child", "builder")]

    sync_exec = [(t, d) for fn, t, d in writes if fn == "sync_executor_writer"]
    assert sync_exec == [("Parent", ""), ("Child", "")]

    sync_tx = [(t, d) for fn, t, d in writes if fn == "sync_tx_builder"]
    assert sync_tx == [("Parent", "transaction")]


def test_pg_table_and_column_comment_extraction() -> None:
    src = """
import pgdorm as pgd
from pgdorm import Col

ROOM_DOC = "Dormitory sleeping quarters."


class Room(pgd.Table, schema="dorm", comment=ROOM_DOC):
    room_id: Col[int] = pgd.pk(comment="Primary room identifier.")
    code: Col[str] = pgd.col(unique=True, comment="Short room code.")


class Guest(pgd.Table, schema="dorm", comment="Registered guests."):
    guest_id: Col[int] = pgd.pk()


class DynamicNote(pgd.Table, schema="dorm", comment=compute_doc()):
    dynamic_note_id: Col[int] = pgd.pk()
"""
    det = extract_python_details("python/dorm/comments.py", src, root_names=("python",))
    by_q = {s.qualified_name: s for s in det.result.symbols}
    assert ("comment", "Dormitory sleeping quarters.") in by_q["dorm.comments.Room"].metadata
    assert ("comment", "Registered guests.") in by_q["dorm.comments.Guest"].metadata
    assert not any(k == "comment" for k, _ in by_q["dorm.comments.DynamicNote"].metadata)
    assert ("comment", "Primary room identifier.") in by_q["dorm.comments.Room.room_id"].metadata
    assert ("comment", "Short room code.") in by_q["dorm.comments.Room.code"].metadata


def test_abstract_false_subclass_and_list_insert_shorthand() -> None:
    src = """
import pgdorm as pgd
from shop.models import Item, RemoteBase

class ConcreteSub(RemoteBase, abstract=False):
    concrete_sub_id: pgd.Col[int] = pgd.pk()

async def bulk_writer(pool) -> None:
    await pool.insert([Item(sku="A"), Item(sku="B")])
    await pool.execute(pgd.insert([Item(sku="C")]))
"""
    det = extract_python_details("python/shop/bulk.py", src, root_names=("python",))
    assert "shop.bulk.ConcreteSub" not in det.class_is_abstract
    writes = [
        e.target_key
        for e in det.result.edges
        if e.kind_id == EdgeKind.WRITES_TABLE and e.source_key == "py:shop.bulk.bulk_writer"
    ]
    assert writes == ["py:shop.models.Item", "py:shop.models.Item"]
