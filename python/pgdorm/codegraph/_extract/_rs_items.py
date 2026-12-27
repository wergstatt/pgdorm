"""Rust call-body extraction and `impl` block helpers."""

import re
from dataclasses import dataclass, field

from pgdorm.codegraph._extract._rs_use import (
    USE_RE,
    collect_attr_block,
    find_block_end,
    is_pub,
    parse_pyo3_attrs,
    parse_use_statement,
    rs_qname,
)
from pgdorm.codegraph._extract._types import (
    EdgeKind,
    ExtractedEdge,
    ExtractedSymbol,
    LanguageKind,
    NodeKind,
)

_RS_KEYWORDS: frozenset[str] = frozenset(
    {
        "if",
        "else",
        "while",
        "for",
        "loop",
        "match",
        "return",
        "break",
        "continue",
        "let",
        "mut",
        "const",
        "static",
        "fn",
        "pub",
        "struct",
        "enum",
        "trait",
        "impl",
        "type",
        "mod",
        "use",
        "where",
        "as",
        "in",
        "ref",
        "move",
        "async",
        "await",
        "unsafe",
        "extern",
        "crate",
        "super",
        "self",
        "Self",
        "Some",
        "None",
        "Ok",
        "Err",
    }
)
CONST_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?const\s+([A-Za-z_]\w*)\s*:")
FN_RE = re.compile(
    r"^(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(?:const\s+)?"
    r'(?:extern\s+(?:"[^"]*"\s+)?)?fn\s+([A-Za-z_]\w*)'
)
IMPL_FOR_RE = re.compile(
    r"^(?:unsafe\s+)?impl(?:<[^>]*>)?\s+([A-Za-z_][\w:]*)(?:<[^>]*>)?\s+for\s+([A-Za-z_][\w:]*)"
)
IMPL_TYPE_RE = re.compile(r"^(?:unsafe\s+)?impl(?:<[^>]*>)?\s+([A-Za-z_][\w:]*)")
_CALL_RE = re.compile(r"(?:(\.)|([A-Za-z_]\w*(?:::[A-Za-z_]\w*)*))\s*(?:::<[^>]*>)?\s*\(")
_METHOD_CALL_RE = re.compile(r"\.([A-Za-z_]\w*)\s*(?:::<[^>]*>)?\s*\(")


@dataclass(frozen=True, kw_only=True, slots=True)
class Pyo3Export:
    kind: str
    rust_name: str
    python_name: str
    owner: str
    symbol_key: str
    line: int


@dataclass(frozen=True, kw_only=True, slots=True)
class RustImplMeta:
    owner_name: str
    trait_name: str
    member_keys: tuple[str, ...]
    line: int


@dataclass(frozen=True, kw_only=True, slots=True)
class RustParseCtx:
    file_path: str
    prefix: str
    raw_lines: list[str]
    stripped_lines: list[str]
    local_fns: set[str]
    local_types: set[str]
    symbols: list[ExtractedSymbol] = field(default_factory=list)
    edges: list[ExtractedEdge] = field(default_factory=list)
    uses: list[tuple[str, str, int]] = field(default_factory=list)
    pub_reexports: list[tuple[str, str]] = field(default_factory=list)
    pyo3_exports: list[Pyo3Export] = field(default_factory=list)
    impl_blocks: list[RustImplMeta] = field(default_factory=list)


def _emit_call_edge(
    ctx: RustParseCtx,
    seen: set[tuple[str, int]],
    source_key: str,
    target: str,
    line_no: int,
) -> None:
    if (target, line_no) in seen:
        return
    seen.add((target, line_no))
    ctx.edges.append(
        ExtractedEdge(
            file_path=ctx.file_path,
            source_key=source_key,
            target_key=target,
            kind_id=int(EdgeKind.CALLS),
            line=line_no,
        )
    )


def _resolve_call_target(callee: str, prefix: str, owner: str, local_fns: set[str]) -> str:
    if callee.startswith("Self::") and owner:
        return f"rs:{rs_qname(prefix, owner, callee[6:])}"
    if "::" not in callee and callee in local_fns:
        return f"rs:{rs_qname(prefix, callee)}"
    return f"rs:{callee}"


def _scan_line_calls(
    ctx: RustParseCtx,
    body_text: str,
    line_no: int,
    *,
    source_key: str,
    owner: str,
    local_fns: set[str],
    seen: set[tuple[str, int]],
) -> None:
    for mm in _METHOD_CALL_RE.finditer(body_text):
        mname = mm.group(1)
        if mname not in _RS_KEYWORDS:
            tgt = (
                f"rs:{rs_qname(ctx.prefix, owner, mname)}"
                if (owner and mname in local_fns)
                else f"rs:{mname}"
            )
            _emit_call_edge(ctx, seen, source_key, tgt, line_no)
    for cm in _CALL_RE.finditer(body_text):
        callee = None if cm.group(1) else cm.group(2)
        if callee and callee not in _RS_KEYWORDS:
            tgt = _resolve_call_target(callee, ctx.prefix, owner, local_fns)
            _emit_call_edge(ctx, seen, source_key, tgt, line_no)


def extract_body_calls(
    ctx: RustParseCtx,
    start_idx: int,
    end_idx: int,
    *,
    source_key: str,
    owner: str,
    local_fns: set[str],
) -> None:
    seen: set[tuple[str, int]] = set()
    for idx in range(start_idx, end_idx + 1):
        line = ctx.stripped_lines[idx]
        if idx == start_idx:
            if "{" not in line:
                continue
            body_text = line[line.find("{") :]
        else:
            body_text = line
        _scan_line_calls(
            ctx,
            body_text,
            idx + 1,
            source_key=source_key,
            owner=owner,
            local_fns=local_fns,
            seen=seen,
        )


