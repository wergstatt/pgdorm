from datetime import datetime
from decimal import Decimal

import pgdorm as pg
from pgdorm import Col, Int2, Int4, Jsonb, Range


class CodecRow(pg.Table, schema="public"):
    codec_row_id: Col[int] = pg.pk(default=pg.identity())
    i2: Col[Int2] = pg.col()
    i4: Col[Int4] = pg.col()
    i8: Col[int] = pg.col()
    f8: Col[float] = pg.col()
    num: Col[Decimal] = pg.col()
    txt: Col[str] = pg.col()
    raw: Col[bytes] = pg.col()
    ts: Col[datetime] = pg.col()
    payload: Col[Jsonb[object] | None] = pg.col()
    tags: Col[list[str | None]] = pg.col()
    int_span: Col[Range[Int4]] = pg.col()
    ts_span: Col[Range[datetime]] = pg.col()
