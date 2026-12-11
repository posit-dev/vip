"""Tests for the in-session Workbench R and Python version probes."""

from __future__ import annotations

from vip_tests.workbench.runtime_probe import (
    PYTHON_VERSIONS_R_EXPR,
    R_VERSIONS_R_EXPR,
    found_versions,
    missing_versions,
)

_OUTPUT = "Python 3.13.9;Python 3.12.11;Python 3.12.11"


def test_found_versions_are_distinct_and_sorted():
    assert found_versions(_OUTPUT) == ["3.12.11", "3.13.9"]


def test_every_expected_version_present():
    assert missing_versions(["3.12.11", "3.13.9"], _OUTPUT) == []


def test_a_missing_version_is_reported():
    assert missing_versions(["3.11.4", "3.12.11"], _OUTPUT) == ["3.11.4"]


def test_a_partial_version_does_not_match():
    """Exact, like the Connect check: 3.12 is not 3.12.11."""
    assert missing_versions(["3.12"], _OUTPUT) == ["3.12"]


def test_no_interpreters_means_everything_is_missing():
    assert missing_versions(["3.12.11"], "") == ["3.12.11"]


def test_the_probe_is_one_console_line():
    """rstudio_eval types the expression as a single line."""
    assert "\n" not in PYTHON_VERSIONS_R_EXPR
    assert "/opt/python/*/bin/python3" in PYTHON_VERSIONS_R_EXPR


_R_OUTPUT = (
    'R version 4.5.2 (2025-10-31) -- "Not Part in a Rumble";'
    'R version 4.4.3 (2025-02-28) -- "Trophy Case"'
)


def test_r_versions_are_found():
    assert found_versions(_R_OUTPUT, "r") == ["4.4.3", "4.5.2"]


def test_every_declared_r_version_must_be_present_in_full():
    """The old check compared only the major version, so 4.99.0 passed on any R 4."""
    assert missing_versions(["4.5.2", "4.99.0"], _R_OUTPUT, "r") == ["4.99.0"]


def test_the_r_probe_is_one_console_line():
    assert "\n" not in R_VERSIONS_R_EXPR
    assert "/opt/R/*/bin/R" in R_VERSIONS_R_EXPR


def test_a_prerelease_does_not_stand_in_for_the_release():
    output = "Python 3.14.0rc1;Python 3.13.9"
    assert missing_versions(["3.14.0"], output) == ["3.14.0"]
    assert missing_versions(["3.14.0rc1"], output) == []
