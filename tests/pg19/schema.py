import pgdorm as pg
from pgdorm import Col


class Tag(pg.Table, name="tags"):
    id: Col[int] = pg.pk(default=pg.identity())
    name: Col[str] = pg.col(unique=True)
