from collections.abc import Sequence

from pgdorm._pgdorm import RustCompiledQuery, RustTx
from pgdorm.enums import OnCommit, PoolMode
from pgdorm.model import ColBase, Table
from pgdorm.query import compile_copy_from, compile_stage_batch
from pgdorm.runtime._executors import ArrowStreamExportable


def _post_stage_queries(
    table: type[Table], *, index_on: Sequence[ColBase], analyze: bool
) -> list[RustCompiledQuery]:
    init_key = (
        f"temp:{table.__pg_table__}" if table.__pg_temp_mode__ is OnCommit.DELETE_ROWS else None
    )
    post: list[RustCompiledQuery] = []
    if index_on:
        col_names = [c.name for c in index_on]
        idx_name = f"idx_{table.__pg_table__}_{'_'.join(col_names)}"
        idx_key = f"temp_idx:{table.__pg_table__}:{idx_name}" if init_key is not None else None
        post.append(
            RustCompiledQuery.compile_temp_index(
                table.__pg_table__, idx_name, col_names, temp_init_key=idx_key
            )
        )
    if analyze:
        post.append(RustCompiledQuery.compile_temp_analyze(table.__pg_table__))
    return post


async def run_stage_arrow(
    rust_tx: RustTx,
    table: type[Table],
    source: ArrowStreamExportable,
    *,
    search_path: str | None,
    pool_mode: PoolMode,
    columns: Sequence[ColBase] | None = None,
    index_on: Sequence[ColBase] = (),
    analyze: bool = True,
) -> int:
    """Init `pg_temp`, stream Arrow via `COPY BINARY`, then build index + `ANALYZE`."""
    init_queries = compile_stage_batch(
        table, (), search_path=search_path, pool_mode=pool_mode, analyze=False
    )
    copy_sql, col_types, text_format, requires_pg19 = compile_copy_from(
        table, columns=columns, search_path=search_path
    )
    await rust_tx.execute_pipeline(init_queries, commit=False)
    copied = await rust_tx.copy_from_arrow(
        copy_sql, col_types, source, text_format=text_format, requires_pg19=requires_pg19
    )
    if post := _post_stage_queries(table, index_on=index_on, analyze=analyze):
        await rust_tx.execute_pipeline(post, commit=False)
    return copied
