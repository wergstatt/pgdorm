"""Reusable fixtures for `pg.logical_fk`, write-once `immutable`, and `public_id` tests."""

from dataclasses import dataclass
from uuid import UUID

import pgdorm as pgd
from pgdorm.enums import OnDelete
from tests.test_support.dorm import Region, TaskKindType


@dataclass(frozen=True, kw_only=True, slots=True)
class OrderAuditMeta:
    actor: str
    seq: int = 0


class AuthUser(pgd.Table, schema="auth", read_only=True):
    id: pgd.Col[int] = pgd.pk()
    code: pgd.Col[str]


class LegacyCustomer(pgd.Table, schema="legacy", read_only=True):
    legacy_customer_id: pgd.Col[int] = pgd.pk()


class ExternalOrder(pgd.Table, schema="ext"):
    external_order_id: pgd.Col[int] = pgd.pk()
    order_uuid: pgd.Col[UUID] = pgd.public_id(server_managed=False, default=pgd.UNSET)
    server_uuid: pgd.Col[UUID] = pgd.public_id(4, server_managed=True)
    region_id: pgd.Col[int] = pgd.fk(Region, on_delete=OnDelete.RESTRICT, immutable=True)
    auth_user_id: pgd.Col[int] = pgd.logical_fk(AuthUser, immutable=True)
    owner_auth_user_id: pgd.Col[int | None] = pgd.logical_fk(AuthUser.id, default=None)
    approver_auth_user_code: pgd.Col[str | None] = pgd.logical_fk(
        AuthUser.code, auto_index=False, default=None
    )
    legacy_customer_id: pgd.Col[int] = pgd.logical_fk(LegacyCustomer)
    unique_auth_user_id: pgd.Col[int] = pgd.logical_fk(AuthUser, unique=True)
    uq_auth_user_id: pgd.Col[int] = pgd.logical_fk(AuthUser)
    partial_auth_user_id: pgd.Col[int] = pgd.logical_fk(AuthUser)
    explicit_partial_auth_user_id: pgd.Col[int | None] = pgd.logical_fk(AuthUser, default=None)
    created_code: pgd.Col[str] = pgd.col(immutable=True)
    parent_external_order_id: pgd.Col[int | None] = pgd.self_fk(
        on_delete=OnDelete.SET_NULL, immutable=True, default=None
    )
    audit_meta: pgd.Col[OrderAuditMeta] = pgd.jsonb(
        immutable=True, default_factory=lambda: OrderAuditMeta(actor="system")
    )
    notes: pgd.Col[str] = pgd.col(default="")

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Index(cls.legacy_customer_id, cls.created_code),
            pgd.Unique(cls.uq_auth_user_id, cls.created_code),
            pgd.Index(cls.partial_auth_user_id, where=cls.notes != ""),
            pgd.Index(
                cls.explicit_partial_auth_user_id,
                where=cls.explicit_partial_auth_user_id.is_not_null(),
            ),
        )


class ExternalOrderMirror(pgd.Table, schema="ext"):
    external_order_mirror_id: pgd.Col[int] = pgd.pk()
    auth_user_id: pgd.Col[int] = pgd.logical_fk(AuthUser)


class ExternalOrderTemp(pgd.Table, temp=pgd.enums.OnCommit.DELETE_ROWS):
    user_id: pgd.Col[int] = pgd.logical_fk(AuthUser)


class TempTreeNode(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    node_id: pgd.Col[int] = pgd.pk()
    parent_id: pgd.Col[int] = pgd.col()


class ExternalCustomerNote(pgd.Table, schema="ext"):
    external_customer_note_id: pgd.Col[int] = pgd.pk()
    owner_legacy_customer_id: pgd.Col[int] = pgd.logical_fk(LegacyCustomer)
    label: pgd.Col[str]


class ExternalEvent(pgd.Table, schema="ext"):
    external_event_id: pgd.Col[int] = pgd.pk()
    task_kind_type_id: pgd.Col[TaskKindType] = pgd.discriminator(TaskKindType)


class ExternalAuthEvent(ExternalEvent, variant=TaskKindType.CLEANING):
    auth_user_id: pgd.Col[int] = pgd.logical_fk(AuthUser)


class ExternalAuditEvent(ExternalEvent, variant=TaskKindType.MAINTENANCE):
    auth_user_id: pgd.Col[int] = pgd.logical_fk(AuthUser)


def make_writable_legacy_customer() -> type[pgd.Table]:
    class LegacyCustomer(pgd.Table, schema="legacy"):
        legacy_customer_id: pgd.Col[int] = pgd.pk()

    return LegacyCustomer
