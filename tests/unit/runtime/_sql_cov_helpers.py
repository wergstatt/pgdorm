from pgdorm.enums import SqlBranchKind
from pgdorm.runtime import SqlBranch, SqlQueryCoverage
from pgdorm.typing import JsonValue


def make_branch(
    idx: int,
    *,
    kind: SqlBranchKind = SqlBranchKind.WHERE_PREDICATE,
    outcome: str = "true",
    decision_id: int = 0,
    sql_fragment: str | None = None,
    description: str | None = None,
) -> SqlBranch:
    return SqlBranch(
        branch_id=f"b{idx}",
        kind=kind,
        outcome=outcome,
        sql_fragment=f"col_{idx} > 0" if sql_fragment is None else sql_fragment,
        description=f"branch {idx} ({outcome})" if description is None else description,
        decision_id=decision_id,
    )


def make_query(
    shape_hash: str,
    sql: str = "SELECT 1",
    *,
    branches: tuple[SqlBranch, ...] = (),
    hit_mask: int = 0,
    hit_counts: tuple[int, ...] | None = None,
    executions: int = 1,
    **kwargs: object,
) -> SqlQueryCoverage:
    counts = (
        tuple(1 if (hit_mask >> i) & 1 else 0 for i in range(len(branches)))
        if hit_counts is None
        else hit_counts
    )
    return SqlQueryCoverage(
        shape_hash=shape_hash,
        sql=sql,
        branches=branches,
        hit_mask=hit_mask,
        hit_counts=counts,
        executions=executions,
        **kwargs,  # ty: ignore[invalid-argument-type]
    )


def make_branch_payload(**over: JsonValue) -> dict[str, JsonValue]:
    base: dict[str, JsonValue] = {
        "branch_id": "b0",
        "kind": "where_predicate",
        "outcome": "true",
        "sql_fragment": "x",
        "description": "x",
    }
    return {**base, **over}


def make_query_payload(**over: JsonValue) -> dict[str, JsonValue]:
    base: dict[str, JsonValue] = {
        "shape_hash": "a",
        "sql": "SELECT 1",
        "hit_mask_hex": "0",
        "executions": 1,
    }
    return {**base, **over}


def make_payload(*queries: JsonValue, version: JsonValue = 1) -> dict[str, JsonValue]:
    return {"schema_version": version, "queries": list(queries)}
