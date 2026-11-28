from pgdorm.migrate._catalog import MigrationHazard
from pgdorm.migrate._plan._op_base import is_safe_type_widening, is_volatile_default
from pgdorm.migrate._plan._ops import MigrationOp

__all__ = ["analyze_op_hazards", "is_safe_type_widening", "is_volatile_default"]


def analyze_op_hazards(op: MigrationOp, *, is_new_table: bool) -> tuple[MigrationHazard, ...]:
    """Classify breaking, destructive, and rewrite hazards for one `MigrationOp`."""
    return op.hazards(is_new_table=is_new_table)
