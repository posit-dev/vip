"""The single-command Git push plan: its shell text runs for real and its output parses."""

from __future__ import annotations

import subprocess
import sys

import pytest

from vip_tests.workbench import git_plan


def test_parse_reads_one_line_per_stage_and_normalizes_non_breaking_spaces():
    out = "noise\n@@VIP:config:0:\n@@VIP:push:1:remote:\xa0denied|more\n@@VIP:bad:x:y\n"
    assert git_plan.parse_stages(out) == {"config": (0, ""), "push": (1, "remote: denied|more")}


def test_first_failure_reports_the_stage_exit_code_and_tail():
    results = dict.fromkeys(git_plan.REQUIRED_STAGES, (0, ""))
    assert git_plan.first_failure(results) is None
    results["commit"] = (1, "nothing to commit")
    assert (
        git_plan.first_failure(results) == "stage 'commit' exited with status 1: nothing to commit"
    )


def test_first_failure_reports_a_stage_that_never_reported():
    results = {"config": (0, ""), "branch": (0, "")}
    assert "'file' did not report" in git_plan.first_failure(results)


def test_a_failed_delete_does_not_fail_the_scenario():
    results = dict.fromkeys(git_plan.STAGES, (0, ""))
    results["delete"] = (1, "denied")
    assert git_plan.first_failure(results) is None


def test_plan_is_one_line_with_stages_in_order():
    plan = git_plan.build_push_plan("/tmp/w/r", "vip-1", "https://x:t@h/r.git", 7)
    assert "\n" not in plan
    positions = [plan.index(f"{git_plan.MARKER}{n}:") for n in git_plan.STAGES]
    assert positions == sorted(positions)


@pytest.mark.skipif(sys.platform == "win32", reason="runs the plan in a POSIX shell")
class TestPlanInARealShell:
    @staticmethod
    def _run(plan: str) -> dict[str, tuple[int, str]]:
        done = subprocess.run(
            ["bash", "-c", f"( {plan} )"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        return git_plan.parse_stages(done.stdout)

    @staticmethod
    def _repo(tmp_path):
        remote = tmp_path / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        work = tmp_path / "work"
        subprocess.run(
            ["git", "clone", "-q", str(remote), str(work)], check=True, capture_output=True
        )
        (work / "seed.txt").write_text("x", encoding="utf-8")
        env = ["-c", "user.email=a@b", "-c", "user.name=n"]
        subprocess.run(["git", "-C", str(work), "add", "."], check=True)
        subprocess.run(["git", "-C", str(work), *env, "commit", "-q", "-m", "seed"], check=True)
        subprocess.run(["git", "-C", str(work), "push", "-q", "origin", "HEAD"], check=True)
        return remote, work

    def test_every_stage_passes_and_ls_remote_sees_the_branch(self, tmp_path):
        remote, work = self._repo(tmp_path)
        plan = git_plan.build_push_plan(str(work), "vip-1", str(remote), 42)
        results = self._run(plan)
        assert git_plan.first_failure(results) is None
        assert results["delete"][0] == 0
        assert "refs/heads/vip-1" in results["ls-remote"][1]
        listed = subprocess.run(
            ["git", "ls-remote", str(remote), "refs/heads/vip-1"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        assert listed.stdout == ""

    def test_a_failing_push_stops_later_stages_and_skips_the_delete(self, tmp_path):
        _, work = self._repo(tmp_path)
        plan = git_plan.build_push_plan(str(work), "vip-1", str(tmp_path / "missing.git"), 42)
        results = self._run(plan)
        assert results["commit"][0] == 0
        assert results["push"][0] != 0
        assert "ls-remote" not in results
        assert "delete" not in results
        assert git_plan.first_failure(results).startswith("stage 'push' exited with status")
