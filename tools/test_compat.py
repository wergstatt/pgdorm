from compat import AcceptedBreaks, break_allowed, normalize_example_name
from release import Version


def test_accepted_breaks_defaults() -> None:
    empty = AcceptedBreaks()
    assert empty.api == frozendict()
    assert empty.examples == frozendict()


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
