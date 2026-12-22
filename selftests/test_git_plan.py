"""The single-command Git push plan: its shell text runs for real and its output parses."""

from __future__ import annotations

import base64
import os
import subprocess
import sys

import pytest

from vip_tests.workbench import git_plan


def _line(*entries: str) -> str:
    """A result line whose tails are given as plain text and encoded the way the plan does."""
    encoded = []
    for entry in entries:
        name, code, tail = entry.split(":", 2)
        encoded.append(f"{name}:{code}:{base64.b64encode(tail.encode()).decode()}")
    return "@@VIP:" + ";;".join(encoded) + ";;@@END"


def test_parse_reads_the_one_result_line_amid_other_output():
    out = "noise\n" + _line("config:0:", "push:1:remote:\xa0denied|more")
    assert git_plan.parse_stages(out) == {"config": (0, ""), "push": (1, "remote:\xa0denied|more")}


def test_parse_survives_a_console_wrapping_the_line_and_dropped_noise_around_it():
    line = _line("config:0:", "branch:0:", "ls-remote:0:abc_refs/heads/vip-1")
    wrapped = "echo\n" + line[:12] + "\n" + line[12:30] + "\r\n" + line[30:] + "\nVIP_DONE_x:0"
    assert git_plan.parse_stages(wrapped)["ls-remote"] == (0, "abc_refs/heads/vip-1")


def test_parse_uses_the_last_result_line_and_ignores_an_unterminated_one():
    out = _line("config:1:old") + "\n" + _line("config:0:new")
    assert git_plan.parse_stages(out) == {"config": (0, "new")}
    assert git_plan.parse_stages("@@VIP:config:0:") == {}
    assert git_plan.parse_stages("nothing here") == {}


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
    assert "result line was missing" in git_plan.first_failure({})


def test_the_clone_stage_is_required_only_when_the_plan_has_one():
    results = dict.fromkeys(git_plan.STAGES, (0, ""))
    del results["clone"]
    assert git_plan.first_failure(results) is None
    assert "'clone' did not report" in git_plan.first_failure(results, with_clone=True)


def test_a_failed_delete_does_not_fail_the_scenario():
    results = dict.fromkeys(git_plan.STAGES, (0, ""))
    results["delete"] = (1, "denied")
    assert git_plan.first_failure(results) is None


def test_plan_is_one_line_with_stages_in_order():
    plan = git_plan.build_push_plan("/tmp/w/r", "vip-1", "https://x:t@h/r.git", 7)
    assert "\n" not in plan
    positions = [plan.index(f'res="${{res}}{n}:') for n in git_plan.STAGES if n != "clone"]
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

    def test_the_clone_stage_runs_first_and_a_failing_clone_stops_the_rest(self, tmp_path):
        remote, _ = self._repo(tmp_path)
        target = tmp_path / "fresh"
        ok = git_plan.build_push_plan(
            str(target / "remote"),
            "vip-1",
            str(remote),
            1,
            clone_command=f"mkdir -p {target} && cd {target} && git clone -q {remote}",
        )
        done = self._run(ok)
        assert done["clone"][0] == 0
        assert git_plan.first_failure(done, with_clone=True) is None
        bad = git_plan.build_push_plan(
            str(tmp_path / "x"), "vip-1", str(remote), 1, clone_command="false"
        )
        failed = self._run(bad)
        assert git_plan.first_failure(failed, with_clone=True).startswith("stage 'clone'")
        assert set(failed) == {"clone"}