def _parse_impl_header(header: str) -> tuple[str, str] | None:
    if (m_for := IMPL_FOR_RE.match(header)) is not None:
        return (
            m_for.group(2).rsplit("::", maxsplit=1)[-1],
            m_for.group(1).rsplit("::", maxsplit=1)[-1],
        )
    if (m_ty := IMPL_TYPE_RE.match(header)) is not None:
        return m_ty.group(1).rsplit("::", maxsplit=1)[-1], ""
    return None


def _emit_impl_const(ctx: RustParseCtx, idx: int, owner: str, owner_key: str, cname: str) -> str:
    qname = rs_qname(ctx.prefix, owner, cname)
    sym_key = f"rs:{qname}"
    ctx.symbols.append(
        ExtractedSymbol(
            file_path=ctx.file_path,
            symbol_key=sym_key,
            kind_id=int(NodeKind.VARIABLE),
            language_id=int(LanguageKind.RUST),
            name=cname,
            qualified_name=qname,
            signature=ctx.raw_lines[idx].strip().rstrip(";").strip(),
            start_line=idx + 1,
            end_line=idx + 1,
            is_exported=is_pub(ctx.stripped_lines[idx].strip()),
        )
    )
    ctx.edges.append(
        ExtractedEdge(
            file_path=ctx.file_path,
            source_key=owner_key,
            target_key=sym_key,
            kind_id=int(EdgeKind.CONTAINS),
            line=idx + 1,
        )
    )
    return sym_key


def _emit_impl_method(
    ctx: RustParseCtx,
    idx: int,
    owner: str,
    owner_key: str,
    mname: str,
    *,
    is_pymethods: bool,
    pending: list[str],
    all_fns: set[str],
) -> tuple[str, int]:
    mend = find_block_end(ctx.stripped_lines, idx)
    qname = rs_qname(ctx.prefix, owner, mname)
    sym_key = f"rs:{qname}"
    ctx.symbols.append(
        ExtractedSymbol(
            file_path=ctx.file_path,
            symbol_key=sym_key,
            kind_id=int(NodeKind.METHOD),
            language_id=int(LanguageKind.RUST),
            name=mname,
            qualified_name=qname,
            signature=ctx.raw_lines[idx].strip().split("{", maxsplit=1)[0].strip(),
            start_line=idx + 1,
            end_line=mend + 1,
            is_exported=is_pub(ctx.stripped_lines[idx].strip()),
        )
    )
    ctx.edges.append(
        ExtractedEdge(
            file_path=ctx.file_path,
            source_key=owner_key,
            target_key=sym_key,
            kind_id=int(EdgeKind.CONTAINS),
            line=idx + 1,
        )
    )
    if is_pymethods:
        _, _, _, py_override = parse_pyo3_attrs(pending)
        ctx.pyo3_exports.append(
            Pyo3Export(
                kind="pymethod",
                rust_name=mname,
                python_name=py_override or mname,
                owner=owner,
                symbol_key=sym_key,
                line=idx + 1,
            )
        )
    extract_body_calls(ctx, idx, mend, source_key=sym_key, owner=owner, local_fns=all_fns)
    return sym_key, mend + 1


def extract_impl_block(
    ctx: RustParseCtx, start_idx: int, end_idx: int, *, is_pymethods: bool
) -> RustImplMeta | None:
    parsed = _parse_impl_header(ctx.stripped_lines[start_idx].strip())
    if parsed is None:
        return None
    owner, trait_name = parsed
    owner_key = f"rs:{rs_qname(ctx.prefix, owner)}" if owner in ctx.local_types else f"rs:{owner}"
    if trait_name:
        ctx.edges.append(
            ExtractedEdge(
                file_path=ctx.file_path,
                source_key=owner_key,
                target_key=f"rs:{trait_name}",
                kind_id=int(EdgeKind.IMPLEMENTS),
                line=start_idx + 1,
            )
        )
    impl_methods = {
        m.group(1)
        for k in range(start_idx + 1, end_idx)
        if (m := FN_RE.match(ctx.stripped_lines[k].strip())) is not None
    }
    all_fns = ctx.local_fns | impl_methods
    member_keys: list[str] = []
    pending: list[str] = []
    idx = start_idx + 1
    while idx < end_idx:
        sline = ctx.stripped_lines[idx].strip()
        rline = ctx.raw_lines[idx].strip()
        if not sline:
            idx += 1
        elif rline.startswith("#["):
            attr_text, idx = collect_attr_block(ctx.raw_lines, idx)
            pending.append(attr_text)
        elif (mc := CONST_RE.match(sline)) is not None:
            member_keys.append(_emit_impl_const(ctx, idx, owner, owner_key, mc.group(1)))
            pending.clear()
            idx += 1
        elif (mf := FN_RE.match(sline)) is not None:
            sym_key, idx = _emit_impl_method(
                ctx,
                idx,
                owner,
                owner_key,
                mf.group(1),
                is_pymethods=is_pymethods,
                pending=pending,
                all_fns=all_fns,
            )
            member_keys.append(sym_key)
            pending.clear()
        else:
            pending.clear()
            idx += 1
    return RustImplMeta(
        owner_name=owner,
        trait_name=trait_name,
        member_keys=tuple(member_keys),
        line=start_idx + 1,
    )


__all__ = [
    "CONST_RE",
    "FN_RE",
    "IMPL_FOR_RE",
    "IMPL_TYPE_RE",
    "USE_RE",
    "Pyo3Export",
    "RustImplMeta",
    "RustParseCtx",
    "collect_attr_block",
    "extract_body_calls",
    "extract_impl_block",
    "find_block_end",
    "is_pub",
    "parse_pyo3_attrs",
    "parse_use_statement",
    "rs_qname",
]
