from decimal import Decimal
from enum import IntEnum
from typing import Annotated

import pgdorm as pg
from pgdorm import Col


class Vertex(pg.Table):
    """Electrical grid bus/node (open Class-Table Inheritance root — roles may overlap)."""

    vertex_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[str] = pg.col(unique=True)
    nominal_kv: Col[pg.Int4] = pg.col()


class Substation(Vertex, joined=True):
    bay_count: Col[pg.Int4] = pg.col()


class Generator(Vertex, joined=True):
    rated_mw: Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.col()
    fuel_type: Col[str] = pg.col()


class EdgeKind(IntEnum):
    LINE = 1
    TRANSFORMER = 2


class EdgeType(pg.TypeTable, enum=EdgeKind):
    edge_type_id: Col[EdgeKind] = pg.pk()


class Edge(pg.Table):
    """Electrical grid branch (discriminated CTI root backed by `EdgeType` lookup table)."""

    edge_id: Col[int] = pg.pk(default=pg.identity())
    edge_type_id: Col[EdgeKind] = pg.discriminator(EdgeType.edge_type_id)
    from_vertex_id: Col[int] = pg.fk(Vertex.vertex_id, on_delete=pg.enums.OnDelete.RESTRICT)
    to_vertex_id: Col[int] = pg.fk(Vertex.vertex_id, on_delete=pg.enums.OnDelete.RESTRICT)
    name: Col[str] = pg.col()


class PowerLine(Edge, joined=True, variant=EdgeKind.LINE):
    length_km: Col[Annotated[Decimal, pg.Numeric(precision=8, scale=2)]] = pg.col()
    max_amps: Col[pg.Int4] = pg.col()


class Transformer(Edge, joined=True, variant=EdgeKind.TRANSFORMER):
    rated_mva: Col[Annotated[Decimal, pg.Numeric(precision=8, scale=2)]] = pg.col()
    tap_positions: Col[pg.Int4] = pg.col()
