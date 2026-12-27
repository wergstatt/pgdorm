"""Pure-Python Rust symbol, impl, use-tree, and PyO3 attribute extractor."""

import re
from dataclasses import dataclass

from pgdorm.codegraph._extract._rs_items import (
    CONST_RE,
    FN_RE,
    IMPL_TYPE_RE,
    USE_RE,
    Pyo3Export,
    RustImplMeta,
    RustParseCtx,
    collect_attr_block,
    extract_body_calls,
    extract_impl_block,
    find_block_end,
    is_pub,
    parse_pyo3_attrs,
    parse_use_statement,
    rs_qname,
)
from pgdorm.codegraph._extract._rs_lex import strip_rust_comments_and_strings
from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExtractedEdge,
    ExtractedSymbol,
    ExtractionResult,
    LanguageKind,
    NodeKind,
    make_file_record,
    make_file_symbol,
)

_MOD_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?mod\s+([A-Za-z_]\w*)")
_STRUCT_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?struct\s+([A-Za-z_]\w*)")
_ENUM_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?enum\s+([A-Za-z_]\w*)")
_TRAIT_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?(?:unsafe\s+)?trait\s+([A-Za-z_]\w*)")
_TYPE_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?type\s+([A-Za-z_]\w*)")
_STATIC_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?static\s+(?:mut\s+)?([A-Za-z_]\w*)\s*:")
_CREATE_EXC_RE = re.compile(r"^create_exception!\s*\(\s*[^,]+,\s*([A-Za-z_]\w*)\s*,")


@dataclass(frozen=True, kw_only=True, slots=True)
class RustFileDetails:
    result: ExtractionResult
    module_prefix: str
    uses: tuple[tuple[str, str, int], ...]
    pub_reexports: tuple[tuple[str, str], ...]
    pyo3_exports: tuple[Pyo3Export, ...]
    impl_blocks: tuple[RustImplMeta, ...]


def rust_module_prefix(file_path: str) -> str:
    norm = file_path.replace("\\", "/")
    if "/src/" in norm:
        rel = norm.split("/src/", maxsplit=1)[1]
    elif norm.startswith("src/"):
        rel = norm[4:]
    else:
        rel = norm
    rel = rel.removesuffix(".rs")
    parts = [p for p in rel.split("/") if p]
    if parts and parts[-1] in ("lib", "main", "mod"):
        parts.pop()
    return "::".join(parts)


def _scan_local_defs(stripped_lines: list[str]) -> tuple[set[str], set[str]]:
    local_fns: set[str] = set()
    local_types: set[str] = set()
    depth = 0
    for line in stripped_lines:
        s = line.strip()
        if depth == 0:
            if (mf := FN_RE.match(s)) is not None:
                local_fns.add(mf.group(1))
            for pat in (_STRUCT_RE, _ENUM_RE, _TRAIT_RE):
                if (mt := pat.match(s)) is not None:
                    local_types.add(mt.group(1))
        depth += line.count("{") - line.count("}")
    return local_fns, local_types


def _match_simple_item(sline: str) -> tuple[str, NodeKind, bool] | None:
    for regex, kind, has_block in (
        (_MOD_RE, NodeKind.MODULE, True),
        (_STRUCT_RE, NodeKind.STRUCT, True),
        (_ENUM_RE, NodeKind.ENUM, True),
        (_TRAIT_RE, NodeKind.TRAIT, True),
        (_TYPE_RE, NodeKind.TYPE_ALIAS, False),
        (CONST_RE, NodeKind.VARIABLE, False),
        (_STATIC_RE, NodeKind.VARIABLE, False),
    ):
        if (m := regex.match(sline)) is not None:
            return m.group(1), kind, has_block
    return None


def _emit_top_symbol(
    ctx: RustParseCtx,
    file_key: str,
    *,
    name: str,
    kind: NodeKind,
    sig: str,
    start_line: int,
    end_line: int,
    exported: bool,
) -> str:
    qname = rs_qname(ctx.prefix, name)
    sym_key = f"rs:{qname}"
    ctx.symbols.append(
        ExtractedSymbol(
            file_path=ctx.file_path,
            symbol_key=sym_key,
            kind_id=int(kind),
            language_id=int(LanguageKind.RUST),
            name=name,
            qualified_name=qname,
            signature=sig,
            start_line=start_line,
            end_line=end_line,
            is_exported=exported,
        )
    )
    ctx.edges.append(
        ExtractedEdge(
            file_path=ctx.file_path,
            source_key=file_key,
            target_key=sym_key,
            kind_id=int(EdgeKind.CONTAINS),
            line=start_line,
        )
    )
    return sym_key


def _handle_use_item(ctx: RustParseCtx, file_key: str, idx: int) -> int:
    use_line = idx + 1
    is_pub_use, items, next_idx = parse_use_statement(ctx.stripped_lines, idx)
    for target_path, local_name in items:
        ctx.uses.append((local_name, target_path, use_line))
        ctx.edges.append(
            ExtractedEdge(
                file_path=ctx.file_path,
                source_key=file_key,
                target_key=f"rs:{target_path}",
                kind_id=int(EdgeKind.IMPORTS),
                line=use_line,
            )
        )
        if is_pub_use:
            ctx.pub_reexports.append((local_name, target_path))
    return next_idx


