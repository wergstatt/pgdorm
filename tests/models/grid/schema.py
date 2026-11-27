from decimal import Decimal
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


class Edge(pg.Table):
    """Electrical grid branch (discriminated CTI root — strictly disjoint asset subtypes)."""

    edge_id: Col[int] = pg.pk(default=pg.identity())
    kind: Col[str] = pg.discriminator()
    from_vertex_id: Col[int] = pg.fk(Vertex.vertex_id, on_delete="restrict")
    to_vertex_id: Col[int] = pg.fk(Vertex.vertex_id, on_delete="restrict")
    name: Col[str] = pg.col()


class PowerLine(Edge, joined=True, variant="line"):
    length_km: Col[Annotated[Decimal, pg.Numeric(precision=8, scale=2)]] = pg.col()
    max_amps: Col[pg.Int4] = pg.col()


class Transformer(Edge, joined=True, variant="transformer"):
    rated_mva: Col[Annotated[Decimal, pg.Numeric(precision=8, scale=2)]] = pg.col()
    tap_positions: Col[pg.Int4] = pg.col()
