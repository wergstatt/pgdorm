"""PostgreSQL PGCOPY binary and text chunk encoders."""

import struct
from collections.abc import Callable

from pgdorm.runtime._primitives import _codecs_oids as oids
from pgdorm.runtime._primitives._codecs_enc import get_binary_encoder

_I16 = struct.Struct("!h")
_I32 = struct.Struct("!i")
_COPY_I16 = struct.Struct("!ih").pack
_COPY_I32 = struct.Struct("!ii").pack
_COPY_I64 = struct.Struct("!iq").pack
_COPY_F64 = struct.Struct("!id").pack
_COPY_BOOL_T = b"\x00\x00\x00\x01\x01"
_COPY_BOOL_F = b"\x00\x00\x00\x01\x00"
_COPY_NULL = b"\xff\xff\xff\xff"
_COPY_HEADER = b"PGCOPY\n\xff\r\n\x00\x00\x00\x00\x00\x00\x00\x00\x00"
_PACK_I32 = _I32.pack
_TEXT_OIDS = frozenset(
    {oids.OID_TEXT, oids.OID_VARCHAR, oids.OID_BPCHAR, oids.OID_NAME, oids.OID_CHAR}
)


def _pack_copy_bool(val: object) -> bytes:
    if isinstance(val, bool):
        return _COPY_BOOL_T if val else _COPY_BOOL_F
    raise TypeError(f"Expected bool, got {type(val).__name__}")


def _make_copy_int_packer(
    pack_fn: Callable[[int, int], bytes], nbytes: int, fallback: Callable[[object], bytes]
) -> Callable[[object], bytes]:
    def _pack(val: object) -> bytes:
        if type(val) is int:
            return pack_fn(nbytes, val)
        encoded = fallback(val)
        return _PACK_I32(len(encoded)) + encoded

    return _pack


def _make_copy_text_packer(fallback: Callable[[object], bytes]) -> Callable[[object], bytes]:
    def _pack(val: object) -> bytes:
        encoded = val.encode("utf-8") if type(val) is str else fallback(val)
        return _PACK_I32(len(encoded)) + encoded

    return _pack


def _make_copy_float8_packer(fallback: Callable[[object], bytes]) -> Callable[[object], bytes]:
    def _pack(val: object) -> bytes:
        if type(val) is float:
            return _COPY_F64(8, val)
        encoded = fallback(val)
        return _PACK_I32(len(encoded)) + encoded

    return _pack


def _make_copy_generic_packer(enc: Callable[[object], bytes]) -> Callable[[object], bytes]:
    def _pack(val: object) -> bytes:
        encoded = enc(val)
        return _PACK_I32(len(encoded)) + encoded

    return _pack


_FIXED_INT_SPECS: dict[int, tuple[Callable[[int, int], bytes], int]] = {
    oids.OID_INT2: (_COPY_I16, 2),
    oids.OID_INT4: (_COPY_I32, 4),
    oids.OID_INT8: (_COPY_I64, 8),
}


def _make_copy_col_packer(oid: int) -> Callable[[object], bytes]:
    if oid == oids.OID_BOOL:
        return _pack_copy_bool
    enc = get_binary_encoder(oid)
    int_spec = _FIXED_INT_SPECS.get(oid)
    if int_spec is not None:
        return _make_copy_int_packer(int_spec[0], int_spec[1], enc)
    if oid in _TEXT_OIDS:
        return _make_copy_text_packer(enc)
    if oid == oids.OID_FLOAT8:
        return _make_copy_float8_packer(enc)
    return _make_copy_generic_packer(enc)


def encode_copy_binary_chunks(
    rows: list[tuple[object, ...]],
    col_oids: tuple[int, ...],
    *,
    chunk_bytes: int = 65536,
) -> list[bytes]:
    """Encode rows into PGCOPY binary chunks ready for CopyData frames."""
    chunks: list[bytes] = []
    buf = bytearray(_COPY_HEADER)
    extend = buf.extend
    row_hdr = _I16.pack(len(col_oids))
    col_packers = tuple(enumerate(_make_copy_col_packer(oid) for oid in col_oids))

    for row in rows:
        extend(row_hdr)
        for i, pack_cell in col_packers:
            val = row[i]
            extend(_COPY_NULL if val is None else pack_cell(val))
        if len(buf) >= chunk_bytes:
            chunks.append(bytes(buf))
            buf = bytearray()
            extend = buf.extend
    extend(b"\xff\xff")
    chunks.append(bytes(buf))
    return chunks


def _escape_copy_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def _format_copy_text_field(val: object) -> str:
    if val is None:
        return "\\N"
    if isinstance(val, bool):
        return "t" if val else "f"
    if isinstance(val, bytes):
        return "\\\\x" + val.hex()
    return _escape_copy_text(str(val))


def encode_copy_text_chunks(
    rows: list[tuple[object, ...]],
    *,
    chunk_bytes: int = 65536,
) -> list[bytes]:
    """Encode rows into PostgreSQL COPY FORMAT text chunks."""
    chunks: list[bytes] = []
    buf = bytearray()
    for row in rows:
        line = "\t".join(_format_copy_text_field(v) for v in row) + "\n"
        buf.extend(line.encode("utf-8"))
        if len(buf) >= chunk_bytes:
            chunks.append(bytes(buf))
            buf = bytearray()
    if buf:
        chunks.append(bytes(buf))
    return chunks
