"""Tortoise ORM, Piccolo ORM, and Peewee adapters for the A-K x 3-model suite."""

from typing import Any, ClassVar
from urllib.parse import urlparse

from tortoise import fields as t_fields
from tortoise.models import Model as TortoiseModel

from bench.orm_benchmarks.spec import make_simple_row, make_wide_kwargs


class _TJournal(TortoiseModel):
    id = t_fields.IntField(primary_key=True)
    timestamp = t_fields.DatetimeField()
    level = t_fields.SmallIntField()
    text = t_fields.CharField(max_length=255)

    class Meta:
        table = "ob_journal"


class _TRelNode(TortoiseModel):
    id = t_fields.IntField(primary_key=True)
    timestamp = t_fields.DatetimeField()
    level = t_fields.SmallIntField()
    text = t_fields.CharField(max_length=255)
    parent = t_fields.ForeignKeyField(
        "ormbench._TRelNode", null=True, source_field="parent_id", on_delete=t_fields.SET_NULL
    )

    class Meta:
        table = "ob_rel_node"


class _TWide(TortoiseModel):
    id = t_fields.IntField(primary_key=True)
    timestamp = t_fields.DatetimeField()
    level = t_fields.SmallIntField()
    text = t_fields.CharField(max_length=255)
    i1 = t_fields.IntField()
    i2 = t_fields.IntField()
    i3 = t_fields.IntField(null=True)
    i4 = t_fields.IntField(null=True)
    b1 = t_fields.BigIntField()
    b2 = t_fields.BigIntField()
    b3 = t_fields.BigIntField(null=True)
    b4 = t_fields.BigIntField(null=True)
    f1 = t_fields.FloatField()
    f2 = t_fields.FloatField()
    f3 = t_fields.FloatField(null=True)
    f4 = t_fields.FloatField(null=True)
    s1 = t_fields.CharField(max_length=64)
    s2 = t_fields.CharField(max_length=64)
    s3 = t_fields.CharField(max_length=64, null=True)
    s4 = t_fields.CharField(max_length=64, null=True)
    fl1 = t_fields.BooleanField()
    fl2 = t_fields.BooleanField()
    fl3 = t_fields.BooleanField(null=True)
    fl4 = t_fields.BooleanField(null=True)
    d1 = t_fields.DecimalField(max_digits=12, decimal_places=2)
    d2 = t_fields.DecimalField(max_digits=12, decimal_places=2)
    d3 = t_fields.DecimalField(max_digits=12, decimal_places=2, null=True)
    d4 = t_fields.DecimalField(max_digits=12, decimal_places=2, null=True)
    dt1 = t_fields.DateField()
    dt2 = t_fields.DateField()
    dt3 = t_fields.DateField(null=True)
    dt4 = t_fields.DateField(null=True)
    ts1 = t_fields.DatetimeField()
    ts2 = t_fields.DatetimeField()
    ts3 = t_fields.DatetimeField(null=True)
    ts4 = t_fields.DatetimeField(null=True)

    class Meta:
        table = "ob_wide"


