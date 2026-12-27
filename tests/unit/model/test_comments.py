from dataclasses import replace

import pytest
from pydantic import TypeAdapter

import pgdorm as pgd
from pgdorm.query._internal import CompiledDdl
from tests.test_support.dorm import Dormitory, Guest, Species
from tests.test_support.external_fk_fixtures import AuthUser

pytestmark = pytest.mark.unit


def test_all_field_specifiers_accept_comment_and_reject_invalid() -> None:
    specs = (
        pgd.pk(comment="surrogate pk"),
        pgd.col(comment="plain col"),
        pgd.jsonb(comment="json payload"),
        pgd.fk(Guest, on_delete=pgd.enums.OnDelete.CASCADE, comment="guest fk"),
        pgd.self_fk(on_delete=pgd.enums.OnDelete.SET_NULL, comment="parent fk"),
        pgd.generated(comment="computed col"),
        pgd.created_at(comment="creation ts"),
        pgd.updated_at(comment="update ts"),
        pgd.public_id(comment="server uuid"),
        pgd.public_id(server_managed=False, default=pgd.UNSET, comment="client uuid"),
        pgd.partition_key(comment="partition key"),
        pgd.logical_fk(AuthUser, comment="external ref"),
        pgd.discriminator(Species, comment="variant kind"),
    )
    comments = [s.comment for s in specs]
    assert comments == [
        "surrogate pk",
        "plain col",
        "json payload",
        "guest fk",
        "parent fk",
        "computed col",
        "creation ts",
        "update ts",
        "server uuid",
        "client uuid",
        "partition key",
        "external ref",
        "variant kind",
    ]

    for bad in ("", "has\0nul"):
        with pytest.raises(pgd.SchemaLintError):
            pgd.col(comment=bad)
        with pytest.raises(pgd.SchemaLintError):
            pgd.pk(comment=bad)

    with pytest.raises(TypeError, match="comment must be str or None"):
        pgd.col(comment=123)  # ty: ignore[invalid-argument-type]


