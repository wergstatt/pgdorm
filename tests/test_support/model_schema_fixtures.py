"""Positive model-schema fixtures for underscore columns, aliases, defaults, and DTOs."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Protocol

from pydantic import AfterValidator, BeforeValidator, Field, StringConstraints

import pgdorm as pgd


class SlottedMethodMixin:
    __slots__ = ()

    def upper_label(self) -> str:
        return getattr(self, "label", "").upper()


class HasLabelProto(Protocol):
    __slots__ = ()
    label: pgd.Col[str]


class ExternalDoc(pgd.Table, schema="ext", read_only=True):
    external_doc_id: pgd.Col[int] = pgd.pk()
    _version: pgd.Col[int]


class ExternalDocNote(pgd.Table, schema="ext"):
    external_doc_note_id: pgd.Col[int] = pgd.pk()
    external_doc_id: pgd.Col[int] = pgd.logical_fk(ExternalDoc)
    body: pgd.Col[str]


class PythonDunderTable(pgd.Table, schema="ext"):
    """Standard Python dunders stay accepted."""

    __doc__: str = "Standard Python dunders stay accepted."
    __test__ = False

    python_dunder_table_id: pgd.Col[int] = pgd.pk()
    label: pgd.Col[str]

    def __str__(self) -> str:
        return f"PythonDunderTable:{self.label}"


class _TableProtoMeta(type(pgd.Table), type(Protocol)):
    pass


class ProtoMixinTable(
    HasLabelProto, pgd.Table, schema="ext", abstract=True, metaclass=_TableProtoMeta
):
    pass


class SlottedMixinTable[T](SlottedMethodMixin, pgd.Table, schema="ext"):
    slotted_mixin_table_id: pgd.Col[int] = pgd.pk()
    label: pgd.Col[str]


# Exactly 63-byte column, table, constraint, and index names (ASCII + 2-byte UTF-8)
class MaxLenBoundaryTable(pgd.Table, schema="ext"):
    max_len_boundary_table_id: pgd.Col[int] = pgd.pk()
    aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa: pgd.Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Unique(
                cls.aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa,
                name="u" * 63,
            ),
            pgd.Index(
                cls.aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa,
                name="ä" * 31 + "x",
            ),
        )


_UTF8_63_COL = "ä" * 31 + "x"
ReadOnlyUtf8Boundary = type(
    "ReadOnlyUtf8Boundary",
    (pgd.Table,),
    {
        "__annotations__": {
            "read_only_utf8_boundary_id": pgd.Col[int],
            _UTF8_63_COL: pgd.Col[str],
        },
        "read_only_utf8_boundary_id": pgd.pk(),
    },
    schema="ext",
    read_only=True,
)


class ModelAlias(pgd.Table, schema="ext"):
    model_alias_id: pgd.Col[int] = pgd.pk()
    alias: pgd.Col[str]  # ty: ignore[incompatible-attribute-override]
    target_version: pgd.Col[int]


class PlainDefaultTask(pgd.Table, schema="ext"):
    plain_default_task_id: pgd.Col[int] = pgd.pk()
    status: pgd.Col[str] = "new"  # ty: ignore[invalid-assignment]
    priority: pgd.Col[int] = 1  # ty: ignore[invalid-assignment]
    note: pgd.Col[str | None] = None  # ty: ignore[invalid-assignment]


TENANT_ID_SETTING = pgd.setting("app.tenant_id", int)


class TenantScopedNote(pgd.Table, schema="ext"):
    tenant_scoped_note_id: pgd.Col[int] = pgd.pk()
    slug: pgd.Col[str] = pgd.col(unique=True)
    body: pgd.Col[str]
    tenant_id: pgd.Col[int] = pgd.col(default=TENANT_ID_SETTING.current())


def _lower_str(value: str) -> str:
    return value.lower()


def _strip_str(value: object) -> object:
    return value.strip() if isinstance(value, str) else value


def _empty_to_none(value: object) -> object:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return value


type NormalizedEmail = Annotated[str, BeforeValidator(_strip_str), AfterValidator(_lower_str)]


class ValidatedGuest(pgd.Table, schema="ext"):
    validated_guest_id: pgd.Col[int] = pgd.pk()
    code: pgd.Col[Annotated[str, StringConstraints(min_length=3, max_length=5)]]
    age: pgd.Col[Annotated[int, Field(ge=0, le=120)]]
    email: pgd.Col[NormalizedEmail]
    nickname: pgd.Col[Annotated[str, StringConstraints(min_length=2)] | None] = pgd.col(
        default=None
    )
    bio: pgd.Col[Annotated[str | None, BeforeValidator(_empty_to_none), pgd.types.MaxLen(20)]] = (
        pgd.col(default=None)
    )
    balance: pgd.Col[Annotated[Decimal, pgd.types.Numeric(10, 2), Field(ge=0)]] = pgd.col(
        default=Decimal("0.00")
    )
    tag: Annotated[pgd.Col[str], pgd.types.MaxLen(12), StringConstraints(min_length=2)] = pgd.col(
        default="ok"
    )
    labels: pgd.Col[list[Annotated[str, StringConstraints(min_length=2)]]] = pgd.col(default=[])


class StiKindType(pgd.TypeTable, schema="ext"):
    K1 = 1
    K2 = 2
    K3 = 3
    K4 = 4
    K5 = 5


class StiVariantCheckMixin(pgd.Table, abstract=True):
    mixin_score: pgd.Col[int]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Check(cls.mixin_score >= 0),)


class StiRootOne(pgd.Table, schema="ext"):
    sti_root_one_id: pgd.Col[int] = pgd.pk()
    sti_kind_type_id: pgd.Col[StiKindType] = pgd.discriminator(StiKindType)
    code: pgd.Col[str]
    rank: pgd.Col[int] = pgd.col(default=0)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Unique(cls.code),
            pgd.Index(cls.rank),
            pgd.Check(cls.rank >= 0),
        )


class StiOneV1(StiRootOne, variant=StiKindType.K1):
    pass


class StiRootFive(pgd.Table, schema="ext"):
    sti_root_five_id: pgd.Col[int] = pgd.pk()
    sti_kind_type_id: pgd.Col[StiKindType] = pgd.discriminator(StiKindType)
    code: pgd.Col[str]
    rank: pgd.Col[int] = pgd.col(default=0)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Unique(cls.code),
            pgd.Index(cls.rank),
            pgd.Check(cls.rank >= 0),
        )


class StiFiveV1(StiRootFive, variant=StiKindType.K1):
    pass


class StiFiveV2(StiRootFive, variant=StiKindType.K2):
    extra_val: pgd.Col[int]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (*super().__constraints__(), pgd.Check(cls.extra_val > 0))


class StiFiveV3(StiRootFive, StiVariantCheckMixin, variant=StiKindType.K3):
    pass


class StiFiveV4(StiRootFive, variant=StiKindType.K4):
    pass


class StiFiveV5(StiRootFive, variant=StiKindType.K5):
    pass


class PartDefLog(pgd.Table, schema="ops"):
    part_def_log_id: pgd.Col[int] = pgd.pk()
    at: pgd.Col[datetime] = pgd.partition_key(
        pgd.enums.PartitionStrategy.RANGE, default=pgd.fn.now()
    )
    msg: pgd.Col[str] = pgd.col()


class PartCaLog(pgd.Table, schema="ops"):
    part_ca_log_id: pgd.Col[int] = pgd.pk()
    created_at: pgd.Col[datetime] = pgd.created_at()
    msg: pgd.Col[str] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.PartitionBy.range(cls.created_at),)
