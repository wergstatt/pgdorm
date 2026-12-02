from compat import break_allowed
from release import Version


def test_breaks_need_a_minor_bump_before_1_0() -> None:
    assert not break_allowed(Version.parse("0.4.0"), Version.parse("0.4.0a1"))
    assert not break_allowed(Version.parse("0.4.1"), Version.parse("0.4.0"))
    assert break_allowed(Version.parse("0.6.0"), Version.parse("0.4.0a1"))


def test_breaks_need_a_major_bump_from_1_0() -> None:
    assert not break_allowed(Version.parse("1.5.0"), Version.parse("1.4.0"))
    assert break_allowed(Version.parse("2.0.0"), Version.parse("1.4.0"))
