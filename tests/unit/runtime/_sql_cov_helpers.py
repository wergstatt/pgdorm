from pgdorm.enums import SqlBranchKind
from pgdorm.runtime import SqlBranch


def make_branch(
    idx: int,
    *,
    kind: SqlBranchKind = SqlBranchKind.WHERE_PREDICATE,
    outcome: str = "true",
    decision_id: int = 0,
) -> SqlBranch:
    return SqlBranch(
        branch_id=f"b{idx}",
        kind=kind,
        outcome=outcome,
        sql_fragment=f"col_{idx} > 0",
        description=f"branch {idx} ({outcome})",
        decision_id=decision_id,
    )
