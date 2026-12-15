"""Unit tests for actionable ImportError hints when optional `[testing]` extras are absent."""

import sys

import pytest

from pgdorm.testing import make_syrupy_extension, postgres_container

pytestmark = pytest.mark.unit


def test_postgres_container_raises_actionable_import_error_without_testcontainers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "testcontainers.community.postgres", None)
    with pytest.raises(ImportError, match=r'uv add --dev "pgdorm\[testing\]"'):
        postgres_container()


def test_syrupy_extension_raises_actionable_import_error_without_syrupy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "syrupy.extensions.amber", None)
    with pytest.raises(ImportError, match=r'uv add --dev "pgdorm\[testing\]"'):
        make_syrupy_extension()
