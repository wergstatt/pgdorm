"""Helpers for inline SQL fixtures in brownfield migration tests."""

import textwrap


def clean_sql(sql: str) -> str:
    """Dedent and strip a multi-line inline SQL fixture string."""
    return textwrap.dedent(sql).strip()
