"""Tests for scripts/ci/expect_passed.py, which requires named scenarios to pass."""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts" / "ci"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from expect_passed import main  # noqa: E402

_REPORT = """<testsuites><testsuite>
<testcase classname="g" name="test_push_rstudio[chromium]@workbench_git_ops"/>
<testcase classname="g" name="test_push_vscode[chromium]@git_ops"><skipped message="x"/></testcase>
<testcase classname="g" name="test_push_positron[chromium]@git_ops">
<failure message="boom"/></testcase>
<testcase classname="g" name="test_push_errored[chromium]"><error message="setup"/></testcase>
<testcase classname="g" name="test_clone_rstudio[chromium]@workbench_git_ops"/>
<testcase classname="g" name="test_push_rstudio_extra[chromium]"/>
<testcase classname="g" name="test_dup[chromium]"/>
<testcase classname="h" name="test_dup[chromium]"/>
<testcase classname="g" name="test_bare"/>
<testcase classname="g" name="test_other[a::test_never_collected]@x"/>
<testcase classname="g" name="test_twice[chromium]"><failure message="boom"/></testcase>
<testcase classname="g" name="test_twice[chromium]"/>
</testsuite></testsuites>"""


def _run(tmp_path, capsys, *names):
    report = tmp_path / "r.xml"
    report.write_text(_REPORT, encoding="utf-8")
    code = main([str(report), *names])
    return code, capsys.readouterr().out


def test_a_name_matches_the_parametrized_test_id(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "test_push_rstudio", "test_clone_rstudio")
    assert code == 0
    assert "All 2 checks passed" in out


def test_a_skip_fails(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "test_push_vscode")
    assert code == 1
    assert "skipped" in out


def test_a_failure_or_error_fails(tmp_path, capsys):
    assert _run(tmp_path, capsys, "test_push_positron")[0] == 1
    assert _run(tmp_path, capsys, "test_push_errored")[0] == 1


def test_a_name_that_matches_nothing_fails(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "test_push_nowhere")
    assert code == 1
    assert "no test case matched" in out


def test_usage_error_without_names(tmp_path, capsys):
    report = tmp_path / "r.xml"
    report.write_text(_REPORT, encoding="utf-8")
    assert main([str(report)]) == 2


def test_a_longer_name_is_not_a_match(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "test_push_rstudio")
    assert code == 0
    assert "test_push_rstudio_extra" not in out
    assert _run(tmp_path, capsys, "test_push_rstud")[0] == 1


def test_several_matches_fail(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "test_dup")
    assert code == 1
    assert "matched 2 test cases" in out


def test_a_bare_name_matches(tmp_path, capsys):
    assert _run(tmp_path, capsys, "test_bare")[0] == 0


def test_two_entries_with_the_same_class_and_name_are_both_counted(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "test_twice")
    assert code == 1
    assert "matched 2 test cases" in out


def test_a_name_inside_a_parameter_id_does_not_satisfy_the_gate(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, "test_never_collected")
    assert code == 1
    assert "no test case matched" in out
