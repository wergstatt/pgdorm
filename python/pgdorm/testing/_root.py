"""Internal bridge to the root `pgdorm` facade bound once by `pgdorm.testing.__init__`."""

from types import ModuleType
from typing import Any  # typing-boundary: dynamic root facade proxy

_ROOT: ModuleType | None = None


def bind_root(mod: ModuleType) -> None:
    """Bind the root `pgdorm` module (called once from `pgdorm.testing.__init__`)."""
    global _ROOT  # noqa: PLW0603 — single-assignment module facade binding
    _ROOT = mod


class _RootProxy:
    """Attribute proxy forwarding runtime lookups to the bound root `pgdorm` module."""

    def __getattr__(self, name: str) -> Any:  # typing-boundary: dynamic root facade proxy
        if _ROOT is None:
            raise RuntimeError(
                "pgdorm.testing._root was accessed before pgdorm.testing initialized"
            )
        return getattr(_ROOT, name)


pgd: Any = _RootProxy()  # typing-boundary: dynamic root facade proxy

__all__ = ["bind_root", "pgd"]
