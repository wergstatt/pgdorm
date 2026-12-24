"""Shared abstract `TypeTable` fixtures for unit and typing tests."""

from enum import IntEnum

import pgdorm as pgd


# --- doc:good_abstract_type_table ---
def upper_code(member: IntEnum) -> str:
    return member.name.upper()


def kebab_code(member: IntEnum) -> str:
    return member.name.lower().replace("_", "-")


class AbstractSchemaTypeBase(pgd.TypeTable, schema="core", abstract=True):
    @property
    def display_label(self) -> str:
        return self.name.replace("_", " ").title()


class AbstractUpperTypeBase(AbstractSchemaTypeBase, code_fn=upper_code, abstract=True):
    pass


class AbstractBareTypeBase(pgd.TypeTable, abstract=True):
    pass


class InheritedLookupType(AbstractUpperTypeBase):
    FRONT_DESK = 1
    NIGHT_AUDIT = 2


# --- /doc:good_abstract_type_table ---


class OverriddenLookupType(AbstractUpperTypeBase, schema="ops", code_fn=kebab_code):
    LOW_PRIORITY = 1
    HIGH_PRIORITY = 2


class BareChildType(AbstractBareTypeBase, schema="desk"):
    STANDARD = 1
    EXPRESS = 2
