"""Immutable snapshot models for programmable objects, sequences, and enums."""

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass

import pgdorm.migrate._catalog._json_serde as _js
from pgdorm.migrate._catalog._models_objects import _ToDictMixin
from pgdorm.model import JsonValue


def normalize_sql_body(sql: str) -> str:
    """Collapse whitespace and strip trailing semicolons for deterministic SQL comparison."""
    return " ".join(sql.strip().split()).rstrip(";")


def sql_body_sha256(sql: str) -> str:
    """Return the SHA-256 hex digest of a normalized SQL definition."""
    return hashlib.sha256(normalize_sql_body(sql).encode("utf-8")).hexdigest()


def identity_args_sig8(identity_args: str) -> str:
    """Return the 8-hex-char SHA-256 of normalized PostgreSQL identity arguments."""
    norm = " ".join(identity_args.strip().lower().split())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:8]


@dataclass(frozen=True, kw_only=True, slots=True)
class FunctionSnapshot(_ToDictMixin):
    schema: str
    name: str
    identity_args: str = ""
    definition: str = ""
    body_sha256: str = ""

    def __post_init__(self) -> None:
        if not self.body_sha256 and self.definition:
            object.__setattr__(self, "body_sha256", sql_body_sha256(self.definition))

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.schema, self.name, " ".join(self.identity_args.strip().lower().split()))

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> FunctionSnapshot:
        return cls(
            schema=str(data.get("schema", "public")),
            name=str(data["name"]),
            identity_args=str(data.get("identity_args", "")),
            definition=str(data.get("definition", "")),
            body_sha256=str(data.get("body_sha256", "")),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class ViewSnapshot(_ToDictMixin):
    schema: str
    name: str
    definition: str = ""
    materialized: bool = False
    body_sha256: str = ""

    def __post_init__(self) -> None:
        if not self.body_sha256 and self.definition:
            object.__setattr__(self, "body_sha256", sql_body_sha256(self.definition))

    @property
    def key(self) -> tuple[str, str]:
        return (self.schema, self.name)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> ViewSnapshot:
        return cls(
            schema=str(data.get("schema", "public")),
            name=str(data["name"]),
            definition=str(data.get("definition", "")),
            materialized=bool(data.get("materialized", False)),
            body_sha256=str(data.get("body_sha256", "")),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class TriggerSnapshot(_ToDictMixin):
    schema: str
    table: str
    name: str
    definition: str = ""
    body_sha256: str = ""

    def __post_init__(self) -> None:
        if not self.body_sha256 and self.definition:
            object.__setattr__(self, "body_sha256", sql_body_sha256(self.definition))

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.schema, self.table, self.name)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> TriggerSnapshot:
        return cls(
            schema=str(data.get("schema", "public")),
            table=str(data["table"]),
            name=str(data["name"]),
            definition=str(data.get("definition", "")),
            body_sha256=str(data.get("body_sha256", "")),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SequenceSnapshot(_ToDictMixin):
    schema: str
    name: str
    data_type: str = "bigint"
    start_value: int = 1
    increment_by: int = 1
    cycle: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> SequenceSnapshot:
        sv = data.get("start_value", 1)
        inc = data.get("increment_by", 1)
        return cls(
            schema=str(data.get("schema", "public")),
            name=str(data["name"]),
            data_type=str(data.get("data_type", "bigint")),
            start_value=sv if isinstance(sv, int) else int(str(sv)),
            increment_by=inc if isinstance(inc, int) else int(str(inc)),
            cycle=bool(data.get("cycle", False)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class EnumSnapshot(_ToDictMixin):
    schema: str
    name: str
    labels: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> EnumSnapshot:
        return cls(
            schema=str(data.get("schema", "public")),
            name=str(data["name"]),
            labels=_js.str_tuple(data.get("labels", ())),
        )