def _handle_top_fn(
    ctx: RustParseCtx,
    file_key: str,
    idx: int,
    fname: str,
    pending_attrs: list[str],
) -> int:
    end_idx = find_block_end(ctx.stripped_lines, idx)
    sym_key = _emit_top_symbol(
        ctx,
        file_key,
        name=fname,
        kind=NodeKind.FUNCTION,
        sig=ctx.raw_lines[idx].strip().split("{", maxsplit=1)[0].strip(),
        start_line=idx + 1,
        end_line=end_idx + 1,
        exported=is_pub(ctx.stripped_lines[idx].strip()),
    )
    _, _, is_pyfn, py_name = parse_pyo3_attrs(pending_attrs)
    if is_pyfn:
        ctx.pyo3_exports.append(
            Pyo3Export(
                kind="pyfunction",
                rust_name=fname,
                python_name=py_name or fname,
                owner="",
                symbol_key=sym_key,
                line=idx + 1,
            )
        )
    extract_body_calls(ctx, idx, end_idx, source_key=sym_key, owner="", local_fns=ctx.local_fns)
    return end_idx + 1


def _handle_simple_item(
    ctx: RustParseCtx,
    file_key: str,
    idx: int,
    item: tuple[str, NodeKind, bool],
    pending_attrs: list[str],
) -> int:
    name, kind, has_block = item
    end_idx = find_block_end(ctx.stripped_lines, idx) if has_block else idx
    sym_key = _emit_top_symbol(
        ctx,
        file_key,
        name=name,
        kind=kind,
        sig=ctx.raw_lines[idx].strip().split("{", maxsplit=1)[0].rstrip(";").strip(),
        start_line=idx + 1,
        end_line=end_idx + 1,
        exported=is_pub(ctx.stripped_lines[idx].strip()),
    )
    is_pycls, _, _, py_name = parse_pyo3_attrs(pending_attrs)
    if is_pycls and kind in (NodeKind.STRUCT, NodeKind.ENUM):
        ctx.pyo3_exports.append(
            Pyo3Export(
                kind="pyclass",
                rust_name=name,
                python_name=py_name or name,
                owner="",
                symbol_key=sym_key,
                line=idx + 1,
            )
        )
    return end_idx + 1


def _handle_create_exc(ctx: RustParseCtx, file_key: str, idx: int, ename: str, rline: str) -> int:
    sym_key = _emit_top_symbol(
        ctx,
        file_key,
        name=ename,
        kind=NodeKind.CLASS,
        sig=rline,
        start_line=idx + 1,
        end_line=idx + 1,
        exported=True,
    )
    ctx.pyo3_exports.append(
        Pyo3Export(
            kind="exception",
            rust_name=ename,
            python_name=ename,
            owner="",
            symbol_key=sym_key,
            line=idx + 1,
        )
    )
    return idx + 1


def _handle_impl_item(ctx: RustParseCtx, idx: int, pending: list[str]) -> int:
    _, is_pymethods, _, _ = parse_pyo3_attrs(pending)
    end_idx = find_block_end(ctx.stripped_lines, idx)
    if (meta := extract_impl_block(ctx, idx, end_idx, is_pymethods=is_pymethods)) is not None:
        ctx.impl_blocks.append(meta)
    return end_idx + 1


def _step_top_item(ctx: RustParseCtx, file_key: str, idx: int, pending: list[str]) -> int:
    sline = ctx.stripped_lines[idx].strip()
    rline = ctx.raw_lines[idx].strip()
    if not sline:
        return idx + 1
    if rline.startswith("#["):
        attr_text, nxt = collect_attr_block(ctx.raw_lines, idx)
        pending.append(attr_text)
        return nxt
    if USE_RE.match(sline):
        nxt = _handle_use_item(ctx, file_key, idx)
    elif (m_exc := _CREATE_EXC_RE.match(sline)) is not None:
        nxt = _handle_create_exc(ctx, file_key, idx, m_exc.group(1), rline)
    elif sline.startswith(("impl", "unsafe impl")) and ("{" in sline or IMPL_TYPE_RE.match(sline)):
        nxt = _handle_impl_item(ctx, idx, pending)
    elif (m_fn := FN_RE.match(sline)) is not None:
        nxt = _handle_top_fn(ctx, file_key, idx, m_fn.group(1), pending)
    elif (simple := _match_simple_item(sline)) is not None:
        nxt = _handle_simple_item(ctx, file_key, idx, simple, pending)
    else:
        nxt = idx + 1
    pending.clear()
    return nxt


def extract_rust_details(file_path: str, source: str, *, mtime_ns: int = 0) -> RustFileDetails:
    prefix = rust_module_prefix(file_path)
    file_rec = make_file_record(file_path, int(LanguageKind.RUST), source, mtime_ns=mtime_ns)
    file_sym = make_file_symbol(file_path, int(LanguageKind.RUST), source)
    raw_lines = source.splitlines()
    stripped_lines = strip_rust_comments_and_strings(source).splitlines()
    if len(stripped_lines) < len(raw_lines):
        stripped_lines.extend([""] * (len(raw_lines) - len(stripped_lines)))
    local_fns, local_types = _scan_local_defs(stripped_lines)
    ctx = RustParseCtx(
        file_path=file_path,
        prefix=prefix,
        raw_lines=raw_lines,
        stripped_lines=stripped_lines,
        local_fns=local_fns,
        local_types=local_types,
        symbols=[file_sym],
    )
    pending: list[str] = []
    idx = 0
    while idx < len(raw_lines):
        idx = _step_top_item(ctx, file_sym.symbol_key, idx, pending)
    return RustFileDetails(
        result=ExtractionResult(
            files=(file_rec,), symbols=tuple(ctx.symbols), edges=tuple(ctx.edges)
        ),
        module_prefix=prefix,
        uses=tuple(ctx.uses),
        pub_reexports=tuple(ctx.pub_reexports),
        pyo3_exports=tuple(ctx.pyo3_exports),
        impl_blocks=tuple(ctx.impl_blocks),
    )


def extract_rust_file(file_path: str, source: str, *, mtime_ns: int = 0) -> ExtractionResult:
    return extract_rust_details(file_path, source, mtime_ns=mtime_ns).result
