"""Isolated subprocess worker executing all 3 models x 11 ops for one ORM contender."""

import argparse
import asyncio
import gc
import json
import math
import statistics
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from bench.metrics import read_counters
from bench.orm_benchmarks.spec import (
    BATCH_SIZE,
    BULK_SIZE,
    FILTER_LEVEL,
    MODEL_ORDER,
    OP_ORDER,
    SEED_ROWS,
    OrmOpsAdapter,
    reset_and_seed,
    setup_schema,
)


def _load_contender(name: str) -> OrmOpsAdapter:
    if name == "pgdorm":
        from bench.orm_benchmarks.adapters_core import PgdormOpsAdapter

        return PgdormOpsAdapter()
    if name == "pgdorm_prepared":
        from bench.orm_benchmarks.adapters_core import PgdormPreparedOpsAdapter

        return PgdormPreparedOpsAdapter()
    if name == "asyncpg":
        from bench.orm_benchmarks.adapters_core import AsyncpgOpsAdapter

        return AsyncpgOpsAdapter()
    if name == "sqlalchemy":
        from bench.orm_benchmarks.adapters_sa_dj import SqlAlchemyOpsAdapter

        return SqlAlchemyOpsAdapter()
    if name == "sqlmodel":
        from bench.orm_benchmarks.adapters_sa_dj import SqlModelOpsAdapter

        return SqlModelOpsAdapter()
    if name == "django":
        from bench.orm_benchmarks.adapters_sa_dj import DjangoOpsAdapter

        return DjangoOpsAdapter()
    if name == "tortoise":
        from bench.orm_benchmarks.adapters_tp_pw import TortoiseOpsAdapter

        return TortoiseOpsAdapter()
    if name == "piccolo":
        from bench.orm_benchmarks.adapters_tp_pw import PiccoloOpsAdapter

        return PiccoloOpsAdapter()
    if name == "peewee":
        from bench.orm_benchmarks.adapters_tp_pw import PeeweeOpsAdapter

        return PeeweeOpsAdapter()
    raise KeyError(f"Unknown contender: {name!r}")


