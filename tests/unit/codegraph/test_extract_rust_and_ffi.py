"""Unit tests for Rust lexer/extractor (`_rs_lex.py`, `_rs_extract.py`)."""

import importlib
from typing import Any

_ext: Any = importlib.import_module("pgdorm.codegraph._extract")
_rs: Any = importlib.import_module("pgdorm.codegraph._extract._rs_extract")
_rs_lex: Any = importlib.import_module("pgdorm.codegraph._extract._rs_lex")
EdgeKind = _ext.EdgeKind
NodeKind = _ext.NodeKind
extract_rust_file = _ext.extract_rust_file
extract_rust_details = _rs.extract_rust_details
strip_rust_comments_and_strings = _rs_lex.strip_rust_comments_and_strings


def test_strip_rust_comments_and_strings_edge_cases() -> None:
    sample = """
// fn fake_comment()
/* outer /* nested */ still comment */
let s = "hello \\"world\\"\\n";
let r1 = r"raw string";
let r2 = r#"raw "hash" string"#;
let r3 = br#"byte raw"#;
let b1 = b"bytes";
let b2 = b'x';
let c1 = 'a';
let c2 = '\\n';
let lt: &'a str = foo_r#;
let unterm_raw = r#no_quote;
let unterm_str = "never ends
"""
    stripped = strip_rust_comments_and_strings(sample)
    assert "fake_comment" not in stripped
    assert "nested" not in stripped
    assert "raw string" not in stripped
    assert "hash" not in stripped
    assert "byte raw" not in stripped
    assert "bytes" not in stripped
    assert "&'a str" in stripped
    assert "foo_r#" in stripped
    assert "r#no_quote" in stripped
    # Line count preserved exactly.
    assert stripped.count("\n") == sample.count("\n")

    # Unterminated raw string and bare trailing backslash in quoted string.
    assert "end" not in strip_rust_comments_and_strings('let x = r#"no end')
    assert strip_rust_comments_and_strings('let x = "a\\') == "let x =    "
    assert strip_rust_comments_and_strings("let x = bar_r#ident;").strip() == "let x = bar_r#ident;"
    assert strip_rust_comments_and_strings("let x = br#not_str;").strip() == "let x = br#not_str;"


def test_extract_rust_items_impl_and_pyo3_metadata() -> None:
    src = """
use crate::errors::{self, DbError, WireErr as W};
use crate::core::Runner;
pub mod sub;

create_exception!(pgdorm._pgdorm, PostgresError, PyException);

#[pyclass(
    name = "RustPool"
)]
#[pyo3(frozen)]
#[doc = "pool wrapper"]
pub struct PyPool {
    inner: usize,
}

#[allow(dead_code)]
#[pymethods]
impl PyPool {
    #[pyo3(name = "execute")]
    #[doc = "run"]
    pub fn exec_sql(&self) -> usize {
        helper_fn();
        if (true) {
            return 1;
        }
        0
    }

    pub fn close(&self) {}
}

impl Runner for PyPool {
    fn run(&self) {
        self.close();
    }
}

#[pyfunction]
#[pyo3(name = "parse_dsn")]
pub fn py_parse_dsn() {
    helper_fn();
}

pub enum State {
    Ready,
}

pub trait Executor {
    fn step(&self);
}

pub type AliasId = u64;

fn helper_fn() {}

fn no_body_sig() -> usize;
"""
    det = extract_rust_details("crates/pgdorm-py/src/pool/mod.rs", src)
    res = det.result
    sym_by_name = {s.name: s for s in res.symbols}
    assert sym_by_name["sub"].kind_id == NodeKind.MODULE
    assert sym_by_name["PyPool"].kind_id == NodeKind.STRUCT
    assert sym_by_name["exec_sql"].kind_id == NodeKind.METHOD
    assert sym_by_name["State"].kind_id == NodeKind.ENUM
    assert sym_by_name["Executor"].kind_id == NodeKind.TRAIT
    assert sym_by_name["AliasId"].kind_id == NodeKind.TYPE_ALIAS
    assert sym_by_name["py_parse_dsn"].kind_id == NodeKind.FUNCTION
    assert sym_by_name["PostgresError"].kind_id == NodeKind.CLASS

    # Start/end lines captured accurately for brace blocks and semicolon items.
    assert sym_by_name["PyPool"].start_line < sym_by_name["PyPool"].end_line
    assert sym_by_name["no_body_sig"].start_line == sym_by_name["no_body_sig"].end_line

    # Imports expanded (including self and alias stripping).
    imp_targets = {e.target_key for e in res.edges if e.kind_id == EdgeKind.IMPORTS}
    assert imp_targets == {
        "rs:crate::errors",
        "rs:crate::errors::DbError",
        "rs:crate::errors::WireErr",
        "rs:crate::core::Runner",
    }
    assert any(e.kind_id == EdgeKind.IMPLEMENTS and e.target_key == "rs:Runner" for e in res.edges)
    assert any(
        e.kind_id == EdgeKind.CALLS and e.target_key == "rs:pool::helper_fn" for e in res.edges
    )

    exp_map = {(e.kind, e.rust_name): (e.python_name, e.owner) for e in det.pyo3_exports}
    assert exp_map[("exception", "PostgresError")] == ("PostgresError", "")
    assert exp_map[("pyclass", "PyPool")] == ("RustPool", "")
    assert exp_map[("pymethod", "exec_sql")] == ("execute", "PyPool")
    assert exp_map[("pymethod", "close")] == ("close", "PyPool")
    assert exp_map[("pyfunction", "py_parse_dsn")] == ("parse_dsn", "")


