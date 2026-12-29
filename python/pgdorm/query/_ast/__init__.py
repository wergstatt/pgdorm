"""Typed immutable SQL query AST builders (`Select`, DML, `Merge`, `SetOp`, CTEs)."""

from pgdorm.query._ast._dml import Delete as Delete
from pgdorm.query._ast._dml import Truncate as Truncate
from pgdorm.query._ast._dml import Update as Update
from pgdorm.query._ast._dml import delete as delete
from pgdorm.query._ast._dml import truncate as truncate
from pgdorm.query._ast._dml import update as update
from pgdorm.query._ast._insert import Insert as Insert
from pgdorm.query._ast._insert import InsertFromSelect as InsertFromSelect
from pgdorm.query._ast._insert import InsertMany as InsertMany
from pgdorm.query._ast._insert import OnConflictSpec as OnConflictSpec
from pgdorm.query._ast._insert import build_insert_many as build_insert_many
from pgdorm.query._ast._insert import insert as insert
from pgdorm.query._ast._into_resolver import SourceBinding as SourceBinding
from pgdorm.query._ast._into_resolver import compute_source_bindings as compute_source_bindings
from pgdorm.query._ast._into_resolver import resolve_select_into as resolve_select_into
from pgdorm.query._ast._joins import AsofJoinSpec as AsofJoinSpec
from pgdorm.query._ast._joins import IncludeBuilder as IncludeBuilder
from pgdorm.query._ast._joins import IncludeSpec as IncludeSpec
from pgdorm.query._ast._joins import JoinSpec as JoinSpec
from pgdorm.query._ast._joins import KnnJoinSpec as KnnJoinSpec
from pgdorm.query._ast._joins import LateralJoinSpec as LateralJoinSpec
from pgdorm.query._ast._joins import ResolvedJoinPair as ResolvedJoinPair
from pgdorm.query._ast._joins import SemiAntiJoinSpec as SemiAntiJoinSpec
from pgdorm.query._ast._joins import include as include
from pgdorm.query._ast._joins import is_cols_indexed_btree as is_cols_indexed_btree
from pgdorm.query._ast._joins import lint_join_pair_indexed as lint_join_pair_indexed
from pgdorm.query._ast._joins import resolve_fk_join as resolve_fk_join
from pgdorm.query._ast._merge import Merge as Merge
from pgdorm.query._ast._merge import MergeWhenClause as MergeWhenClause
from pgdorm.query._ast._merge import merge as merge
from pgdorm.query._ast._proj_infer import item_projected_entry as item_projected_entry
from pgdorm.query._ast._proj_infer import item_source_col as item_source_col
from pgdorm.query._ast._proj_infer import source_projected_entries as source_projected_entries
from pgdorm.query._ast._returning import Returning as Returning
from pgdorm.query._ast._select import FuncSelect as FuncSelect
from pgdorm.query._ast._select import ResultRow as ResultRow
from pgdorm.query._ast._select import SeekSpec as SeekSpec
from pgdorm.query._ast._select import Select as Select
from pgdorm.query._ast._select import has as has
from pgdorm.query._ast._select import lower_semi_anti_spec as lower_semi_anti_spec
from pgdorm.query._ast._select import select as select
from pgdorm.query._ast._select import select_expr as select_expr
from pgdorm.query._ast._select import select_from_func as select_from_func
from pgdorm.query._ast._select_helpers import is_seek_col_nullable as is_seek_col_nullable
from pgdorm.query._ast._select_helpers import lint_temporal_index as lint_temporal_index
from pgdorm.query._ast._select_helpers import (
    outer_join_nullified_aliases as outer_join_nullified_aliases,
)
from pgdorm.query._ast._select_ops import CteTarget as CteTarget
from pgdorm.query._ast._select_ops import HydrationTarget as HydrationTarget
from pgdorm.query._ast._select_ops import LateralSubquery as LateralSubquery
from pgdorm.query._ast._select_ops import QueryRow as QueryRow
from pgdorm.query._ast._select_ops import TableRef as TableRef
from pgdorm.query._ast._select_ops import exists as exists
from pgdorm.query._ast._select_ops import in_subquery as in_subquery
from pgdorm.query._ast._select_ops import lateral as lateral
from pgdorm.query._ast._select_ops import not_exists as not_exists
from pgdorm.query._ast._select_ops import not_in_subquery as not_in_subquery
from pgdorm.query._ast._select_ops import subquery as subquery
from pgdorm.query._ast._setop_cte import SetOp as SetOp
from pgdorm.query._ast._setop_cte import WithQuery as WithQuery
from pgdorm.query._ast._setop_cte import WriteWithQuery as WriteWithQuery
from pgdorm.query._ast._setop_cte import cte as cte
from pgdorm.query._ast._setop_cte import except_ as except_
from pgdorm.query._ast._setop_cte import except_all as except_all
from pgdorm.query._ast._setop_cte import infer_projected_cols as infer_projected_cols
from pgdorm.query._ast._setop_cte import infer_projected_types as infer_projected_types
from pgdorm.query._ast._setop_cte import intersect as intersect
from pgdorm.query._ast._setop_cte import intersect_all as intersect_all
from pgdorm.query._ast._setop_cte import recursive_cte as recursive_cte
from pgdorm.query._ast._setop_cte import union as union
from pgdorm.query._ast._setop_cte import union_all as union_all
from pgdorm.query._ast._setop_cte import with_ as with_
from pgdorm.query._ast._sources import EMPTY_STMT_CHILDREN as EMPTY_STMT_CHILDREN
from pgdorm.query._ast._sources import AnyCte as AnyCte
from pgdorm.query._ast._sources import AnyTableLike as AnyTableLike
from pgdorm.query._ast._sources import Cte as Cte
from pgdorm.query._ast._sources import CteRef as CteRef
from pgdorm.query._ast._sources import Executable as Executable
from pgdorm.query._ast._sources import FromSource as FromSource
from pgdorm.query._ast._sources import FuncSource as FuncSource
from pgdorm.query._ast._sources import KeyedSeed as KeyedSeed
from pgdorm.query._ast._sources import KeyedStepInput as KeyedStepInput
from pgdorm.query._ast._sources import LateralSource as LateralSource
from pgdorm.query._ast._sources import ReadQuery as ReadQuery
from pgdorm.query._ast._sources import RecursiveCte as RecursiveCte
from pgdorm.query._ast._sources import SelectSource as SelectSource
from pgdorm.query._ast._sources import StmtChildren as StmtChildren
from pgdorm.query._ast._sources import WriteCte as WriteCte
from pgdorm.query._ast._sources import is_concrete_table as is_concrete_table
from pgdorm.query._ast._sources import iter_expr_nodes as iter_expr_nodes
from pgdorm.query._ast._sources import source_alias_name as source_alias_name
from pgdorm.query._ast._sources import unwrap_table_cls as unwrap_table_cls
from pgdorm.query._ast._unnest import UnnestSource as UnnestSource
from pgdorm.query._ast._unnest import unnest as unnest
from pgdorm.query._ast._update_many import UpdateMany as UpdateMany
from pgdorm.query._ast._update_many import update_many as update_many

type DmlStatement = (
    Insert[object]
    | InsertMany[object]
    | Update[object]
    | UpdateMany[object]
    | Delete[object]
    | Truncate[object]
    | Merge[object, object]
    | Returning[object]
    | WriteWithQuery[object]
)
type Statement = ReadQuery[object] | DmlStatement
