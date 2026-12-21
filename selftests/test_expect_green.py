"""Tests for scripts/ci/expect_green.py, the real-pass checker in the TLS smoke job."""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts" / "ci"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from expect_green import main  # noqa: E402

_REPORT = """<testsuites><testsuite>
<testcase classname="t" name="test_ok[Connect]"/>
<testcase classname="t" name="test_skipped[Connect]"><skipped message="unproven"/></testcase>
<testcase classname="t" name="test_red[Connect]"><failure message="boom"/></testcase>
</testsuite></testsuites>"""


def _run(tmp_path, capsys, *names):
    report = tmp_path / "green.xml"
    report.write_text(_REPORT, encoding="utf-8")
    code = main([str(report), *names])
    return code, capsys.readouterr().out


def test_a_pass_is_accepted(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "test_ok[Connect]")
    assert code == 0
    assert "All 1 checks passed" in out


def test_a_skip_is_rejected(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "test_skipped[Connect]")
    assert code == 1
    assert "skipped, expected a pass" in out


def test_a_failure_is_rejected(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "test_red[Connect]")
    assert code == 1
    assert "red, expected a pass" in out


def test_a_name_that_matches_nothing_is_rejected(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "test_absent")
    assert code == 1
    assert "no test case matched" in out


def test_missing_arguments_print_usage(tmp_path, capsys):
    assert main([str(tmp_path / "x.xml")]) == 2
