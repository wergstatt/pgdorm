import re
from typing import assert_never

from pgdorm.migrate._plan._ops import (
    AddCheck,
    AddColumn,
    AddColumnIdentity,
    AddForeignKey,
    AddPrimaryKey,
    AddTemporalConstraint,
    AddUnique,
    AlterColumnExpression,
    AlterColumnType,
    AnalyzeTable,
    CreateIndex,
    CreatePolicy,
    CreateSchema,
    CreateTable,
    DropColumn,
    DropColumnDefault,
    DropColumnIdentity,
    DropConstraint,
    DropIndex,
    DropNotNull,
    DropSchema,
    DropTable,
    EnableRls,
    GrantSchema,
    MigrationOp,
    MigrationPlan,
    RenameColumn,
    RenameTable,
    RestartIdentity,
    RunPython,
    SetColumnDefault,
    SetNotNull,
    SyncTypeTable,
    ValidateConstraint,
)


def render_python_migration(plan: MigrationPlan, *, var_name: str | None = None) -> str:
    """Render a self-contained, `ty`-clean `pgm.Migration` data value from `plan`."""
    ident = var_name or (
        "M_" + re.sub(r"[^0-9A-Za-z]+", "_", f"{plan.version}_{plan.name}").strip("_").upper()
    )
    lines = [
        "import pgdorm.migrate as pgm",
        "",
        f"{ident} = pgm.Migration(",
        f"    version={plan.version!r},",
        f"    name={plan.name!r},",
        "    ops=(",
    ]
    for op in plan.ops:
        lines.append(f"        {_render_op_expr(op)},")
    lines.extend(["    ),", ")", ""])
    return "\n".join(lines)


def _render_op_expr(op: MigrationOp) -> str:
    match op:
        case CreateSchema():
            return f"pgm.CreateSchema(schema={op.schema!r}, if_not_exists={op.if_not_exists!r})"
        case DropSchema():
            return (
                f"pgm.DropSchema(schema={op.schema!r}, if_exists={op.if_exists!r}, "
                f"cascade={op.cascade!r})"
            )
        case CreateTable():
            return (
                f"pgm.CreateTable(table=pgm.TableSnapshot.from_dict({op.table.to_dict()!r}), "
                f"defer_fks={op.defer_fks!r})"
            )
        case DropTable():
            return f"pgm.DropTable(table={op.table!r}, cascade={op.cascade!r})"
        case RenameTable():
            return f"pgm.RenameTable(old_name={op.old_name!r}, new_name={op.new_name!r})"
        case AddColumn():
            return (
                f"pgm.AddColumn(table={op.table!r}, "
                f"column=pgm.ColumnSnapshot.from_dict({op.column.to_dict()!r}))"
            )
        case DropColumn():
            return f"pgm.DropColumn(table={op.table!r}, column={op.column!r})"
        case RenameColumn():
            return (
                f"pgm.RenameColumn(table={op.table!r}, old_name={op.old_name!r}, "
                f"new_name={op.new_name!r})"
            )
        case AlterColumnType():
            return (
                f"pgm.AlterColumnType(table={op.table!r}, column={op.column!r}, "
                f"old_type={op.old_type!r}, new_type={op.new_type!r}, using_sql={op.using_sql!r})"
            )
        case AlterColumnExpression():
            return (
                f"pgm.AlterColumnExpression(table={op.table!r}, column={op.column!r}, "
                f"old_expr={op.old_expr!r}, new_expr={op.new_expr!r}, stored={op.stored!r})"
            )
        case AddColumnIdentity():
            return f"pgm.AddColumnIdentity(table={op.table!r}, column={op.column!r})"
        case DropColumnIdentity():
            return f"pgm.DropColumnIdentity(table={op.table!r}, column={op.column!r})"
        case AddTemporalConstraint():
            return (
                f"pgm.AddTemporalConstraint(table={op.table!r}, "
                f"temporal=pgm.TemporalSnapshot.from_dict({op.temporal.to_dict()!r}))"
            )
        case SetColumnDefault():
            return (
                f"pgm.SetColumnDefault(table={op.table!r}, column={op.column!r}, "
                f"default_sql={op.default_sql!r})"
            )
        case DropColumnDefault():
            return f"pgm.DropColumnDefault(table={op.table!r}, column={op.column!r})"
        case SetNotNull():
            return (
                f"pgm.SetNotNull(table={op.table!r}, column={op.column!r}, "
                f"constraint_name={op.constraint_name!r})"
            )
        case DropNotNull():
            return f"pgm.DropNotNull(table={op.table!r}, column={op.column!r})"
        case AddForeignKey():
            return (
                f"pgm.AddForeignKey(table={op.table!r}, "
                f"fk=pgm.FkSnapshot.from_dict({op.fk.to_dict()!r}))"
            )
        case AddCheck():
            return (
                f"pgm.AddCheck(table={op.table!r}, "
                f"check=pgm.CheckSnapshot.from_dict({op.check.to_dict()!r}))"
            )
        case AddUnique():
            return (
                f"pgm.AddUnique(table={op.table!r}, "
                f"unique=pgm.UniqueSnapshot.from_dict({op.unique.to_dict()!r}))"
            )
        case AddPrimaryKey():
            return (
                f"pgm.AddPrimaryKey(table={op.table!r}, name={op.name!r}, columns={op.columns!r})"
            )
        case RestartIdentity():
            return (
                f"pgm.RestartIdentity(table={op.table!r}, column={op.column!r}, "
                f"start_with={op.start_with!r})"
            )
        case DropConstraint():
            return f"pgm.DropConstraint(table={op.table!r}, name={op.name!r})"
        case ValidateConstraint():
            return f"pgm.ValidateConstraint(table={op.table!r}, name={op.name!r})"
        case CreateIndex():
            return (
                f"pgm.CreateIndex(table={op.table!r}, "
                f"index=pgm.IndexSnapshot.from_dict({op.index.to_dict()!r}), "
                f"partitioned={op.partitioned!r})"
            )
        case DropIndex():
            return (
                f"pgm.DropIndex(table={op.table!r}, name={op.name!r}, "
                f"partitioned={op.partitioned!r})"
            )
        case SyncTypeTable():
            return (
                f"pgm.SyncTypeTable(table={op.table!r}, pk_column={op.pk_column!r}, "
                f"pk_pg_type={op.pk_pg_type!r}, seeds={op.seeds!r})"
            )
        case AnalyzeTable():
            return f"pgm.AnalyzeTable(table={op.table!r})"
        case EnableRls():
            return f"pgm.EnableRls(table={op.table!r}, force={op.force!r})"
        case CreatePolicy():
            return (
                f"pgm.CreatePolicy(table={op.table!r}, name={op.name!r}, "
                f"using_sql={op.using_sql!r}, with_check_sql={op.with_check_sql!r})"
            )
        case GrantSchema():
            return f"pgm.GrantSchema(schema={op.schema!r}, role={op.role!r}, scope={op.scope!r})"
        case RunPython():
            fn_name = getattr(op.fn, "__name__", op.name)
            return f"pgm.RunPython(name={op.name!r}, fn={fn_name})"
        case _:
            assert_never(op)
