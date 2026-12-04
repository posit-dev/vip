"""Tests for scripts/ci/expect_red.py, the #625 broken-deployment checker in the smoke lanes."""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts" / "ci"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from expect_red import main  # noqa: E402

_REPORT = """<testsuites><testsuite>
<testcase classname="t" name="test_reach[Connect]"><failure message="boom"/></testcase>
<testcase classname="t" name="test_reach[Workbench]"><error message="setup"/></testcase>
<testcase classname="t" name="test_login_api"><skipped message="unproven"/></testcase>
<testcase classname="t" name="test_login_ui"/>
<testcase classname="a" name="test_dup"/>
<testcase classname="b" name="test_dup"><failure message="boom"/></testcase>
<testcase classname="t" name="test_pam_bypass">
<failure message="AssertionError: signed in with a wrong password">trace</failure></testcase>
<testcase classname="t" name="test_pam_timeout">
<failure message="TimeoutError: page.click: Timeout 30000ms exceeded">
    raise AssertionError(f"signed {user!r} in with a wrong password")
E   TimeoutError: page.click: Timeout 30000ms exceeded</failure></testcase>
<testcase classname="t" name="test_pam_setup">
<failure message="Failed: requires VIP_TEST_PASSWORD"/></testcase>
</testsuite></testsuites>"""


def _run(tmp_path, capsys, *names):
    report = tmp_path / "red.xml"
    report.write_text(_REPORT, encoding="utf-8")
    flags = list(names[:2]) if names[:1] == ("--message",) else []
    code = main([*flags, str(report), *names[len(flags) :]])
    return code, capsys.readouterr().out


def test_failures_and_errors_count_as_red(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "test_reach[Connect]", "test_reach[Workbench]")
    assert code == 0
    assert "All 2 checks failed" in out


def test_a_pass_against_a_broken_deployment_fails(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "test_login_ui")
    assert code == 1
    assert "test_login_ui: passed against a broken deployment" in out


def test_a_skip_is_not_red(tmp_path, capsys):
    """A skip proves nothing either: the check did not notice the breakage."""
    code, out = _run(tmp_path, capsys, "test_login_api")
    assert code == 1
    assert "skipped against a broken deployment" in out


def test_a_name_that_matches_nothing_fails(tmp_path, capsys):
    """A renamed test must not turn this guard into a silent no-op."""
    code, out = _run(tmp_path, capsys, "test_renamed_away")
    assert code == 1
    assert "no test case matched" in out


def test_a_pass_is_not_hidden_by_a_later_case_with_the_same_name(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "test_dup")
    assert code == 1
    assert "a::test_dup: passed" in out


def test_every_match_must_be_red(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "test_reach", "test_login")
    assert code == 1
    assert "test_login_api" in out
    assert "test_login_ui" in out


def test_message_matches_the_failure_message(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "--message", "with a wrong password", "test_pam_bypass")
    assert code == 0, out


def test_a_failure_for_another_reason_is_not_red(tmp_path, capsys):
    """A probe that crashed before submitting anything did not notice the breakage."""
    code, out = _run(tmp_path, capsys, "--message", "with a wrong password", "test_pam_setup")
    assert code == 1
    assert "t::test_pam_setup: red for another reason against a broken deployment" in out


def test_text_only_in_the_traceback_is_not_red(tmp_path, capsys):
    """The source excerpt quotes the assertion even when a different exception fired."""
    code, out = _run(tmp_path, capsys, "--message", "with a wrong password", "test_pam_timeout")
    assert code == 1
    assert "t::test_pam_timeout: red for another reason" in out


def test_message_without_a_value_is_a_usage_error(capsys):
    assert main(["--message"]) == 2
