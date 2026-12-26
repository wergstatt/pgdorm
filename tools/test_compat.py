from _compat import frozendict
from compat import (
    AcceptedBreaks,
    break_allowed,
    normalize_example_name,
    should_enforce_compat,
    unused_api_waivers,
    unused_example_waivers,
)
from release import Version


def test_accepted_breaks_defaults() -> None:
    empty = AcceptedBreaks()
    assert empty.api == frozendict()
    assert empty.examples == frozendict()


def test_compat_gates_activate_at_1_0() -> None:
    assert not should_enforce_compat(Version.parse("0.129.0"))
    assert not should_enforce_compat(Version.parse("0.99.9"))
    assert should_enforce_compat(Version.parse("1.0.0a1"))
    assert should_enforce_compat(Version.parse("1.0.0"))
    assert should_enforce_compat(Version.parse("2.1.0"))


def test_breaks_need_a_minor_bump_before_1_0() -> None:
    assert not break_allowed(Version.parse("0.4.0"), Version.parse("0.4.0a1"))
    assert not break_allowed(Version.parse("0.4.1"), Version.parse("0.4.0"))
    assert break_allowed(Version.parse("0.6.0"), Version.parse("0.4.0a1"))


def test_breaks_need_a_major_bump_from_1_0() -> None:
    assert not break_allowed(Version.parse("1.5.0"), Version.parse("1.4.0"))
    assert break_allowed(Version.parse("2.0.0"), Version.parse("1.4.0"))


def test_normalize_example_name_strips_legacy_loc_prefix() -> None:
    assert normalize_example_name("101_hello_dorm.py") == "hello_dorm.py"
    assert normalize_example_name("085_mig_internship.py") == "mig_internship.py"
    assert normalize_example_name("hello_dorm.py") == "hello_dorm.py"
    assert normalize_example_name("_seed.py") == "_seed.py"


def test_unused_api_waivers_detects_stale_entries() -> None:
    accepted = frozendict(
        {
            "Foo: Public object was removed": "removed",
            "Bar: Public object was removed": "stale",
        }
    )
    raw = ["python/pgdorm/__init__.py:1: Foo: Public object was removed"]
    assert unused_api_waivers(accepted, raw) == ["Bar: Public object was removed"]
    assert unused_api_waivers(frozendict({"Foo: Public object was removed": "ok"}), raw) == []


def test_unused_example_waivers_detects_missing_slugs() -> None:
    accepted = frozendict(
        {
            "mig_internship.py": "active",
            "hall_of_shame.py": "deleted",
        }
    )
    exported = {"085_mig_internship.py", "101_hello_dorm.py"}
    assert unused_example_waivers(accepted, exported) == ["hall_of_shame.py"]
    assert unused_example_waivers(frozendict({"mig_internship.py": "active"}), exported) == []
