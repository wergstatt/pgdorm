import pgdorm as pg
from pgdorm import Col


class Member(pg.Table, schema="public"):
    member_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.col()
    email: Col[str] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.tenant_id, cls.member_id),)


class Project(pg.Table, schema="public"):
    project_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.col()
    slug: Col[str] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.tenant_id, cls.project_id),)


class Role(pg.Table, schema="public"):
    role_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.col()
    name: Col[str] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.tenant_id, cls.role_id),)


class ProjectMembership(pg.Table, schema="public"):
    project_membership_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.col()
    member_id: Col[int] = pg.col()
    project_id: Col[int] = pg.col()
    role_id: Col[int] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Unique(cls.tenant_id, cls.member_id, cls.project_id, cls.role_id),
            pg.ForeignKey(
                local_refs=(cls.tenant_id, cls.member_id),
                ref_cols=(Member.tenant_id, Member.member_id),
                on_delete=pg.enums.OnDelete.CASCADE,
            ),
            pg.ForeignKey(
                local_refs=(cls.tenant_id, cls.project_id),
                ref_cols=(Project.tenant_id, Project.project_id),
                on_delete=pg.enums.OnDelete.CASCADE,
            ),
            pg.ForeignKey(
                local_refs=(cls.tenant_id, cls.role_id),
                ref_cols=(Role.tenant_id, Role.role_id),
                on_delete=pg.enums.OnDelete.RESTRICT,
            ),
        )
