"""positron_shell_run: the R-console launch of a shell command, run in a real R when present."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from unittest.mock import MagicMock

import pytest

from vip_tests.workbench import exec as exec_mod
from vip_tests.workbench import git_plan

_RSCRIPT = shutil.which("Rscript")


def _run_r(expr: str) -> None:
    assert _RSCRIPT is not None
    subprocess.run(
        [_RSCRIPT, "-e", expr],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _wait_for(path, needle, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists() and needle in path.read_text(encoding="utf-8"):
            return path.read_text(encoding="utf-8")
        time.sleep(0.1)
    raise AssertionError(f"{needle!r} never appeared in {path}")


def test_launch_expression_survives_a_command_with_quotes_dollars_and_backslashes():
    expr = exec_mod._r_launch_expr('echo "it\'s $((1+1)) \\\\n" > /tmp/x')
    assert 'Sys.chmod(f, "0600")' in expr
    assert 'system2("bash", shQuote(f), wait = FALSE' in expr
    assert "\n" not in expr
    # The command is in the script file, not in the argument list of the bash process.
    assert "echo" not in expr.split("system2(")[1]


def test_launch_expression_widens_the_raw_string_delimiter_when_the_command_contains_it():
    cmd = 'echo ")-----"'
    expr = exec_mod._r_launch_expr(cmd)
    assert 'r"------(' in expr


@pytest.mark.skipif(
    _RSCRIPT is None or sys.platform == "win32",
    reason="needs Rscript and a POSIX bash to run the launched command",
)
class TestWithRealR:
    def test_a_quoted_command_runs_in_bash_in_the_background(self, tmp_path):
        out = tmp_path / "out.txt"
        cmd = f'( echo "it\'s $((1+1)) \\\\n" ) > {out} 2>&1; echo DONE >> {out}'
        _run_r(exec_mod._r_launch_expr(cmd))
        text = _wait_for(out, "DONE")
        assert "it's 2" in text

    def test_the_command_never_appears_in_the_bash_argument_list(self, tmp_path):
        out = tmp_path / "argv.txt"
        secret = "s3cr3t-token-value"
        cmd = f"export T={secret}; ps -o args= -p $$ > {out}; echo DONE >> {out}"
        _run_r(exec_mod._r_launch_expr(cmd))
        text = _wait_for(out, "DONE")
        assert secret not in text

    def test_the_whole_git_plan_runs_from_r_and_reports_one_result_line(self, tmp_path):
        remote = tmp_path / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        work = tmp_path / "work"
        subprocess.run(
            ["git", "clone", "-q", str(remote), str(work)], check=True, capture_output=True
        )
        (work / "seed.txt").write_text("x", encoding="utf-8")
        ident = ["-c", "user.email=a@b", "-c", "user.name=n"]
        subprocess.run(["git", "-C", str(work), "add", "."], check=True)
        subprocess.run(["git", "-C", str(work), *ident, "commit", "-q", "-m", "s"], check=True)
        subprocess.run(["git", "-C", str(work), "push", "-q", "origin", "HEAD"], check=True)
        plan = git_plan.build_push_plan(str(work), "vip-1", str(remote), 7)
        out = tmp_path / "capture.txt"
        shell_cmd = f'( {plan} ) > {out} 2>&1; echo "VIP_DONE_x:$?" >> {out}'
        _run_r(exec_mod._r_launch_expr(shell_cmd))
        text = _wait_for(out, "VIP_DONE_x")
        results = git_plan.parse_stages(text)
        assert git_plan.first_failure(results) is None
        assert "refs/heads/vip-1" in results["ls-remote"][1]


class TestPositronShellRun:
    def _patch(self, monkeypatch, contents):
        monkeypatch.setattr(exec_mod.uuid, "uuid4", type("U", (), {"hex": "deadbeef"}))
        monkeypatch.setattr(exec_mod.time, "sleep", lambda s: None)
        monkeypatch.setattr(exec_mod, "_positron_console_language", lambda page, timeout: "r")
        launched = []
        monkeypatch.setattr(
            exec_mod, "positron_eval_r", lambda page, expr, timeout=0: launched.append(expr)
        )
        answers = iter(contents)

        def read_file(page, path, timeout=0, lang="r"):
            value = next(answers)
            if isinstance(value, Exception):
                raise value
            return value

        monkeypatch.setattr(exec_mod, "read_file", read_file)
        return launched

    def test_launches_through_the_r_console_and_returns_the_captured_output(self, monkeypatch):
        launched = self._patch(
            monkeypatch,
            [exec_mod.ExecError("no file yet"), "hello\nVIP_DONE_deadbeef:0"],
        )
        out = exec_mod.positron_shell_run(MagicMock(), "echo hello", timeout=5_000)
        assert out == "hello"
        assert len(launched) == 1
        assert "system2" in launched[0]
        assert "VIP_DONE_deadbeef" in launched[0]
        assert ">| /tmp/vip_done_deadbeef.txt" in launched[0]

    def test_a_non_zero_exit_raises_with_the_output(self, monkeypatch):
        self._patch(monkeypatch, ["boom\nVIP_DONE_deadbeef:3"])
        with pytest.raises(exec_mod.ExecError, match="exited with status 3: boom"):
            exec_mod.positron_shell_run(MagicMock(), "false", timeout=5_000)

    def test_a_missing_done_marker_times_out_with_diagnostics(self, monkeypatch):
        import itertools

        self._patch(monkeypatch, itertools.repeat(exec_mod.ExecError("x")))
        with pytest.raises(exec_mod.ExecError, match="timed out"):
            exec_mod.positron_shell_run(MagicMock(), "sleep 9", timeout=1)

    def test_a_python_console_launches_the_command_through_python(self, monkeypatch):
        self._patch(monkeypatch, ["hi\nVIP_DONE_deadbeef:0"])
        monkeypatch.setattr(exec_mod, "_positron_console_language", lambda page, timeout: "python")
        py = []
        monkeypatch.setattr(
            exec_mod, "positron_eval_python", lambda page, expr, timeout=0: py.append(expr)
        )
        exec_mod.positron_shell_run(MagicMock(), "echo hi", timeout=5_000)
        assert len(py) == 1
        assert "tempfile.mkstemp" in py[0]
        assert "subprocess.Popen(['bash', p]" in py[0]


@pytest.mark.skipif(sys.platform == "win32", reason="runs the launched command in a POSIX bash")
def test_the_python_launch_expression_runs_the_command_and_removes_its_script(tmp_path):
    out = tmp_path / "out.txt"
    expr = exec_mod._python_launch_expr(f"echo 'it works' > {out}")
    subprocess.run(
        [sys.executable, "-c", expr],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert "it works" in _wait_for(out, "it works")
