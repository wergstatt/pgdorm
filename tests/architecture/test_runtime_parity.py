"""Architecture parity gates for runtime handles (`Pool`, `DualPool`, `Scoped*`, `Pipeline`)."""

import importlib
import inspect
from typing import get_args, get_overloads

import pytest

from pgdorm import runtime as pg_runtime
from pgdorm._compat import frozendict
from pgdorm.runtime import (
    DualPool,
    Pipeline,
    Pool,
    ReadPipeline,
    ReadPool,
    ReadTransaction,
    ScopedPool,
    ScopedReadPool,
    Transaction,
)

pytestmark = pytest.mark.architecture

_POOL_ONLY = frozenset({"pool_mode"})
_DUAL_ONLY = frozenset({"direct", "tx"})
# Ergonomic hybrid exceptions carrying option dataclasses alongside core flags.
_KWARG_CAP_OVERRIDES: frozendict[str, int] = frozendict({"lock": 4, "retry_transaction": 4})

_CORE_VERBS = (
    "all",
    "one",
    "one_or_none",
    "scalar",
    "scalar_or_none",
    "scalars",
    "json",
    "json_one",
    "json_one_or_none",
    "execute",
    "insert",
    "insert_many",
    "update",
    "update_versioned",
    "delete",
    "delete_versioned",
    "copy_in",
    "get",
    "exists",
    "explain",
    "transaction",
    "read_transaction",
    "retry_transaction",
    "stage",
    "lock",
    "pipeline",
    "notify",
    "stream",
    "trace",
)


def _public_attr_names(cls: type[object]) -> set[str]:
    return {name for name in dir(cls) if not name.startswith("_")}


def _param_spec(
    cls: type[object], method_name: str, *, omit_params: frozenset[str] = frozenset()
) -> list[tuple[str, inspect._ParameterKind, object]]:
    sig = inspect.signature(getattr(cls, method_name))
    return [
        (p.name, p.kind, p.default) for p in sig.parameters.values() if p.name not in omit_params
    ]


def _assert_method_parity(
    left: type[object],
    right: type[object],
    methods: tuple[str, ...],
    *,
    omit_left: dict[str, frozenset[str]] | None = None,
) -> None:
    missing = inspect.signature(ReadPool.exists).parameters["value"].default
    omits = omit_left or {}
    for name in methods:
        lp = _param_spec(left, name, omit_params=omits.get(name, frozenset()))
        rp = _param_spec(right, name)
        assert len(lp) == len(rp), f"{left.__name__}.{name} vs {right.__name__}.{name}: arity"
        for (ln, lk, ld), (rn, rk, rd) in zip(lp, rp, strict=True):
            assert (ln, lk) == (rn, rk), (
                f"{left.__name__}.{name} vs {right.__name__}.{name}: {(ln, lk)} != {(rn, rk)}"
            )
            if ld is missing or rd is missing:
                assert ld is rd, (
                    f"{left.__name__}.{name} vs {right.__name__}.{name}: "
                    f"distinct _MISSING sentinels on param {ln!r}"
                )
            else:
                assert ld == rd, (
                    f"{left.__name__}.{name} vs {right.__name__}.{name}: "
                    f"default mismatch on param {ln!r}: {ld!r} != {rd!r}"
                )


def test_pool_and_dual_pool_public_surface_and_signature_parity() -> None:
    pool_names = _public_attr_names(Pool)
    dual_names = _public_attr_names(DualPool)
    assert pool_names - dual_names == _POOL_ONLY
    assert dual_names - pool_names == _DUAL_ONLY

    shared_callables = tuple(
        sorted(
            name
            for name in pool_names & dual_names
            if callable(getattr(Pool, name)) and name != "connect"
        )
    )
    _assert_method_parity(Pool, DualPool, shared_callables)


def test_scoped_pool_and_pipeline_handle_parity() -> None:
    _assert_method_parity(
        ReadPool,
        ScopedReadPool,
        (
            "all",
            "one",
            "one_or_none",
            "scalar",
            "scalar_or_none",
            "scalars",
            "json",
            "json_one",
            "json_one_or_none",
            "get",
            "exists",
            "stream",
            "compile",
            "explain",
            "pipeline",
            "read_transaction",
        ),
        omit_left={"read_transaction": frozenset({"role"})},
    )
    _assert_method_parity(
        Pool,
        ScopedPool,
        (
            "execute",
            "insert",
            "insert_many",
            "update",
            "update_versioned",
            "delete",
            "delete_versioned",
            "copy_in",
            "notify",
            "read_only",
            "explain",
            "pipeline",
            "transaction",
            "retry_transaction",
        ),
        omit_left={
            "transaction": frozenset({"role"}),
            "retry_transaction": frozenset({"role"}),
        },
    )
    _assert_method_parity(
        Transaction,
        Pipeline,
        (
            "get",
            "exists",
            "scalar",
            "insert",
            "update",
            "delete",
            "stage",
            "lock",
            "notify",
            "advisory_xact_lock",
        ),
    )


def test_pk_shortcut_overloads_narrow_to_pg_key_value() -> None:
    pg_key_value = importlib.import_module("pgdorm.runtime._primitives").PgKeyValue
    targets: tuple[tuple[type[object], str, str], ...] = (
        (ReadPool, "get", "pk_value"),
        (ReadPool, "exists", "pk_value"),
        (Pool, "update", "target"),
        (Pool, "delete", "pk_value"),
        (ReadPipeline, "get", "pk_value"),
        (ReadPipeline, "exists", "pk_value"),
        (Pipeline, "update", "target"),
        (Pipeline, "delete", "pk_value"),
        (DualPool, "get", "pk_value"),
        (DualPool, "exists", "pk_value"),
        (DualPool, "update", "target"),
        (DualPool, "delete", "pk_value"),
    )
    for cls, method_name, param_name in targets:
        overloads = get_overloads(getattr(cls, method_name))
        assert overloads, f"expected @overload definitions on {cls.__name__}.{method_name}"
        pk_anns = [
            inspect.signature(ov).parameters[param_name].annotation
            for ov in overloads
            if param_name in inspect.signature(ov).parameters
        ]
        assert any(ann == pg_key_value or pg_key_value in get_args(ann) for ann in pk_anns), (
            f"{cls.__name__}.{method_name}({param_name}) must use PgKeyValue, got {pk_anns!r}"
        )


def test_core_runtime_verbs_cap_direct_kwargs_and_runtime_exports_versions() -> None:
    handles = (
        ReadPool,
        Pool,
        DualPool,
        ScopedReadPool,
        ScopedPool,
        ReadTransaction,
        Transaction,
        ReadPipeline,
        Pipeline,
    )
    for cls in handles:
        for name in _CORE_VERBS:
            fn = getattr(cls, name, None)
            if fn is None or not callable(fn):
                continue
            kw_params = [
                p
                for p in inspect.signature(fn).parameters.values()
                if p.kind is inspect.Parameter.KEYWORD_ONLY
            ]
            cap = _KWARG_CAP_OVERRIDES.get(name, 3)
            assert len(kw_params) <= cap, (
                f"{cls.__name__}.{name} has {len(kw_params)} keyword-only params "
                f"({[p.name for p in kw_params]}); use an option dataclass (cap <= {cap})"
            )

    assert "engine_version" in pg_runtime.__all__
    assert "min_postgres_version" in pg_runtime.__all__
    assert isinstance(pg_runtime.engine_version(), str)
    assert isinstance(pg_runtime.min_postgres_version(), int)