class TortoiseOpsAdapter:
    name = "tortoise"
    label = "Tortoise ORM"
    driver = "asyncpg"

    _MODELS: ClassVar[dict[str, Any]] = {
        "simple": _TJournal,
        "relations": _TRelNode,
        "wide": _TWide,
    }

    def version(self) -> str:
        import tortoise

        return str(tortoise.__version__)

    async def connect(self, dsn: str, schema: str) -> None:
        from tortoise import Tortoise

        parsed = urlparse(dsn)
        await Tortoise.init(
            config={
                "connections": {
                    "default": {
                        "engine": "tortoise.backends.asyncpg",
                        "credentials": {
                            "host": parsed.hostname or "127.0.0.1",
                            "port": parsed.port or 5432,
                            "user": parsed.username or "postgres",
                            "password": parsed.password or "",
                            "database": parsed.path.lstrip("/"),
                            "schema": schema,
                            "minsize": 1,
                            "maxsize": 4,
                        },
                    }
                },
                "apps": {"ormbench": {"models": [__name__], "default_connection": "default"}},
            }
        )

    async def close(self) -> None:
        from tortoise import Tortoise

        await Tortoise.close_connections()

    def _row_dict(self, model: str, seq: int) -> dict[str, Any]:
        if model == "simple":
            r = make_simple_row(seq)
            return {"timestamp": r.timestamp, "level": r.level, "text": r.text}
        if model == "relations":
            r = make_simple_row(seq)
            return {"timestamp": r.timestamp, "level": r.level, "text": r.text, "parent_id": None}
        return make_wide_kwargs(seq)

    async def op_a_insert_single(self, model: str, seq: int) -> int:
        obj = await self._MODELS[model].create(**self._row_dict(model, seq))
        return int(obj.id)

    async def op_b_insert_batch(self, model: str, seqs: list[int]) -> int:
        from tortoise.transactions import in_transaction

        cls = self._MODELS[model]
        async with in_transaction():
            for seq in seqs:
                await cls.create(**self._row_dict(model, seq))
        return len(seqs)

    async def op_c_insert_bulk(self, model: str, seqs: list[int]) -> int:
        from tortoise.transactions import in_transaction

        cls = self._MODELS[model]
        objs = [cls(**self._row_dict(model, seq)) for seq in seqs]
        async with in_transaction():
            await cls.bulk_create(objs)
        return len(seqs)

    async def op_d_filter_large(self, model: str, level: int) -> int:
        return len(await self._MODELS[model].filter(level=level))

    async def op_e_filter_small(self, model: str, level: int) -> int:
        return len(await self._MODELS[model].filter(level=level).order_by("id").limit(20))

    async def op_f_get_pk(self, model: str, pk: int) -> int:
        obj = await self._MODELS[model].get(id=pk)
        return int(obj.id)

    async def op_g_filter_dicts(self, model: str, level: int) -> int:
        return len(await self._MODELS[model].filter(level=level).values())

    async def op_h_filter_tuples(self, model: str, level: int) -> int:
        return len(await self._MODELS[model].filter(level=level).values_list())

    async def op_i_update_whole(self, model: str, pk: int, seq: int) -> None:
        await self._MODELS[model].filter(id=pk).update(**self._row_dict(model, seq))

    async def op_j_update_partial(self, model: str, pk: int, seq: int) -> None:
        await self._MODELS[model].filter(id=pk).update(text=f"upd-{seq:06d}")

    async def op_k_delete(self, model: str, pk: int) -> None:
        await self._MODELS[model].filter(id=pk).delete()


