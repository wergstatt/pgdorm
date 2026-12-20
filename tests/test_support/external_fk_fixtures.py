"""Reusable fixtures for `pg.logical_fk`, write-once `immutable`, and `public_id` tests."""

from dataclasses import dataclass
from uuid import UUID

import pgdorm as pg
from pgdorm.enums import OnDelete
from tests.test_support.dorm import Region, TaskKindType


@dataclass(frozen=True, kw_only=True, slots=True)
class OrderAuditMeta:
    actor: str
    seq: int = 0


class AuthUser(pg.Table, schema="auth", read_only=True):
    id: pg.Col[int] = pg.pk()
    code: pg.Col[str]


class LegacyCustomer(pg.Table, schema="legacy", read_only=True):
    legacy_customer_id: pg.Col[int] = pg.pk()


class ExternalOrder(pg.Table, schema="ext"):
    external_order_id: pg.Col[int] = pg.pk()
    order_uuid: pg.Col[UUID] = pg.public_id(server_managed=False, default=pg.UNSET)
    server_uuid: pg.Col[UUID] = pg.public_id(4, server_managed=True)
    region_id: pg.Col[int] = pg.fk(Region, on_delete=OnDelete.RESTRICT, immutable=True)
    auth_user_id: pg.Col[int] = pg.logical_fk(AuthUser, immutable=True)
    owner_auth_user_id: pg.Col[int | None] = pg.logical_fk(AuthUser.id, default=None)
    approver_auth_user_code: pg.Col[str | None] = pg.logical_fk(
        AuthUser.code, auto_index=False, default=None
    )
    legacy_customer_id: pg.Col[int] = pg.logical_fk(LegacyCustomer)
    unique_auth_user_id: pg.Col[int] = pg.logical_fk(AuthUser, unique=True)
    uq_auth_user_id: pg.Col[int] = pg.logical_fk(AuthUser)
    partial_auth_user_id: pg.Col[int] = pg.logical_fk(AuthUser)
    explicit_partial_auth_user_id: pg.Col[int | None] = pg.logical_fk(AuthUser, default=None)
    created_code: pg.Col[str] = pg.col(immutable=True)
    parent_external_order_id: pg.Col[int | None] = pg.self_fk(
        on_delete=OnDelete.SET_NULL, immutable=True, default=None
    )
    audit_meta: pg.Col[OrderAuditMeta] = pg.jsonb(
        immutable=True, default_factory=lambda: OrderAuditMeta(actor="system")
    )
    notes: pg.Col[str] = pg.col(default="")

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Index(cls.legacy_customer_id, cls.created_code),
            pg.Unique(cls.uq_auth_user_id, cls.created_code),
            pg.Index(cls.partial_auth_user_id, where=cls.notes != ""),
            pg.Index(
                cls.explicit_partial_auth_user_id,
                where=cls.explicit_partial_auth_user_id.is_not_null(),
            ),
        )


class ExternalOrderMirror(pg.Table, schema="ext"):
    external_order_mirror_id: pg.Col[int] = pg.pk()
    auth_user_id: pg.Col[int] = pg.logical_fk(AuthUser)


class ExternalOrderTemp(pg.Table, temp=pg.enums.OnCommit.DELETE_ROWS):
    user_id: pg.Col[int] = pg.logical_fk(AuthUser)


class TempTreeNode(pg.Table, temp=pg.enums.OnCommit.DROP):
    node_id: pg.Col[int] = pg.pk()
    parent_id: pg.Col[int] = pg.col()


class ExternalCustomerNote(pg.Table, schema="ext"):
    external_customer_note_id: pg.Col[int] = pg.pk()
    owner_legacy_customer_id: pg.Col[int] = pg.logical_fk(LegacyCustomer)
    label: pg.Col[str]


class ExternalEvent(pg.Table, schema="ext"):
    external_event_id: pg.Col[int] = pg.pk()
    task_kind_type_id: pg.Col[TaskKindType] = pg.discriminator(TaskKindType)


class ExternalAuthEvent(ExternalEvent, variant=TaskKindType.CLEANING):
    auth_user_id: pg.Col[int] = pg.logical_fk(AuthUser)


class ExternalAuditEvent(ExternalEvent, variant=TaskKindType.MAINTENANCE):
    auth_user_id: pg.Col[int] = pg.logical_fk(AuthUser)


def make_writable_legacy_customer() -> type[pg.Table]:
    class LegacyCustomer(pg.Table, schema="legacy"):
        legacy_customer_id: pg.Col[int] = pg.pk()

    return LegacyCustomer
