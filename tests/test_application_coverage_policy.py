"""A release metric counts owner source, not the tests measuring it."""
from configparser import ConfigParser
from pathlib import Path


def test_owner_coverage_keeps_the_floor_and_only_omits_test_sources():
    configuration = ConfigParser()
    root = Path(__file__).resolve().parents[1]
    assert configuration.read(root / ".coveragerc"), "explicit source-only coverage policy required"
    assert configuration.getfloat("report", "fail_under") == 40
    omissions = configuration.get("run", "omit").split()
    assert omissions == ["*/tests/*"], "application kernel/migrations must not be excluded from the gate"
