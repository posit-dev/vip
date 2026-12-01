"""Tests for the in-session Workbench Python version probe."""

from __future__ import annotations

from vip_tests.workbench.python_probe import (
    PYTHON_VERSIONS_R_EXPR,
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