class PiccoloOpsAdapter:
    name = "piccolo"
    label = "Piccolo ORM"
    driver = "asyncpg"

    def __init__(self) -> None:
        self._engine: Any = None
        self._models: dict[str, Any] = {}

    def version(self) -> str:
        import piccolo

        return str(piccolo.__VERSION__)

    async def connect(self, dsn: str, schema: str) -> None:
        from piccolo.columns import (
            BigInt,
            Boolean,
            Date,
            DoublePrecision,
            ForeignKey,
            Integer,
            Numeric,
            Serial,
            SmallInt,
            Timestamptz,
            Varchar,
        )
        from piccolo.engine.postgres import PostgresEngine
        from piccolo.table import Table

        parsed = urlparse(dsn)
        self._engine = PostgresEngine(
            config={
                "host": parsed.hostname or "127.0.0.1",
                "port": parsed.port or 5432,
                "user": parsed.username or "postgres",
                "password": parsed.password or "",
                "database": parsed.path.lstrip("/"),
                "server_settings": {"search_path": schema},
            }
        )
        await self._engine.start_connection_pool(min_size=1, max_size=4)
        engine = self._engine

        class PJournal(Table, db=engine, tablename="ob_journal"):
            id = Serial(primary_key=True)
            timestamp = Timestamptz()
            level = SmallInt()
            text = Varchar(length=255)

        class PRelNode(Table, db=engine, tablename="ob_rel_node"):
            id = Serial(primary_key=True)
            timestamp = Timestamptz()
            level = SmallInt()
            text = Varchar(length=255)
            parent_id = ForeignKey(references="self", null=True)

        class PWide(Table, db=engine, tablename="ob_wide"):
            id = Serial(primary_key=True)
            timestamp = Timestamptz()
            level = SmallInt()
            text = Varchar(length=255)
            i1 = Integer()
            i2 = Integer()
            i3 = Integer(null=True)
            i4 = Integer(null=True)
            b1 = BigInt()
            b2 = BigInt()
            b3 = BigInt(null=True)
            b4 = BigInt(null=True)
            f1 = DoublePrecision()
            f2 = DoublePrecision()
            f3 = DoublePrecision(null=True)
            f4 = DoublePrecision(null=True)
            s1 = Varchar(length=64)
            s2 = Varchar(length=64)
            s3 = Varchar(length=64, null=True)
            s4 = Varchar(length=64, null=True)
            fl1 = Boolean()
            fl2 = Boolean()
            fl3 = Boolean(null=True)
            fl4 = Boolean(null=True)
            d1 = Numeric(digits=(12, 2))
            d2 = Numeric(digits=(12, 2))
            d3 = Numeric(digits=(12, 2), null=True)
            d4 = Numeric(digits=(12, 2), null=True)
            dt1 = Date()
            dt2 = Date()
            dt3 = Date(null=True)
            dt4 = Date(null=True)
            ts1 = Timestamptz()
            ts2 = Timestamptz()
            ts3 = Timestamptz(null=True)
            ts4 = Timestamptz(null=True)

        self._models = {"simple": PJournal, "relations": PRelNode, "wide": PWide}

    async def close(self) -> None:
        if self._engine is not None:
            await self._engine.close_connection_pool()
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
        res = await cls.insert(cls(**self._row_dict(model, seq))).returning(cls.id)
        return int(res[0]["id"])

    async def op_b_insert_batch(self, model: str, seqs: list[int]) -> int:
        cls = self._models[model]
        async with self._engine.transaction():
            for seq in seqs:
                await cls.insert(cls(**self._row_dict(model, seq)))
        return len(seqs)

    async def op_c_insert_bulk(self, model: str, seqs: list[int]) -> int:
        cls = self._models[model]
        objs = [cls(**self._row_dict(model, seq)) for seq in seqs]
        async with self._engine.transaction():
            await cls.insert(*objs)
        return len(seqs)

    async def op_d_filter_large(self, model: str, level: int) -> int:
        cls = self._models[model]
        return len(await cls.objects().where(cls.level == level))

    async def op_e_filter_small(self, model: str, level: int) -> int:
        cls = self._models[model]
        return len(await cls.objects().where(cls.level == level).order_by(cls.id).limit(20))

    async def op_f_get_pk(self, model: str, pk: int) -> int:
        cls = self._models[model]
        obj = await cls.objects().get(cls.id == pk)
        assert obj is not None
        return int(obj.id)

    async def op_g_filter_dicts(self, model: str, level: int) -> int:
        cls = self._models[model]
        return len(await cls.select().where(cls.level == level))

    async def op_h_filter_tuples(self, model: str, level: int) -> int:
        cls = self._models[model]
        rows = await cls.select().where(cls.level == level)
        return len([tuple(r.values()) for r in rows])

    async def op_i_update_whole(self, model: str, pk: int, seq: int) -> None:
        cls = self._models[model]
        await cls.update(self._row_dict(model, seq)).where(cls.id == pk)

    async def op_j_update_partial(self, model: str, pk: int, seq: int) -> None:
        cls = self._models[model]
        await cls.update({cls.text: f"upd-{seq:06d}"}).where(cls.id == pk)

    async def op_k_delete(self, model: str, pk: int) -> None:
        cls = self._models[model]
        await cls.delete().where(cls.id == pk)


