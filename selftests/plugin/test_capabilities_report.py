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


_NA_ONLY = """
import pytest
from vip import attest

@pytest.mark.proves_connect_login
def test_login():
    attest.not_applicable("login page not offered here")
"""


def test_declared_capability_proved_by_nothing_fails_the_run(selftest_pytester):
    """The #602 case: the only check for a declared capability skipped as N/A."""
    selftest_pytester.makefile(".toml", vip=_TOML)
    selftest_pytester.makepyfile(test_na=_NA_ONLY)
    report = selftest_pytester.path / "results.json"
    result = selftest_pytester.runpytest("--vip-config=vip.toml", f"--vip-report={report}", "-n0")
    assert result.ret == 6
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["exit_status"] == 6
    assert {c["id"]: c["status"] for c in data["capabilities"]}["connect.login"] == "unproven"


def test_allow_unproven_lets_an_unproven_capability_pass(selftest_pytester):
    selftest_pytester.makefile(".toml", vip=_TOML)
    selftest_pytester.makepyfile(test_na=_NA_ONLY)
    result = selftest_pytester.runpytest("--vip-config=vip.toml", "-n0", "--vip-allow-unproven")
    assert result.ret == 0


def test_a_not_checked_capability_does_not_fail_the_run(selftest_pytester):
    """Deselected is not unproven: a partial run must stay green."""
    selftest_pytester.makefile(".toml", vip=_TOML)
    selftest_pytester.makepyfile(test_na=_NA_ONLY + "\n\ndef test_other():\n    pass\n")
    result = selftest_pytester.runpytest("--vip-config=vip.toml", "-n0", "-k", "test_other")
    assert result.ret == 0


def test_collect_only_is_not_unproven(selftest_pytester):
    """A dry run selects tagged checks without running them; that is not a failure."""
    selftest_pytester.makefile(".toml", vip=_TOML)
    selftest_pytester.makepyfile(test_na=_NA_ONLY)
    result = selftest_pytester.runpytest("--vip-config=vip.toml", "-n0", "--collect-only")
    assert result.ret == 0