@pytest.mark.negative_guardrail
def test_table_and_type_table_comments_ir_ddl_erd_and_validation() -> None:
    class AbstractKind(pgd.TypeTable, schema="app", abstract=True, comment="Base kind"):
        pass

    assert AbstractKind.__pg_comment__ == "Base kind"

    class AlertType(pgd.TypeTable, schema="app", comment="Alert severities"):
        LOW = 1
        HIGH = 2

    assert AlertType.__pg_comment__ == "Alert severities"
    ddl_cls = CompiledDdl
    tt_spec = AlertType._to_ir_spec()
    assert tt_spec.comment == "Alert severities"
    tt_ddls = [d.sql for d in ddl_cls.create_table_from_ir(tt_spec)]
    assert tt_ddls[-1] == "COMMENT ON TABLE app.alert_type IS 'Alert severities'"

    class Alert(pgd.Table, schema="app", comment="System's alerts"):
        alert_id: pgd.Col[int] = pgd.pk(comment="Primary alert id")
        alert_type_id: pgd.Col[AlertType] = pgd.fk(
            AlertType, on_delete=pgd.enums.OnDelete.RESTRICT, comment="Severity code"
        )
        title: pgd.Col[str] = pgd.col(comment="Short & <clear> title")

    spec = Alert._to_ir_spec()
    assert spec.comment == "System's alerts"
    assert [c.comment for c in spec.columns] == [
        "Primary alert id",
        "Severity code",
        "Short & <clear> title",
    ]
    ddls = [d.sql for d in ddl_cls.create_table_from_ir(spec)]
    assert "COMMENT ON TABLE app.alert IS 'System''s alerts'" in ddls
    assert "COMMENT ON COLUMN app.alert.alert_id IS 'Primary alert id'" in ddls
    assert "COMMENT ON COLUMN app.alert.alert_type_id IS 'Severity code'" in ddls
    assert "COMMENT ON COLUMN app.alert.title IS 'Short & <clear> title'" in ddls

    svg = pgd.to_svg_erd(AlertType, Alert)
    assert "<title>alert — System's alerts</title>" in svg
    assert "<title>Short &amp; &lt;clear&gt; title</title>title</text>" in svg
    assert "<title>alert_type — Alert severities</title>" in svg

    # Pydantic v2 JSON Schema propagates Table/Col comment= to description on Table/Create/Patch.
    for mode in ("validation", "serialization"):
        tbl_js = TypeAdapter(Alert).json_schema(mode=mode)
        assert tbl_js["description"] == "System's alerts"
        assert tbl_js["properties"]["alert_id"]["description"] == "Primary alert id"
        assert tbl_js["properties"]["alert_type_id"]["description"] == "Severity code"
        assert tbl_js["properties"]["title"]["description"] == "Short & <clear> title"

    create_js = TypeAdapter(pgd.Create[Alert]).json_schema()
    assert create_js["description"] == "System's alerts"
    assert create_js["properties"]["title"]["description"] == "Short & <clear> title"

    patch_js = TypeAdapter(pgd.Patch[Alert]).json_schema()
    assert patch_js["description"] == "System's alerts"
    assert patch_js["properties"]["title"]["description"] == "Short & <clear> title"

    # Dormitory Guest propagates its real comments; uncommented tables/columns omit "description".
    guest_js = TypeAdapter(Guest).json_schema()
    assert guest_js["description"] == Guest.__pg_comment__
    assert guest_js["properties"]["email"]["description"] == Guest.__pg_columns__["email"].comment
    assert "description" not in guest_js["properties"]["first_name"]
    plain_js = TypeAdapter(AuthUser).json_schema()
    assert "description" not in plain_js

    with pytest.raises(pgd.SchemaLintError, match="empty string comment"):

        class EmptyTableComment(pgd.Table, schema="app", comment=""):
            empty_table_comment_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(pgd.SchemaLintError, match="NUL bytes"):

        class NulTableComment(pgd.Table, schema="app", comment="bad\0"):
            nul_table_comment_id: pgd.Col[int] = pgd.pk()

    with pytest.raises(pgd.SchemaLintError, match="empty string comment"):

        class EmptyTypeTableCommentType(pgd.TypeTable, schema="app", comment=""):
            A = 1

    with pytest.raises(pgd.SchemaLintError, match="NUL bytes"):

        class NulTypeTableCommentType(pgd.TypeTable, schema="app", comment="a\0b"):
            A = 1


def test_compiled_ddl_comment_helpers_and_ir_guardrails() -> None:
    ddl_cls = CompiledDdl
    assert (
        ddl_cls.comment_on_table("dorm", "room", "Room's note").sql
        == "COMMENT ON TABLE dorm.room IS 'Room''s note'"
    )
    assert ddl_cls.comment_on_table(None, "room", None).sql == "COMMENT ON TABLE room IS NULL"
    assert (
        ddl_cls.comment_on_column("dorm", "room", "number", "Wing & bay").sql
        == "COMMENT ON COLUMN dorm.room.number IS 'Wing & bay'"
    )
    assert (
        ddl_cls.comment_on_column("dorm", "room", "number", None).sql
        == "COMMENT ON COLUMN dorm.room.number IS NULL"
    )

    for bad in ("", "bad\0comment"):
        with pytest.raises(ValueError, match="comment"):
            ddl_cls.comment_on_table("dorm", "room", bad)
        with pytest.raises(ValueError, match="comment"):
            ddl_cls.comment_on_column("dorm", "room", "number", bad)

    # Unannotated Dormitory table emits zero COMMENT ON statements and accepts raw IR guardrails.
    dorm_spec = Dormitory._to_ir_spec()
    dorm_ddls = [d.sql for d in ddl_cls.create_table_from_ir(dorm_spec)]
    assert all(not sql.startswith("COMMENT ON") for sql in dorm_ddls)

    with pytest.raises(ValueError, match="empty SQL comment"):
        ddl_cls.create_table_from_ir(replace(dorm_spec, comment=""))
    with pytest.raises(ValueError, match="NUL bytes"):
        ddl_cls.create_table_from_ir(
            replace(dorm_spec, columns=(replace(dorm_spec.columns[0], comment="x\0y"),))
        )
