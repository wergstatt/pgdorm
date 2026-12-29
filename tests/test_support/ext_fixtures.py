"""Reusable extension-type fixtures (ltree, citext, PostGIS, pgvector) for tests and docs."""

from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel

import pgdorm as pgd
from pgdorm.enums import OnDelete

LTREE_EXT = pgd.Extension("ltree")
CITEXT_EXT = pgd.Extension("citext")
CITEXT_CUSTOM_SCHEMA_EXT = pgd.Extension("citext", schema="ext_tools")
POSTGIS_EXT = pgd.Extension("postgis")

LTREE_CONCAT = pgd.InfixOp("||", returns=str, extension=LTREE_EXT)

type LtreeVal = Annotated[str, pgd.types.CustomType("ltree", extension=LTREE_EXT)]
type CitextVal = Annotated[str, pgd.types.CustomType("citext", extension=CITEXT_EXT)]
type SchemaCitextVal = Annotated[
    str, pgd.types.CustomType("citext", extension=CITEXT_CUSTOM_SCHEMA_EXT)
]
type BareCitextVal = Annotated[str, pgd.types.CustomType("citext")]
type BoxDomainVal = Annotated[str, pgd.types.CustomType("ext.box_domain")]
type GeomPoint4326 = Annotated[
    str, pgd.types.CustomType("geometry(Point, 4326)", extension=POSTGIS_EXT)
]


class PathStrDto(BaseModel):
    path: str


class LtreeItem(pgd.Table, schema="ext"):
    ltree_item_id: pgd.Col[int] = pgd.pk()
    path: pgd.Col[LtreeVal]
    paths: pgd.Col[list[LtreeVal]]
    tags: pgd.Col[list[CitextVal]]


class ExtSchemaAccount(pgd.Table, schema="ext"):
    ext_schema_account_id: pgd.Col[int] = pgd.pk()
    email: pgd.Col[SchemaCitextVal]
    aliases: pgd.Col[list[SchemaCitextVal]]


class BareSchemaAccount(pgd.Table, schema="ext"):
    bare_schema_account_id: pgd.Col[int] = pgd.pk()
    email: pgd.Col[BareCitextVal]


class BoxDomainParent(pgd.Table, schema="ext"):
    box_domain_parent_id: pgd.Col[int] = pgd.pk()
    label: pgd.Col[str]


class BoxDomainChild(pgd.Table, schema="ext"):
    box_domain_child_id: pgd.Col[int] = pgd.pk()
    box_domain_parent_id: pgd.Col[int] = pgd.fk(BoxDomainParent, on_delete=OnDelete.CASCADE)
    bounds: pgd.Col[BoxDomainVal]
    bounds_list: pgd.Col[list[BoxDomainVal]]


@dataclass(frozen=True, kw_only=True, slots=True)
class BoxDomainParentRow:
    box_domain_parent_id: int
    label: str
    children: list[BoxDomainChild]


class GeomWkbText(pgd.types.TypeDecorator[str, str]):
    impl = "geometry(Point, 4326)"

    def process_bind_param(self, value: str) -> str:
        return value

    def process_result_value(self, value: str) -> str:
        return value


class ByteaBackedText(pgd.types.TypeDecorator[str, bytes]):
    impl = "bytea"

    def process_bind_param(self, value: str) -> bytes:
        return value.encode("utf-8")

    def process_result_value(self, value: bytes) -> str:
        return value.decode("utf-8")


class SchemaDecText(pgd.types.TypeDecorator[str, str]):
    impl = "citext"

    def process_bind_param(self, value: str) -> str:
        return value

    def process_result_value(self, value: str) -> str:
        return value


class ByteaColTable(pgd.Table, schema="ext"):
    bytea_col_table_id: pgd.Col[int] = pgd.pk()
    secret: pgd.Col[Annotated[str, ByteaBackedText()]]
    scoped: pgd.Col[
        Annotated[
            str, SchemaDecText(), pgd.types.CustomType("citext", extension=CITEXT_CUSTOM_SCHEMA_EXT)
        ]
    ]


class GisZone(pgd.Table, schema="gis"):
    gis_zone_id: pgd.Col[int] = pgd.pk()
    name: pgd.Col[str]


class GisLandmark(pgd.Table, schema="gis"):
    gis_landmark_id: pgd.Col[int] = pgd.pk()
    gis_zone_id: pgd.Col[int] = pgd.fk(GisZone, on_delete=OnDelete.CASCADE)
    title: pgd.Col[str]
    location: pgd.Col[GeomPoint4326]
    waypoints: pgd.Col[list[GeomPoint4326]]
    alt_location: pgd.Col[Annotated[str, GeomWkbText()]]


@dataclass(frozen=True, kw_only=True, slots=True)
class GisZoneWithLandmarks:
    gis_zone_id: int
    name: str
    landmarks: list[GisLandmark]


# --- doc:pgvector_complete ---
VECTOR_EXT = pgd.Extension("vector")
HNSW_AM = pgd.IndexAccessMethod("hnsw", extension=VECTOR_EXT)
COSINE_DIST = pgd.InfixOp("<=>", returns=float, extension=VECTOR_EXT)


class Vector3(pgd.types.TypeDecorator[list[float], str]):
    impl = "vector(3)"

    def process_bind_param(self, value: list[float]) -> str:
        if len(value) != 3:
            raise ValueError(f"Expected 3-dimensional vector, got {len(value)}")
        return "[" + ",".join(str(float(v)) for v in value) + "]"

    def process_result_value(self, value: str) -> list[float]:
        return [float(part) for part in value.strip("[]").split(",")]


type Embedding3 = Annotated[
    list[float],
    Vector3(),
    pgd.types.CustomType("vector(3)", extension=VECTOR_EXT),
]


class KnowledgeChunk(pgd.Table, schema="vec"):
    knowledge_chunk_id: pgd.Col[int] = pgd.pk()
    title: pgd.Col[str]
    embedding: pgd.Col[Embedding3]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Index(
                pgd.Index.col(cls.embedding, opclass="vector_cosine_ops"),
                using=HNSW_AM,
                with_={"m": 16, "ef_construction": 64},
            ),
        )


async def nearest_chunks(
    pool: pgd.Pool, query_vec: list[float], *, top_k: int = 3
) -> list[tuple[str, float]]:
    dist = KnowledgeChunk.embedding.op(COSINE_DIST, query_vec).alias("distance")
    return await pool.all(
        pgd.select(KnowledgeChunk)
        .columns(KnowledgeChunk.title, dist)
        .order_by(dist.asc())
        .limit(top_k)
    )


# --- /doc:pgvector_complete ---
