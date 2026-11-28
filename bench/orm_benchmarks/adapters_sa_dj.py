"""SQLAlchemy 2, SQLModel, and Django ORM adapters for the A-K x 3-model suite."""

import os
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

from bench.orm_benchmarks.spec import WIDE_COL_NAMES, make_simple_row, make_wide_kwargs


def _to_asyncpg_dsn(dsn: str) -> str:
    if dsn.startswith("postgresql://"):
        return dsn.replace("postgresql://", "postgresql+asyncpg://", 1)
    if dsn.startswith("postgres://"):
        return dsn.replace("postgres://", "postgresql+asyncpg://", 1)
    return dsn


class SqlAlchemyOpsAdapter:
    name = "sqlalchemy"
    label = "SQLAlchemy 2"
    driver = "asyncpg"

    def __init__(self) -> None:
        self._engine: Any = None
        self._sf: Any = None
        self._models: dict[str, Any] = {}

    def version(self) -> str:
        import sqlalchemy

        return str(sqlalchemy.__version__)

    async def connect(self, dsn: str, schema: str) -> None:
        import sqlalchemy as sa
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
        from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

        class Base(DeclarativeBase):
            pass

        class Journal(Base):
            __tablename__ = "ob_journal"
            id: Mapped[int] = mapped_column(sa.Integer, primary_key=True, autoincrement=True)
            timestamp: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
            level: Mapped[int] = mapped_column(sa.SmallInteger)
            text: Mapped[str] = mapped_column(sa.String(255))

        class RelNode(Base):
            __tablename__ = "ob_rel_node"
            id: Mapped[int] = mapped_column(sa.Integer, primary_key=True, autoincrement=True)
            timestamp: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
            level: Mapped[int] = mapped_column(sa.SmallInteger)
            text: Mapped[str] = mapped_column(sa.String(255))
            parent_id: Mapped[int | None] = mapped_column(
                sa.Integer, sa.ForeignKey("ob_rel_node.id"), nullable=True
            )

        class Wide(Base):
            __tablename__ = "ob_wide"
            id: Mapped[int] = mapped_column(sa.Integer, primary_key=True, autoincrement=True)
            timestamp: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
            level: Mapped[int] = mapped_column(sa.SmallInteger)
            text: Mapped[str] = mapped_column(sa.String(255))
            i1: Mapped[int] = mapped_column(sa.Integer)
            i2: Mapped[int] = mapped_column(sa.Integer)
            i3: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
            i4: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
            b1: Mapped[int] = mapped_column(sa.BigInteger)
            b2: Mapped[int] = mapped_column(sa.BigInteger)
            b3: Mapped[int | None] = mapped_column(sa.BigInteger, nullable=True)
            b4: Mapped[int | None] = mapped_column(sa.BigInteger, nullable=True)
            f1: Mapped[float] = mapped_column(sa.Float)
            f2: Mapped[float] = mapped_column(sa.Float)
            f3: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
            f4: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
            s1: Mapped[str] = mapped_column(sa.String(64))
            s2: Mapped[str] = mapped_column(sa.String(64))
            s3: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
            s4: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
            fl1: Mapped[bool] = mapped_column(sa.Boolean)
            fl2: Mapped[bool] = mapped_column(sa.Boolean)
            fl3: Mapped[bool | None] = mapped_column(sa.Boolean, nullable=True)
            fl4: Mapped[bool | None] = mapped_column(sa.Boolean, nullable=True)
            d1: Mapped[Decimal] = mapped_column(sa.Numeric(12, 2))
            d2: Mapped[Decimal] = mapped_column(sa.Numeric(12, 2))
            d3: Mapped[Decimal | None] = mapped_column(sa.Numeric(12, 2), nullable=True)
            d4: Mapped[Decimal | None] = mapped_column(sa.Numeric(12, 2), nullable=True)
            dt1: Mapped[date] = mapped_column(sa.Date)
            dt2: Mapped[date] = mapped_column(sa.Date)
            dt3: Mapped[date | None] = mapped_column(sa.Date, nullable=True)
            dt4: Mapped[date | None] = mapped_column(sa.Date, nullable=True)
            ts1: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
            ts2: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
            ts3: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
            ts4: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)

        self._models = {"simple": Journal, "relations": RelNode, "wide": Wide}
        self._engine = create_async_engine(
            _to_asyncpg_dsn(dsn),
            pool_size=4,
            max_overflow=0,
            connect_args={"server_settings": {"search_path": schema}},
        )
        self._sf = async_sessionmaker(self._engine, expire_on_commit=False)

    async def close(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None

    def _row_dict(self, model: str, seq: int) -> dict[str, Any]:
        if model == "simple":
            r = make_simple_row(seq)
            return {"timestamp": r.timestamp, "level": r.level, "text": r.text}
        if model == "relations":
            r = make_simple_row(seq)
            return {"timestamp": r.timestamp, "level": r.level, "text": r.text, "parent_id": None}
        return make_wide_kwargs(seq)

    async def op_a_insert_single(self, model: str, seq: int) -> int:
        cls = self._models[model]
        async with self._sf() as s, s.begin():
            obj = cls(**self._row_dict(model, seq))
            s.add(obj)
            await s.flush()
            return int(obj.id)

    async def op_b_insert_batch(self, model: str, seqs: list[int]) -> int:
        cls = self._models[model]
        async with self._sf() as s, s.begin():
            for seq in seqs:
                s.add(cls(**self._row_dict(model, seq)))
        return len(seqs)

    async def op_c_insert_bulk(self, model: str, seqs: list[int]) -> int:
        from sqlalchemy import insert

        cls = self._models[model]
        dicts = [self._row_dict(model, seq) for seq in seqs]
        async with self._sf() as s, s.begin():
            await s.execute(insert(cls), dicts)
        return len(seqs)

    async def op_d_filter_large(self, model: str, level: int) -> int:
        from sqlalchemy import select

        cls = self._models[model]
        async with self._sf() as s:
            rows = (await s.scalars(select(cls).where(cls.level == level))).all()
        return len(rows)

    async def op_e_filter_small(self, model: str, level: int) -> int:
        from sqlalchemy import select

        cls = self._models[model]
        async with self._sf() as s:
            rows = (
                await s.scalars(select(cls).where(cls.level == level).order_by(cls.id).limit(20))
            ).all()
        return len(rows)

    async def op_f_get_pk(self, model: str, pk: int) -> int:
        cls = self._models[model]
        async with self._sf() as s:
            obj = await s.get(cls, pk)
        assert obj is not None
        return int(obj.id)

    async def op_g_filter_dicts(self, model: str, level: int) -> int:
        from sqlalchemy import select

        cls = self._models[model]
        cols = [getattr(cls, c) for c in ("id", *self._col_names(model))]
        async with self._sf() as s:
            rows = [
                dict(m)
                for m in (await s.execute(select(*cols).where(cls.level == level))).mappings()
            ]
        return len(rows)

    async def op_h_filter_tuples(self, model: str, level: int) -> int:
        from sqlalchemy import select

        cls = self._models[model]
        cols = [getattr(cls, c) for c in ("id", *self._col_names(model))]
        async with self._sf() as s:
            rows = [
                tuple(r) for r in (await s.execute(select(*cols).where(cls.level == level))).all()
            ]
        return len(rows)

    def _col_names(self, model: str) -> tuple[str, ...]:
        if model == "simple":
            return ("timestamp", "level", "text")
        if model == "relations":
            return ("timestamp", "level", "text", "parent_id")
        return WIDE_COL_NAMES

    async def op_i_update_whole(self, model: str, pk: int, seq: int) -> None:
        from sqlalchemy import update

        cls = self._models[model]
        async with self._sf() as s, s.begin():
            await s.execute(update(cls).where(cls.id == pk).values(**self._row_dict(model, seq)))

    async def op_j_update_partial(self, model: str, pk: int, seq: int) -> None:
        from sqlalchemy import update

        cls = self._models[model]
        async with self._sf() as s, s.begin():
            await s.execute(update(cls).where(cls.id == pk).values(text=f"upd-{seq:06d}"))

    async def op_k_delete(self, model: str, pk: int) -> None:
        from sqlalchemy import delete

        cls = self._models[model]
        async with self._sf() as s, s.begin():
            await s.execute(delete(cls).where(cls.id == pk))


class SqlModelOpsAdapter(SqlAlchemyOpsAdapter):
    name = "sqlmodel"
    label = "SQLModel"
    driver = "asyncpg"

    def version(self) -> str:
        import sqlmodel

        return str(sqlmodel.__version__)

    async def connect(self, dsn: str, schema: str) -> None:
        import sqlalchemy as sa
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
        from sqlmodel import Field, SQLModel
        from sqlmodel.ext.asyncio.session import AsyncSession

        class SMJournal(SQLModel, table=True):
            __tablename__ = "ob_journal"
            id: int | None = Field(default=None, primary_key=True)
            timestamp: datetime = Field(sa_column=sa.Column(sa.DateTime(timezone=True)))
            level: int = Field(sa_column=sa.Column(sa.SmallInteger))
            text: str

        class SMRelNode(SQLModel, table=True):
            __tablename__ = "ob_rel_node"
            id: int | None = Field(default=None, primary_key=True)
            timestamp: datetime = Field(sa_column=sa.Column(sa.DateTime(timezone=True)))
            level: int = Field(sa_column=sa.Column(sa.SmallInteger))
            text: str
            parent_id: int | None = Field(default=None, foreign_key="ob_rel_node.id")

        class SMWide(SQLModel, table=True):
            __tablename__ = "ob_wide"
            id: int | None = Field(default=None, primary_key=True)
            timestamp: datetime = Field(sa_column=sa.Column(sa.DateTime(timezone=True)))
            level: int = Field(sa_column=sa.Column(sa.SmallInteger))
            text: str
            i1: int
            i2: int
            i3: int | None = None
            i4: int | None = None
            b1: int = Field(sa_column=sa.Column(sa.BigInteger))
            b2: int = Field(sa_column=sa.Column(sa.BigInteger))
            b3: int | None = Field(default=None, sa_column=sa.Column(sa.BigInteger, nullable=True))
            b4: int | None = Field(default=None, sa_column=sa.Column(sa.BigInteger, nullable=True))
            f1: float
            f2: float
            f3: float | None = None
            f4: float | None = None
            s1: str
            s2: str
            s3: str | None = None
            s4: str | None = None
            fl1: bool
            fl2: bool
            fl3: bool | None = None
            fl4: bool | None = None
            d1: Decimal = Field(sa_column=sa.Column(sa.Numeric(12, 2)))
            d2: Decimal = Field(sa_column=sa.Column(sa.Numeric(12, 2)))
            d3: Decimal | None = Field(
                default=None, sa_column=sa.Column(sa.Numeric(12, 2), nullable=True)
            )
            d4: Decimal | None = Field(
                default=None, sa_column=sa.Column(sa.Numeric(12, 2), nullable=True)
            )
            dt1: date
            dt2: date
            dt3: date | None = None
            dt4: date | None = None
            ts1: datetime = Field(sa_column=sa.Column(sa.DateTime(timezone=True)))
            ts2: datetime = Field(sa_column=sa.Column(sa.DateTime(timezone=True)))
            ts3: datetime | None = Field(
                default=None, sa_column=sa.Column(sa.DateTime(timezone=True), nullable=True)
            )
            ts4: datetime | None = Field(
                default=None, sa_column=sa.Column(sa.DateTime(timezone=True), nullable=True)
            )

        self._models = {"simple": SMJournal, "relations": SMRelNode, "wide": SMWide}
        self._engine = create_async_engine(
            _to_asyncpg_dsn(dsn),
            pool_size=4,
            max_overflow=0,
            connect_args={"server_settings": {"search_path": schema}},
        )
        self._sf = async_sessionmaker(self._engine, class_=AsyncSession, expire_on_commit=False)


class DjangoOpsAdapter:
    name = "django"
    label = "Django ORM"
    driver = "psycopg3"

    def __init__(self) -> None:
        self._models: dict[str, Any] = {}

    def version(self) -> str:
        import django

        return django.get_version()

    async def connect(self, dsn: str, schema: str) -> None:
        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
        import django
        from django.conf import settings
        from django.db import models

        parsed = urlparse(dsn)
        if not settings.configured:
            settings.configure(
                INSTALLED_APPS=[],
                DATABASES={
                    "default": {
                        "ENGINE": "django.db.backends.postgresql",
                        "NAME": parsed.path.lstrip("/"),
                        "USER": parsed.username or "postgres",
                        "PASSWORD": parsed.password or "",
                        "HOST": parsed.hostname or "127.0.0.1",
                        "PORT": str(parsed.port or 5432),
                        "CONN_MAX_AGE": None,
                        "OPTIONS": {"options": f"-c search_path={schema}"},
                    }
                },
                USE_TZ=True,
                TIME_ZONE="UTC",
            )
            django.setup()

        class DJJournal(models.Model):
            id = models.AutoField(primary_key=True)
            timestamp = models.DateTimeField()
            level = models.SmallIntegerField()
            text = models.CharField(max_length=255)

            class Meta:
                app_label = "ormbench"
                db_table = "ob_journal"
                managed = False

        class DJRelNode(models.Model):
            id = models.AutoField(primary_key=True)
            timestamp = models.DateTimeField()
            level = models.SmallIntegerField()
            text = models.CharField(max_length=255)
            parent = models.ForeignKey(
                "self", null=True, on_delete=models.SET_NULL, db_column="parent_id"
            )

            class Meta:
                app_label = "ormbench"
                db_table = "ob_rel_node"
                managed = False

        class DJWide(models.Model):
            id = models.AutoField(primary_key=True)
            timestamp = models.DateTimeField()
            level = models.SmallIntegerField()
            text = models.CharField(max_length=255)
            i1 = models.IntegerField()
            i2 = models.IntegerField()
            i3 = models.IntegerField(null=True)
            i4 = models.IntegerField(null=True)
            b1 = models.BigIntegerField()
            b2 = models.BigIntegerField()
            b3 = models.BigIntegerField(null=True)
            b4 = models.BigIntegerField(null=True)
            f1 = models.FloatField()
            f2 = models.FloatField()
            f3 = models.FloatField(null=True)
            f4 = models.FloatField(null=True)
            s1 = models.CharField(max_length=64)
            s2 = models.CharField(max_length=64)
            s3 = models.CharField(max_length=64, null=True)
            s4 = models.CharField(max_length=64, null=True)
            fl1 = models.BooleanField()
            fl2 = models.BooleanField()
            fl3 = models.BooleanField(null=True)
            fl4 = models.BooleanField(null=True)
            d1 = models.DecimalField(max_digits=12, decimal_places=2)
            d2 = models.DecimalField(max_digits=12, decimal_places=2)
            d3 = models.DecimalField(max_digits=12, decimal_places=2, null=True)
            d4 = models.DecimalField(max_digits=12, decimal_places=2, null=True)
            dt1 = models.DateField()
            dt2 = models.DateField()
            dt3 = models.DateField(null=True)
            dt4 = models.DateField(null=True)
            ts1 = models.DateTimeField()
            ts2 = models.DateTimeField()
            ts3 = models.DateTimeField(null=True)
            ts4 = models.DateTimeField(null=True)

            class Meta:
                app_label = "ormbench"
                db_table = "ob_wide"
                managed = False

        self._models = {"simple": DJJournal, "relations": DJRelNode, "wide": DJWide}

    async def close(self) -> None:
        from django.db import connection

        connection.close()

    def _row_dict(self, model: str, seq: int) -> dict[str, Any]:
        if model == "simple":
            r = make_simple_row(seq)
            return {"timestamp": r.timestamp, "level": r.level, "text": r.text}
        if model == "relations":
            r = make_simple_row(seq)
            return {"timestamp": r.timestamp, "level": r.level, "text": r.text, "parent_id": None}
        return make_wide_kwargs(seq)

    async def op_a_insert_single(self, model: str, seq: int) -> int:
        cls = self._models[model]
        obj = cls.objects.create(**self._row_dict(model, seq))
        return int(obj.id)

    async def op_b_insert_batch(self, model: str, seqs: list[int]) -> int:
        from django.db import transaction

        cls = self._models[model]
        with transaction.atomic():
            for seq in seqs:
                cls.objects.create(**self._row_dict(model, seq))
        return len(seqs)

    async def op_c_insert_bulk(self, model: str, seqs: list[int]) -> int:
        from django.db import transaction

        cls = self._models[model]
        objs = [cls(**self._row_dict(model, seq)) for seq in seqs]
        with transaction.atomic():
            cls.objects.bulk_create(objs)
        return len(seqs)

    async def op_d_filter_large(self, model: str, level: int) -> int:
        return len(list(self._models[model].objects.filter(level=level)))

    async def op_e_filter_small(self, model: str, level: int) -> int:
        return len(list(self._models[model].objects.filter(level=level).order_by("id")[:20]))

    async def op_f_get_pk(self, model: str, pk: int) -> int:
        obj = self._models[model].objects.get(pk=pk)
        return int(obj.id)

    async def op_g_filter_dicts(self, model: str, level: int) -> int:
        return len(list(self._models[model].objects.filter(level=level).values()))

    async def op_h_filter_tuples(self, model: str, level: int) -> int:
        return len(list(self._models[model].objects.filter(level=level).values_list()))

    async def op_i_update_whole(self, model: str, pk: int, seq: int) -> None:
        self._models[model].objects.filter(pk=pk).update(**self._row_dict(model, seq))

    async def op_j_update_partial(self, model: str, pk: int, seq: int) -> None:
        self._models[model].objects.filter(pk=pk).update(text=f"upd-{seq:06d}")

    async def op_k_delete(self, model: str, pk: int) -> None:
        self._models[model].objects.filter(pk=pk).delete()
