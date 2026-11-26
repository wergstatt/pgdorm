import pgdorm as pg
from pgdorm import Col


class Member(pg.Table, name="members"):
    tenant_id: Col[int] = pg.pk()
    user_id: Col[int] = pg.pk()
    email: Col[str] = pg.col()


class Project(pg.Table, name="projects"):
    tenant_id: Col[int] = pg.pk()
    project_id: Col[int] = pg.pk()
    slug: Col[str] = pg.col()


class Role(pg.Table, name="roles"):
    tenant_id: Col[int] = pg.pk()
    role_id: Col[int] = pg.pk()
    name: Col[str] = pg.col()


class ProjectMembership(pg.Table, name="project_memberships"):
    """Ternary link table with symmetric composite FKs & leftmost-prefix auto-FK dedup."""

    tenant_id: Col[int] = pg.pk()
    user_id: Col[int] = pg.pk()
    project_id: Col[int] = pg.pk()
    role_id: Col[int] = pg.pk()

    __constraints__ = (
        pg.ForeignKey(
            (tenant_id, user_id), (Member.tenant_id, Member.user_id), on_delete="cascade"
        ),
        pg.ForeignKey(
            (tenant_id, project_id), (Project.tenant_id, Project.project_id), on_delete="cascade"
        ),
        pg.ForeignKey((tenant_id, role_id), (Role.tenant_id, Role.role_id), on_delete="restrict"),
    )
