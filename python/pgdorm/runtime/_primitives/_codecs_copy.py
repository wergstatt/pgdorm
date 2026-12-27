"""PostgreSQL PGCOPY binary and text chunk encoders."""

import struct

from pgdorm.runtime._primitives._codecs_enc import encode_binary_param

_I16 = struct.Struct("!h")
_I32 = struct.Struct("!i")
_COPY_HEADER = b"PGCOPY\n\xff\r\n\x00\x00\x00\x00\x00\x00\x00\x00\x00"


def encode_copy_binary_chunks(
    rows: list[tuple[object, ...]],
    col_oids: tuple[int, ...],
    *,
    chunk_bytes: int = 65536,
) -> list[bytes]:
    """Encode rows into PGCOPY binary chunks ready for CopyData frames."""
    chunks: list[bytes] = []
    buf = bytearray(_COPY_HEADER)
    row_hdr = _I16.pack(len(col_oids))
    pack_i32 = _I32.pack
    enc = encode_binary_param

    for row in rows:
        buf.extend(row_hdr)
        for val, oid in zip(row, col_oids, strict=True):
            if val is None:
                buf.extend(b"\xff\xff\xff\xff")
            else:
                encoded = enc(val, oid)
                assert encoded is not None
                buf.extend(pack_i32(len(encoded)))
                buf.extend(encoded)
        if len(buf) >= chunk_bytes:
            chunks.append(bytes(buf))
            buf = bytearray()
    buf.extend(b"\xff\xff")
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