@pytest.mark.skipif(sys.platform == "win32", reason="runs the plan in a POSIX shell")
class TestStageOutput:
    URL = "https://git.example.com/vip/r.git"

    def _output(self, clone_command: str, token: str = "") -> str:
        plan = git_plan.build_push_plan(
            "/nonexistent", "vip-1", self.URL, 1, token=token, clone_command=clone_command
        )
        env = {k: v for k, v in os.environ.items() if k != "VIP_GIT_TOKEN"}
        done = subprocess.run(
            ["bash", "-c", f"( {plan} )"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            env=env,
        )
        return done.stdout

    def test_the_token_is_masked_before_the_output_is_encoded(self):
        token = "tok*.[x]&1"
        out = self._output('echo "a $VIP_GIT_TOKEN b $VIP_GIT_TOKEN"; false', token)
        assert git_plan.parse_stages(out)["clone"] == (1, "a *** b ***")

    def test_a_result_line_cut_short_holds_no_encoded_token(self):
        token = "s3cret-token-value"
        out = self._output('echo "$VIP_GIT_TOKEN"; false', token)
        encoded = out.split("clone:1:", 1)[1].split(";;", 1)[0]
        for end in range(4, len(encoded) + 1, 4):
            assert "s3c" not in base64.b64decode(encoded[:end]).decode("utf-8")

    def test_a_long_line_is_cut_so_every_stage_fits_in_one_editor_line(self):
        out = self._output("for i in 1 2 3; do printf '%05000d\\n' 0; done; false")
        code, tail = git_plan.parse_stages(out)["clone"]
        assert code == 1
        assert [len(line) for line in tail.split(" | ")] == [git_plan._TAIL_LINE_BYTES] * 3
        stage = out.split(git_plan.MARKER, 1)[1].split(";;", 1)[0]
        assert len(git_plan.STAGES) * (len(stage) + 8) < 10_000


def test_git_output_that_looks_like_the_markers_round_trips():
    nasty = "a;;b\n@@VIP:push:0:x\n@@END\ntail"
    out = _line(f"config:0:{nasty}", "push:1:fatal: no")
    parsed = git_plan.parse_stages(out)
    assert parsed["config"][1] == "a;;b | @@VIP:push:0:x | @@END | tail"
    assert parsed["push"] == (1, "fatal: no")


def test_the_token_is_exported_once_and_never_put_in_a_git_command_line():
    plan = git_plan.build_push_plan(
        "/tmp/w/r", "vip-1", "https://h/vip/r.git", 7, token="tok-123", clone_command="true"
    )
    assert plan.count("tok-123") == 1
    assert plan.startswith("export VIP_GIT_TOKEN=tok-123;")
    assert "x-token-auth:" not in plan.split("; ", 1)[1].replace("username=x-token-auth", "")
    assert "--exit-code" in plan


@pytest.mark.skipif(sys.platform == "win32", reason="runs the plan in a POSIX shell")
def test_ls_remote_fails_when_the_branch_is_absent_from_the_remote(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    out = subprocess.run(
        ["bash", "-c", "git ls-remote --exit-code " + str(remote) + " refs/heads/nope"],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert out.returncode == 2


def _ask_git_for_credentials(host: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "credential", "fill"],
        input=f"protocol=https\nhost={host}\n\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        env=env,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="runs git credential helpers through sh")
class TestCredentialHelperScope:
    def _env(self, extra: dict | None = None) -> dict:
        import os

        base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG")}
        base.update(
            {"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "HOME": "/nonexistent"}
        )
        base.update(extra or {})
        return base

    def test_the_token_goes_to_the_configured_origin_and_to_no_other_host(self):
        env = self._env(git_plan.credential_env("https://git.example.com:3000/vip/r.git", "tok-9"))
        ok = _ask_git_for_credentials("git.example.com:3000", env)
        assert "password=tok-9" in ok.stdout
        assert "username=x-token-auth" in ok.stdout
        other = _ask_git_for_credentials("lfs.example.org", env)
        assert "tok-9" not in other.stdout
        assert other.returncode != 0
        same_host_other_port = _ask_git_for_credentials("git.example.com:4000", env)
        assert "tok-9" not in same_host_other_port.stdout

    def test_the_session_s_own_git_config_entries_are_kept(self):
        session = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.proxy",
            "GIT_CONFIG_VALUE_0": "http://proxy.example.com:3128",
        }
        env = self._env(session)
        merged = {**session, **git_plan.credential_env("https://h/r.git", "t", environ=session)}
        assert merged["GIT_CONFIG_COUNT"] == "3"
        assert merged["GIT_CONFIG_KEY_0"] == "http.proxy"
        assert merged["GIT_CONFIG_KEY_1"] == "credential.https://h.helper"
        env.update(merged)
        shown = subprocess.run(
            ["git", "config", "--get", "http.proxy"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            env=env,
        )
        assert shown.stdout.strip() == "http://proxy.example.com:3128"

    def test_the_shell_setup_appends_to_existing_entries_too(self, tmp_path):
        script = (
            "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.proxy "
            "GIT_CONFIG_VALUE_0=http://p.example.com:1; "
            + git_plan.credential_setup("https://git.example.com:3000/x.git", "tok-7")
            + '; echo "$GIT_CONFIG_COUNT $GIT_CONFIG_KEY_0 $GIT_CONFIG_KEY_1 $VIP_GIT_TOKEN"'
        )
        done = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        assert done.stdout.split() == [
            "3",
            "http.proxy",
            "credential.https://git.example.com:3000.helper",
            "tok-7",
        ]


@pytest.mark.skipif(sys.platform == "win32", reason="runs the plan in bash")
def test_a_failed_remote_check_still_reports_and_deletes_under_set_e(tmp_path):
    remote, work = TestPlanInARealShell._repo(tmp_path)
    plan = git_plan.build_push_plan(str(work), "vip-1", str(remote), 42)
    # A git whose ls-remote fails; every other command is the real one.
    shim = 'git() { case "$1" in ls-remote) return 2 ;; *) command git "$@" ;; esac; }; '
    results = TestPlanInARealShell._run("set -e; " + shim + plan)
    assert results["push"][0] == 0
    assert results["ls-remote"][0] == 2
    assert results["delete"][0] == 0


def test_the_delete_problem_names_a_failed_or_missing_delete():
    assert git_plan.delete_problem({"delete": (0, "")}) is None
    assert "did not report" in str(git_plan.delete_problem({"push": (0, "")}))
    assert "status 1: denied" in str(git_plan.delete_problem({"delete": (1, "denied")}))


def test_an_ipv6_remote_gets_the_credential_helper():
    url = "https://[2001:db8::1]:3000/vip/repo.git"
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.update(git_plan.credential_env(url, "tok6", env))
    assert "credential.https://[2001:db8::1]:3000.helper" in env.values()
    assert "password=tok6" in _ask_git_for_credentials("[2001:db8::1]:3000", env).stdout
    assert "tok6" not in _ask_git_for_credentials("[2001:db8::2]:3000", env).stdout
