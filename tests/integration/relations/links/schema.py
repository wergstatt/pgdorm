import pgdorm as pg
from pgdorm import Col


class Member(pg.Table):
    member_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.col()
    email: Col[str] = pg.col()

    __constraints__ = (pg.Unique(tenant_id, member_id),)


class Project(pg.Table):
    project_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.col()
    slug: Col[str] = pg.col()

    __constraints__ = (pg.Unique(tenant_id, project_id),)


class Role(pg.Table):
    role_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.col()
    name: Col[str] = pg.col()

    __constraints__ = (pg.Unique(tenant_id, role_id),)


class ProjectMembership(pg.Table):
    project_membership_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[int] = pg.col()
    member_id: Col[int] = pg.col()
    project_id: Col[int] = pg.col()
    role_id: Col[int] = pg.col()

    __constraints__ = (
        pg.Unique(tenant_id, member_id, project_id, role_id),
        pg.ForeignKey(
            local_refs=(tenant_id, member_id),
            ref_cols=(Member.tenant_id, Member.member_id),
            on_delete=pg.enums.OnDelete.CASCADE,
        ),
        pg.ForeignKey(
            local_refs=(tenant_id, project_id),
            ref_cols=(Project.tenant_id, Project.project_id),
            on_delete=pg.enums.OnDelete.CASCADE,
        ),
        pg.ForeignKey(
            local_refs=(tenant_id, role_id),
            ref_cols=(Role.tenant_id, Role.role_id),
            on_delete=pg.enums.OnDelete.RESTRICT,
        ),
    )
