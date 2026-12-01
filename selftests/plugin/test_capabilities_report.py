"""End to end for #626: @proves tags become markers and reach results.json."""

from __future__ import annotations

import json

import pytest

_TOML = '[general]\ndeployment_name = "Selftest"\n[connect]\nurl = "https://example.com"\n'

_OUTLINE = """Feature: Reachability
  Scenario Outline: <product> answers
    Given the product <product>

    @proves_connect_reachable
    Examples:
      | product |
      | Connect |
"""

_STEPS = """
from pytest_bdd import given, parsers, scenarios

scenarios("reach.feature")

@given(parsers.parse("the product {product}"))
def product(product):
    assert product == "Connect"
"""


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["serial", "xdist"])
def test_examples_tag_reaches_results_json(selftest_pytester, workers):
    """Examples-level tags skip pytest-bdd's tag hook, so this is the path that must work."""
    selftest_pytester.makefile(".toml", vip=_TOML)
    selftest_pytester.makefile(".feature", reach=_OUTLINE)
    selftest_pytester.makepyfile(test_reach=_STEPS)
    report = selftest_pytester.path / "results.json"
    result = selftest_pytester.runpytest(
        "--vip-config=vip.toml", f"--vip-report={report}", "--strict-markers", *workers
    )
    result.assert_outcomes(passed=1)
    caps = {
        c["id"]: c["status"] for c in json.loads(report.read_text(encoding="utf-8"))["capabilities"]
    }
    assert caps == {
        "connect.reachable": "verified",
        "connect.login": "not_checked",
        "connect.api_key": "not_checked",
    }


_SETUP_FAILS = """
import pytest

@pytest.fixture
def broken():
    raise RuntimeError("fixture setup failed")

@pytest.mark.proves_connect_login
def test_login(broken):
    pass
"""


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["serial", "xdist"])
def test_failed_setup_is_unproven_not_unchecked(selftest_pytester, workers):
    """A tagged check whose fixture errored was attempted, so it must not read as deselected."""
    selftest_pytester.makefile(".toml", vip=_TOML)
    selftest_pytester.makepyfile(test_setup=_SETUP_FAILS)
    report = selftest_pytester.path / "results.json"
    result = selftest_pytester.runpytest(
        "--vip-config=vip.toml", f"--vip-report={report}", *workers
    )
    result.assert_outcomes(errors=1)
    data = json.loads(report.read_text(encoding="utf-8"))
    caps = {c["id"]: c["status"] for c in data["capabilities"]}
    assert caps["connect.login"] == "unproven"
    assert [r["outcome"] for r in data["results"]] == ["failed"]


_FAIL_FAST = """
import pytest

def test_first():
    assert False

@pytest.mark.proves_connect_login
def test_login():
    pass
"""


# One xdist worker keeps the order fixed while still sending the selection back
# through workeroutput; with two, the tagged check can run before -x stops the run.
@pytest.mark.parametrize("workers", [["-n0"], ["-n", "1"]], ids=["serial", "xdist"])
def test_selected_check_cut_off_by_fail_fast_is_unproven(selftest_pytester, workers):
    """-x stops the run before the tagged check starts; it was selected, so not 'not checked'."""
    selftest_pytester.makefile(".toml", vip=_TOML)
    selftest_pytester.makepyfile(test_ff=_FAIL_FAST)
    report = selftest_pytester.path / "results.json"
    selftest_pytester.runpytest("--vip-config=vip.toml", f"--vip-report={report}", "-x", *workers)
    caps = {
        c["id"]: c["status"] for c in json.loads(report.read_text(encoding="utf-8"))["capabilities"]
    }
    assert caps["connect.login"] == "unproven"
    assert caps["connect.api_key"] == "not_checked"