def test_extract_rust_root_file_and_unclosed_brace() -> None:
    res = extract_rust_file("lib.rs", "use foo;\npub struct Open {\n  x: i32\n")
    assert any(s.qualified_name == "Open" and s.end_line == 3 for s in res.symbols)
    assert any(e.kind_id == EdgeKind.IMPORTS and e.target_key == "rs:foo" for e in res.edges)

    # Top-level non-item line (e.g. const) and braced `use` with empty item / no prefix.
    res2 = extract_rust_file(
        "src/misc.rs",
        "use {a, , self};\nconst X: i32 = 1;\n#[allow(unused)]\nstruct S {}\n",
    )
    assert {e.target_key for e in res2.edges if e.kind_id == EdgeKind.IMPORTS} == {"rs:a"}
    assert any(s.name == "S" for s in res2.symbols)

    # Multi-line attribute reaching EOF without closing bracket still terminates cleanly.
    res3 = extract_rust_file("eof_attr.rs", '#[pyclass(\n    name = "X"')
    assert len(res3.symbols) == 1


def test_extract_rust_const_static_multiline_use_and_self_calls() -> None:
    src = """
pub use crate::a::{
    alpha,
    nested::{beta, gamma as g, self as ns},
    ,
};
pub use crate::single as renamed_single;
pub const MAX_ROWS: usize = 100;
static GLOBAL_COUNT: i64 = 0;

pub struct Engine;

impl Engine {
    pub const VERSION: u32 = 1;
    pub fn start() {
        Self::helper();
    }
    fn helper() {}
}
"""
    det = extract_rust_details("crates/pgdorm-ir/src/engine.rs", src)
    sym_by_q = {s.qualified_name: s for s in det.result.symbols}
    assert sym_by_q["engine::MAX_ROWS"].kind_id == NodeKind.VARIABLE
    assert sym_by_q["engine::GLOBAL_COUNT"].kind_id == NodeKind.VARIABLE
    assert sym_by_q["engine::Engine::VERSION"].kind_id == NodeKind.VARIABLE
    assert any(
        e.kind_id == EdgeKind.CONTAINS
        and e.source_key == "rs:engine::Engine"
        and e.target_key == "rs:engine::Engine::VERSION"
        for e in det.result.edges
    )
    assert any(
        e.kind_id == EdgeKind.CALLS
        and e.source_key == "rs:engine::Engine::start"
        and e.target_key == "rs:engine::Engine::helper"
        for e in det.result.edges
    )
    assert dict(det.pub_reexports) == {
        "alpha": "crate::a::alpha",
        "beta": "crate::a::nested::beta",
        "g": "crate::a::nested::gamma",
        "ns": "crate::a::nested",
        "renamed_single": "crate::single",
    }
    # Bare empty use expression and braced self-without-prefix are ignored safely.
    assert extract_rust_file("empty_use.rs", "use ;\nuse {self};\n").edges == ()