async def _bench_op(
    fn: Callable[[], Awaitable[None]],
    *,
    warmup: int,
    iters: int,
    rows_per_iter: int = 1,
    blocks: int = 3,
) -> dict[str, Any]:
    for _ in range(warmup):
        await fn()

    per_block = max(1, iters // blocks)
    ops_samples: list[float] = []
    us_samples: list[float] = []
    cpu_samples: list[float] = []
    instr_samples: list[float] = []
    total_elapsed = 0.0
    total_ops_per_block = per_block * rows_per_iter

    for _ in range(blocks):
        gc.collect()
        snap0 = read_counters()
        t0 = time.perf_counter()
        for _ in range(per_block):
            await fn()
        elapsed = time.perf_counter() - t0
        snap1 = read_counters()
        total_elapsed += elapsed
        ops_samples.append(total_ops_per_block / elapsed if elapsed > 0 else 0.0)
        us_samples.append((elapsed * 1_000_000.0) / total_ops_per_block)
        cpu_samples.append(((snap1.cpu_ns - snap0.cpu_ns) / 1_000.0) / total_ops_per_block)
        if snap0.instructions is not None and snap1.instructions is not None:
            instr_samples.append((snap1.instructions - snap0.instructions) / total_ops_per_block)

    return {
        "ops_per_sec": round(statistics.median(ops_samples), 1),
        "us_per_op": round(statistics.median(us_samples), 2),
        "cpu_us_per_op": round(statistics.median(cpu_samples), 2),
        "instr_per_op": round(statistics.median(instr_samples)) if instr_samples else None,
        "iters": per_block * blocks,
        "rows_per_iter": rows_per_iter,
        "elapsed_s": round(total_elapsed, 4),
    }


async def _run_model(
    adapter: OrmOpsAdapter,
    dsn: str,
    schema: str,
    model: str,
    *,
    quick: bool,
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    scale = 0.25 if quick else 1.0
    n_single = max(20, int(200 * scale))
    n_batch_iters = max(2, int(6 * scale))
    n_bulk_iters = max(2, int(6 * scale))
    n_filter_lg = max(5, int(25 * scale))
    n_filter_sm = max(15, int(80 * scale))
    n_get = max(40, int(300 * scale))
    n_upd = max(25, int(180 * scale))
    n_del = max(25, int(180 * scale))

    # A: Insert single (rows/s)
    reset_and_seed(dsn, schema, model, 0)
    seq = 0

    async def op_a() -> None:
        nonlocal seq
        seq += 1
        pk = await adapter.op_a_insert_single(model, seq)
        assert pk > 0

    results["A_insert_single"] = await _bench_op(op_a, warmup=10, iters=n_single)

    # B: Insert batch inside 1 tx (rows/s)
    reset_and_seed(dsn, schema, model, 0)

    async def op_b() -> None:
        nonlocal seq
        seqs = list(range(seq + 1, seq + 1 + BATCH_SIZE))
        seq += BATCH_SIZE
        n = await adapter.op_b_insert_batch(model, seqs)
        assert n == BATCH_SIZE

    results["B_insert_batch"] = await _bench_op(
        op_b, warmup=1, iters=n_batch_iters, rows_per_iter=BATCH_SIZE
    )

    # C: Insert bulk (rows/s)
    reset_and_seed(dsn, schema, model, 0)

    async def op_c() -> None:
        nonlocal seq
        seqs = list(range(seq + 1, seq + 1 + BULK_SIZE))
        seq += BULK_SIZE
        n = await adapter.op_c_insert_bulk(model, seqs)
        assert n == BULK_SIZE

    results["C_insert_bulk"] = await _bench_op(
        op_c, warmup=1, iters=n_bulk_iters, rows_per_iter=BULK_SIZE
    )

    # Seed 2,000 deterministic rows for read & update ops (200 rows match FILTER_LEVEL)
    pks = reset_and_seed(dsn, schema, model, SEED_ROWS)
    expected_match = SEED_ROWS // 10

    # D: Filter large (200 ORM instances)
    async def op_d() -> None:
        n = await adapter.op_d_filter_large(model, FILTER_LEVEL)
        assert n == expected_match, f"expected {expected_match}, got {n}"

    results["D_filter_large"] = await _bench_op(op_d, warmup=3, iters=n_filter_lg)

    # E: Filter small (LIMIT 20 OFFSET 10)
    async def op_e() -> None:
        n = await adapter.op_e_filter_small(model, FILTER_LEVEL)
        assert n == 20, f"expected 20, got {n}"

    results["E_filter_small"] = await _bench_op(op_e, warmup=5, iters=n_filter_sm)

    # F: Get by PK
    get_idx = 0

    async def op_f() -> None:
        nonlocal get_idx
        pk = pks[get_idx % len(pks)]
        get_idx += 1
        got = await adapter.op_f_get_pk(model, pk)
        assert got == pk

    results["F_get_pk"] = await _bench_op(op_f, warmup=15, iters=n_get)

    # G: Filter dicts (200 dicts)
    async def op_g() -> None:
        n = await adapter.op_g_filter_dicts(model, FILTER_LEVEL)
        assert n == expected_match

    results["G_filter_dicts"] = await _bench_op(op_g, warmup=3, iters=n_filter_lg)

    # H: Filter tuples (200 tuples)
    async def op_h() -> None:
        n = await adapter.op_h_filter_tuples(model, FILTER_LEVEL)
        assert n == expected_match

    results["H_filter_tuples"] = await _bench_op(op_h, warmup=3, iters=n_filter_lg)

    # I: Update whole row by PK
    upd_idx = 0

    async def op_i() -> None:
        nonlocal upd_idx
        pk = pks[upd_idx % len(pks)]
        upd_idx += 1
        await adapter.op_i_update_whole(model, pk, upd_idx + 10_000)

    results["I_update_whole"] = await _bench_op(op_i, warmup=10, iters=n_upd)

    # J: Update partial (single column) by PK
    part_idx = 0

    async def op_j() -> None:
        nonlocal part_idx
        pk = pks[part_idx % len(pks)]
        part_idx += 1
        await adapter.op_j_update_partial(model, pk, part_idx + 20_000)

    results["J_update_partial"] = await _bench_op(op_j, warmup=10, iters=n_upd)

    # K: Delete by PK (freshly seeded so every delete hits a live row)
    del_pks = reset_and_seed(dsn, schema, model, n_del + 30)
    # Delete non-root rows first (from the tail) so self-FK parent stays valid.
    del_iter = iter(reversed(del_pks))

    async def op_k() -> None:
        pk = next(del_iter)
        await adapter.op_k_delete(model, pk)

    results["K_delete"] = await _bench_op(op_k, warmup=10, iters=n_del)

    vals = [results[op]["ops_per_sec"] for op in OP_ORDER]
    gmean = math.exp(sum(math.log(max(v, 1e-9)) for v in vals) / len(vals))
    return {"ops": results, "geomean_ops_per_sec": round(gmean, 1)}


async def _main(args: argparse.Namespace) -> None:
    adapter = _load_contender(args.contender)
    schema = f"ormb_{args.contender}"
    setup_schema(args.dsn, schema)
    await adapter.connect(args.dsn, schema)
    try:
        models_out: dict[str, Any] = {}
        all_ops_vals: list[float] = []
        for model in MODEL_ORDER:
            res = await _run_model(adapter, args.dsn, schema, model, quick=args.quick)
            models_out[model] = res
            all_ops_vals.extend(res["ops"][op]["ops_per_sec"] for op in OP_ORDER)
        overall_gmean = math.exp(
            sum(math.log(max(v, 1e-9)) for v in all_ops_vals) / len(all_ops_vals)
        )
    finally:
        await adapter.close()

    payload = {
        "name": adapter.name,
        "label": adapter.label,
        "driver": adapter.driver,
        "version": adapter.version(),
        "overall_geomean_ops_per_sec": round(overall_gmean, 1),
        "models": models_out,
    }
    Path(args.out).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Single-contender A-K x 3-model worker.")
    parser.add_argument("--contender", required=True)
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    asyncio.run(_main(args))


if __name__ == "__main__":
    main()