class PeeweeOpsAdapter:
    name = "peewee"
    label = "Peewee"
    driver = "psycopg3"

    def __init__(self) -> None:
        self._db: Any = None
        self._models: dict[str, Any] = {}

    def version(self) -> str:
        import peewee as pw

        return str(pw.__version__)

    async def connect(self, dsn: str, schema: str) -> None:
        import peewee as pw

        parsed = urlparse(dsn)
        db = pw.PostgresqlDatabase(
            parsed.path.lstrip("/"),
            user=parsed.username or "postgres",
            password=parsed.password or "",
            host=parsed.hostname or "127.0.0.1",
            port=parsed.port or 5432,
            prefer_psycopg3=True,
            options=f"-c search_path={schema}",
        )
        db.connect()
        self._db = db

        class Base(pw.Model):
            class Meta:
                database = db

        class PWJournal(Base):
            id = pw.AutoField()
            timestamp = pw.DateTimeField()
            level = pw.SmallIntegerField()
            text = pw.CharField(max_length=255)

            class Meta:
                table_name = "ob_journal"

        class PWRelNode(Base):
            id = pw.AutoField()
            timestamp = pw.DateTimeField()
            level = pw.SmallIntegerField()
            text = pw.CharField(max_length=255)
            parent = pw.ForeignKeyField("self", null=True, column_name="parent_id")

            class Meta:
                table_name = "ob_rel_node"

        class PWWide(Base):
            id = pw.AutoField()
            timestamp = pw.DateTimeField()
            level = pw.SmallIntegerField()
            text = pw.CharField(max_length=255)
            i1 = pw.IntegerField()
            i2 = pw.IntegerField()
            i3 = pw.IntegerField(null=True)
            i4 = pw.IntegerField(null=True)
            b1 = pw.BigIntegerField()
            b2 = pw.BigIntegerField()
            b3 = pw.BigIntegerField(null=True)
            b4 = pw.BigIntegerField(null=True)
            f1 = pw.DoubleField()
            f2 = pw.DoubleField()
            f3 = pw.DoubleField(null=True)
            f4 = pw.DoubleField(null=True)
            s1 = pw.CharField(max_length=64)
            s2 = pw.CharField(max_length=64)
            s3 = pw.CharField(max_length=64, null=True)
            s4 = pw.CharField(max_length=64, null=True)
            fl1 = pw.BooleanField()
            fl2 = pw.BooleanField()
            fl3 = pw.BooleanField(null=True)
            fl4 = pw.BooleanField(null=True)
            d1 = pw.DecimalField(max_digits=12, decimal_places=2)
            d2 = pw.DecimalField(max_digits=12, decimal_places=2)
            d3 = pw.DecimalField(max_digits=12, decimal_places=2, null=True)
            d4 = pw.DecimalField(max_digits=12, decimal_places=2, null=True)
            dt1 = pw.DateField()
            dt2 = pw.DateField()
            dt3 = pw.DateField(null=True)
            dt4 = pw.DateField(null=True)
            ts1 = pw.DateTimeField()
            ts2 = pw.DateTimeField()
            ts3 = pw.DateTimeField(null=True)
            ts4 = pw.DateTimeField(null=True)

            class Meta:
                table_name = "ob_wide"

        self._models = {"simple": PWJournal, "relations": PWRelNode, "wide": PWWide}

    async def close(self) -> None:
        if self._db is not None and not self._db.is_closed():
            self._db.close()

    def _row_dict(self, model: str, seq: int) -> dict[str, Any]:
        if model == "simple":
            r = make_simple_row(seq)
            return {"timestamp": r.timestamp, "level": r.level, "text": r.text}
        if model == "relations":
            r = make_simple_row(seq)
            return {"timestamp": r.timestamp, "level": r.level, "text": r.text, "parent": None}
        return make_wide_kwargs(seq)

    async def op_a_insert_single(self, model: str, seq: int) -> int:
        obj = self._models[model].create(**self._row_dict(model, seq))
        return int(obj.id)

    async def op_b_insert_batch(self, model: str, seqs: list[int]) -> int:
        cls = self._models[model]
        with self._db.atomic():
            for seq in seqs:
                cls.create(**self._row_dict(model, seq))
        return len(seqs)

    async def op_c_insert_bulk(self, model: str, seqs: list[int]) -> int:
        cls = self._models[model]
        dicts = [self._row_dict(model, seq) for seq in seqs]
        with self._db.atomic():
            cls.insert_many(dicts).execute()
        return len(seqs)

    async def op_d_filter_large(self, model: str, level: int) -> int:
        cls = self._models[model]
        return len(list(cls.select().where(cls.level == level)))

    async def op_e_filter_small(self, model: str, level: int) -> int:
        cls = self._models[model]
        return len(list(cls.select().where(cls.level == level).order_by(cls.id).limit(20)))

    async def op_f_get_pk(self, model: str, pk: int) -> int:
        obj = self._models[model].get_by_id(pk)
        return int(obj.id)

    async def op_g_filter_dicts(self, model: str, level: int) -> int:
        cls = self._models[model]
        return len(list(cls.select().where(cls.level == level).dicts()))

    async def op_h_filter_tuples(self, model: str, level: int) -> int:
        cls = self._models[model]
        return len(list(cls.select().where(cls.level == level).tuples()))

    async def op_i_update_whole(self, model: str, pk: int, seq: int) -> None:
        cls = self._models[model]
        cls.update(**self._row_dict(model, seq)).where(cls.id == pk).execute()

    async def op_j_update_partial(self, model: str, pk: int, seq: int) -> None:
        cls = self._models[model]
        cls.update(text=f"upd-{seq:06d}").where(cls.id == pk).execute()

    async def op_k_delete(self, model: str, pk: int) -> None:
        cls = self._models[model]
        cls.delete().where(cls.id == pk).execute()
