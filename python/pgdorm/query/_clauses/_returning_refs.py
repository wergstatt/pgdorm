"""Typed RETURNING & ON CONFLICT references (`old`, `new`, `excluded`, `merge_action`)."""

from dataclasses import dataclass

from pgdorm.model import (
    ColBase,
    ExcludedNode,
    Expr,
    FuncNode,
    OldNewNode,
    QueryBuildError,
    ValueExpr,
)


def _validate_alias(alias: object) -> str:
    if not isinstance(alias, str) or not alias.strip():
        raise QueryBuildError("alias() requires a non-empty alias name")
    return alias.strip()


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class OldRef[T]:
    """PG 18+ `RETURNING OLD.<col>` reference."""

    col: ColBase
    output_alias: str | None = None

    @property
    def name(self) -> str:
        return self.output_alias or self.col.name

    @property
    def _pg_type(self) -> str:
        return self.col.pg_type

    def alias(self, name: str) -> OldRef[T]:
        return OldRef(col=self.col, output_alias=_validate_alias(name))

    def to_node(self) -> OldNewNode:
        return OldNewNode(qualifier="OLD", name=self.col.name, pg_type=self.col.pg_type)


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class NewRef[T]:
    """PG 18+ `RETURNING NEW.<col>` reference."""

    col: ColBase
    output_alias: str | None = None

    @property
    def name(self) -> str:
        return self.output_alias or self.col.name

    @property
    def _pg_type(self) -> str:
        return self.col.pg_type

    def alias(self, name: str) -> NewRef[T]:
        return NewRef(col=self.col, output_alias=_validate_alias(name))

    def to_node(self) -> OldNewNode:
        return OldNewNode(qualifier="NEW", name=self.col.name, pg_type=self.col.pg_type)


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class MergeActionRef(ValueExpr[str]):
    """PG 17+ `MERGE ... RETURNING merge_action()` reference."""

    output_alias: str | None = None

    @property
    def name(self) -> str:
        return self.output_alias or "merge_action"

    @property
    def _pg_type(self) -> str:
        return "text"

    def alias(self, name: str) -> MergeActionRef:
        return MergeActionRef(output_alias=_validate_alias(name))

    def to_node(self) -> FuncNode:
        return FuncNode(name="merge_action")


def old[T](col: ColBase[T]) -> OldRef[T]:
    """Reference the pre-mutation column value (`OLD.<col>`) in `RETURNING`."""
    if not isinstance(col, ColBase):
        raise TypeError(f"old() expects a Col descriptor, got {type(col).__name__}")
    return OldRef(col=col)


def new[T](col: ColBase[T]) -> NewRef[T]:
    """Reference the post-mutation column value (`NEW.<col>`) in `RETURNING`."""
    if not isinstance(col, ColBase):
        raise TypeError(f"new() expects a Col descriptor, got {type(col).__name__}")
    return NewRef(col=col)


def excluded[T](col: ColBase[T]) -> Expr[T]:
    """Reference `EXCLUDED.<col>` inside `ON CONFLICT DO UPDATE`."""
    if not isinstance(col, ColBase):
        raise TypeError(f"excluded() expects a Col descriptor, got {type(col).__name__}")
    return Expr(
        ExcludedNode(name=col.name, pg_type=col.pg_type),
        pg_type=col.pg_type,
    )


def merge_action() -> MergeActionRef:
    """Reference `merge_action()` in `MERGE ... RETURNING`."""
    return MergeActionRef()


type ReturningRef = OldRef[object] | NewRef[object] | MergeActionRef
