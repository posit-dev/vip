"""Selftests for the Workbench git-ops clone command construction and skip gates.

Covers ``_do_clone`` in ``vip_tests.workbench.test_git_ops``: verifies the
shell command it builds removes any pre-existing clone directory before
running ``git clone``, so repeat runs against long-lived QA VMs don't fail
with "destination path already exists". No live Workbench deployment or
Playwright browser required -- ``terminal_run`` is monkeypatched to capture
the command string instead of executing it.

Also covers the config/auth skip-gate wording (#483) and the Gherkin step
order guard (#479): every scenario in test_git_ops.feature must resolve the
Git config gate before attempting the (possibly flaky) login step, so a
read-only/config situation is reported deterministically instead of being
masked by a login bounce.
"""

from __future__ import annotations

import stat
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

import pytest

from vip.config import GitTestConfig, VIPConfig, WorkbenchConfig
from vip.gherkin import parse_feature_file
from vip_tests.workbench import git_plan as git_ops_plan
from vip_tests.workbench import test_git_ops as git_ops


@pytest.fixture(autouse=True)
def _snapshots_in_tmp(monkeypatch, tmp_path):
    """Keep the snapshots that failing steps save out of the working directory."""
    monkeypatch.setenv("VIP_DIAGNOSTICS_DIR", str(tmp_path / "snapshots"))


class _FakeGitCfg:
    def __init__(self, clone_url: str, token: str = ""):
        self.clone_url = clone_url
        self.token = token


def test_do_clone_removes_existing_dir_before_cloning(monkeypatch):
    captured: dict = {}

    def fake_terminal_run(page, cmd, timeout=30_000, *, readback_lang="r", tag=""):
        captured["cmd"] = cmd
        return ""

    monkeypatch.setattr(git_ops, "terminal_run", fake_terminal_run)
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw3")

    git_cfg = _FakeGitCfg("https://github.com/example/jumpstart_examples.git")
    git_session_ctx: dict = {}

    clone_dir = git_ops._do_clone(object(), git_session_ctx, git_cfg, readback_lang="r")

    assert clone_dir == "/tmp/vip_git_gw3/jumpstart_examples"
    assert git_session_ctx["clone_dir"] == clone_dir
    rm_index = captured["cmd"].find("rm -rf /tmp/vip_git_gw3/jumpstart_examples")
    clone_index = captured["cmd"].find("git clone")
    assert rm_index != -1, f"expected rm -rf of clone dir in command: {captured['cmd']!r}"
    assert rm_index < clone_index, "rm -rf must run before git clone"


def test_do_clone_gives_each_worker_its_own_directory(monkeypatch):
    # Parallel workers (often different users) must not delete or clone over each other's checkout.
    cmds: list[str] = []
    monkeypatch.setattr(
        git_ops,
        "terminal_run",
        lambda page, cmd, timeout=30_000, *, readback_lang="r", tag="": cmds.append(cmd),
    )
    git_cfg = _FakeGitCfg("https://github.com/example/repo.git")

    dirs = []
    for worker in ("gw0", "gw1"):
        monkeypatch.setenv("PYTEST_XDIST_WORKER", worker)
        dirs.append(git_ops._do_clone(object(), {}, git_cfg, readback_lang="r"))

    assert dirs == ["/tmp/vip_git_gw0/repo", "/tmp/vip_git_gw1/repo"]
    # The per-worker parent does not exist on a fresh server, so it is created before cd.
    assert cmds[0].index("mkdir -p /tmp/vip_git_gw0") < cmds[0].index("cd /tmp/vip_git_gw0")


def test_do_clone_uses_custom_workdir(monkeypatch):
    captured: dict = {}

    def fake_terminal_run(page, cmd, timeout=30_000, *, readback_lang="r", tag=""):
        captured["cmd"] = cmd
        return ""

    monkeypatch.setattr(git_ops, "terminal_run", fake_terminal_run)

    git_cfg = _FakeGitCfg("https://github.com/example/other-repo.git")
    clone_dir = git_ops._do_clone(
        object(), {}, git_cfg, readback_lang="python", workdir="/home/vip"
    )

    assert clone_dir == "/home/vip/other-repo"
    assert "rm -rf /home/vip/other-repo" in captured["cmd"]


@pytest.mark.skipif(sys.platform == "win32", reason="runs the clone command in bash")
@pytest.mark.parametrize("clone_makes_the_directory", [True, False])
def test_the_vscode_clone_command_checks_the_directory_itself(
    monkeypatch, tmp_path, clone_makes_the_directory
):
    cmds: list[str] = []
    monkeypatch.setattr(git_ops, "terminal_run", lambda page, cmd, **kw: cmds.append(cmd) or "")
    monkeypatch.setattr(
        git_ops, "file_exists", lambda *a, **kw: pytest.fail("ran a second terminal command")
    )
    ctx: dict = {"ide": "VS Code"}
    cfg = _FakeGitCfg("https://github.com/example/repo.git")
    git_ops._do_clone(object(), ctx, cfg, "python", workdir=str(tmp_path / "w"))
    git_ops.cloned_dir_exists(object(), ctx)
    assert len(cmds) == 1

    # A stand-in git that succeeds, with or without leaving the directory behind.
    fake_git = "git() { mkdir repo; }; " if clone_makes_the_directory else "git() { :; }; "
    result = subprocess.run(
        ["bash", "-c", fake_git + cmds[0]],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert (result.returncode == 0) is clone_makes_the_directory
    assert ("cloned directory is missing" in result.stdout) is not clone_makes_the_directory


@pytest.mark.parametrize("ide", ["RStudio", "Positron"])
@pytest.mark.parametrize("exists", [True, False])
def test_other_ides_check_the_cloned_directory_through_the_console(monkeypatch, ide, exists):
    cmds: list[str] = []
    monkeypatch.setattr(git_ops, "terminal_run", lambda page, cmd, **kw: cmds.append(cmd) or "")
    monkeypatch.setattr(git_ops, "file_exists", lambda page, path, *, lang: exists)
    ctx: dict = {"ide": ide}
    cfg = _FakeGitCfg("https://github.com/example/repo.git")
    git_ops._do_clone(object(), ctx, cfg, "r", workdir="/tmp/w")
    assert "test -d" not in cmds[0]
    if exists:
        git_ops.cloned_dir_exists(object(), ctx)
    else:
        with pytest.raises(AssertionError, match="does not exist on the server"):
            git_ops.cloned_dir_exists(object(), ctx)


def _clone_prefix(monkeypatch, workdir: Path) -> str:
    """The clone command up to the clone itself, so a real shell can run its directory guard."""
    captured: dict = {}

    def fake_terminal_run(page, cmd, timeout=30_000, *, readback_lang="r", tag=""):
        captured["cmd"] = cmd
        return ""

    monkeypatch.setattr(git_ops, "terminal_run", fake_terminal_run)
    git_cfg = _FakeGitCfg("https://github.com/example/repo.git")
    git_ops._do_clone(object(), {}, git_cfg, "r", workdir=str(workdir))  # type: ignore[arg-type]
    return captured["cmd"].split(" && cd ", 1)[0]


def test_branch_and_commit_only_plan_and_push_runs_one_terminal_command(monkeypatch):
    calls: list[tuple[str, int]] = []

    def fake_terminal_run(page, cmd, timeout=30_000, *, readback_lang="r", tag=""):
        calls.append((cmd, timeout))
        return "@@VIP:" + "".join(f"{n}:0:ok;;" for n in git_ops_plan.STAGES) + "@@END"

    monkeypatch.setattr(git_ops, "terminal_run", fake_terminal_run)
    ctx = {"clone_dir": "/tmp/vip_git_gw0/repo"}
    cfg = _FakeGitCfg("https://git.example.com/vip/repo.git", "tok")
    state: dict = {"pending": []}

    branch = git_ops._do_branch_commit(object(), ctx, cfg, "python")
    assert calls == []
    assert ctx["branch"] == branch

    git_ops._do_push(object(), ctx, cfg, "python", state)
    assert len(calls) == 1
    assert calls[0][1] == git_ops._TIMEOUT_GIT_PLAN
    assert state["pending"] == [("https://git.example.com/vip/repo.git", "tok", branch)]

    git_ops._delete_remote_branch(object(), ctx, cfg, "python", state)
    assert len(calls) == 1
    assert state["pending"] == []


class TestGitPaneScenarioCleanup:
    def test_the_clone_reads_the_token_from_the_environment_before_the_helper_exists(
        self, monkeypatch
    ):
        commands: list[str] = []

        def fake_terminal_run(page, cmd, timeout=30_000, *, readback_lang="r", tag=""):
            commands.append(cmd)
            raise git_ops.ExecError("stop")

        monkeypatch.setattr(git_ops, "terminal_run", fake_terminal_run)
        cfg = _FakeGitCfg("https://git.example.com/vip/repo.git", "tok")
        ctx = {
            "clone_dir": "/tmp/vip_git_gw0/repo",
            "clone_command": "git clone https://git.example.com/vip/repo.git",
        }
        with pytest.raises(git_ops.ExecError):
            git_ops.tracked_branch_rstudio(object(), ctx, cfg, {"pending": []}, None)
        cmd = commands[0]
        assert cmd.index("export VIP_GIT_TOKEN=tok") < cmd.index("git clone")
        assert cmd.index("credential.https://git.example.com.helper") < cmd.index("git clone")
        assert cmd.index("git clone") < cmd.index(".git/vip-git-token")
        assert "x-token-auth:tok@" not in cmd
        assert ctx["credential_clone"] == "/tmp/vip_git_gw0/repo"

    def test_the_finalizer_removes_the_token_file_a_failed_scenario_left(self, monkeypatch):
        calls: list[str] = []
        monkeypatch.setattr(git_ops, "terminal_run", lambda page, cmd, **k: calls.append(cmd) or "")
        ctx = {"credential_clone": "/tmp/vip_git_gw0/repo", "credential_url": "https://h/r.git"}
        git_ops._remove_pane_credentials(object(), ctx)
        assert "rm -f /tmp/vip_git_gw0/repo/.git/vip-git-token" in calls[0]
        assert "credential_clone" not in ctx

    def test_the_finalizer_does_nothing_after_a_clean_delete(self, monkeypatch):
        calls: list[str] = []
        monkeypatch.setattr(git_ops, "terminal_run", lambda page, cmd, **k: calls.append(cmd) or "")
        ctx = {
            "clone_dir": "/tmp/vip_git_gw0/repo",
            "branch": "vip-1",
            "credential_clone": "/x",
            "credential_url": "https://h/r.git",
        }
        state = {"pending": [("https://h/r.git", "tok", "vip-1")]}
        git_ops._delete_remote_branch(
            object(), ctx, _FakeGitCfg("https://h/r.git", "tok"), "r", state
        )
        calls.clear()
        git_ops._remove_pane_credentials(object(), ctx)
        assert calls == []

    def test_the_finalizer_tolerates_a_dead_session(self, monkeypatch):
        def dead(page, cmd, **k):
            raise RuntimeError("page closed")

        monkeypatch.setattr(git_ops, "terminal_run", dead)
        git_ops._remove_pane_credentials(
            object(),
            {"credential_clone": "/tmp/vip_git_gw0/repo", "credential_url": "https://h/r.git"},
        )

    def _ctx(self):
        return {
            "clone_dir": "/tmp/vip_git_gw0/repo",
            "branch": "vip-1",
            "credential_url": "https://h/r.git",
        }

    def test_tracked_branch_registers_the_branch_before_pushing(self, monkeypatch):
        state: dict = {"pending": []}
        seen: list = []
        commands: list[str] = []

        def fake_terminal_run(page, cmd, timeout=30_000, *, readback_lang="r", tag=""):
            seen.append(list(state["pending"]))
            commands.append(cmd)
            raise git_ops.ExecError("push failed")

        monkeypatch.setattr(git_ops, "terminal_run", fake_terminal_run)
        cfg = _FakeGitCfg("https://git.example.com/vip/repo.git", "tok")
        ctx = {"clone_dir": "/tmp/vip_git_gw0/repo"}
        with pytest.raises(git_ops.ExecError):
            git_ops.tracked_branch_rstudio(object(), ctx, cfg, state, None)
        assert len(seen[0]) == 1
        assert seen[0][0][2] == ctx["branch"]
        assert state["pending"] == seen[0]
        assert "set-url" not in commands[0]
        assert "x-token-auth:tok@" not in commands[0]
        assert "credential.https://git.example.com.helper" in commands[0]

    def test_delete_step_removes_the_helper_and_token_file(self, monkeypatch):
        calls: list[str] = []
        monkeypatch.setattr(git_ops, "terminal_run", lambda page, cmd, **k: calls.append(cmd) or "")
        state = {"pending": [("https://h/r.git", "tok", "vip-1")]}
        git_ops._delete_remote_branch(
            object(), self._ctx(), _FakeGitCfg("https://h/r.git", "tok"), "r", state
        )
        assert "config --unset-all credential.https://h.helper" in calls[0]
        assert "rm -f /tmp/vip_git_gw0/repo/.git/vip-git-token" in calls[0]
        assert calls[0].rstrip().endswith("exit $rc")

    def test_delete_step_deletes_in_session_and_clears_pending_on_success(self, monkeypatch):
        calls: list[str] = []
        monkeypatch.setattr(git_ops, "terminal_run", lambda page, cmd, **k: calls.append(cmd) or "")
        ctx = self._ctx()
        state = {"pending": [("https://h/r.git", "tok", "vip-1")]}
        git_ops._delete_remote_branch(
            object(), ctx, _FakeGitCfg("https://h/r.git", "tok"), "r", state
        )
        assert len(calls) == 1
        assert "git push origin --delete vip-1" in calls[0]
        assert state["pending"] == []

    def test_delete_step_keeps_the_branch_registered_when_deletion_fails(self, monkeypatch):
        def failing(page, cmd, **k):
            raise git_ops.ExecError("denied")

        monkeypatch.setattr(git_ops, "terminal_run", failing)
        monkeypatch.setattr(git_ops, "save_terminal_diagnostics", lambda *a, **k: None)
        state = {"pending": [("https://h/r.git", "tok", "vip-1")]}
        with pytest.raises(AssertionError, match=r"was not deleted.*denied"):
            git_ops._delete_remote_branch(
                object(), self._ctx(), _FakeGitCfg("https://h/r.git", "tok"), "r", state
            )
        assert state["pending"] == [("https://h/r.git", "tok", "vip-1")]


def test_a_failed_stage_names_the_stage_and_hides_the_token(monkeypatch):
    out = "@@VIP:config:0:;;branch:0:;;file:0:;;commit:0:;;"
    out += "push:128:fatal: https://x-token-auth:sekret@h/r.git denied;;@@END"
    monkeypatch.setattr(git_ops, "terminal_run", lambda *a, **k: out)
    monkeypatch.setattr(git_ops, "save_terminal_diagnostics", lambda *a, **k: None)
    ctx = {"clone_dir": "/tmp/x/repo", "branch": "vip-1", "stamp": 1}
    cfg = _FakeGitCfg("https://h/r.git", "sekret")
    with pytest.raises(AssertionError) as exc:
        git_ops._do_push(object(), ctx, cfg, "r", {"pending": []})
    assert "stage 'push' exited with status 128" in str(exc.value)
    assert "sekret" not in str(exc.value)


@pytest.mark.skipif(sys.platform == "win32", reason="runs the clone command in a POSIX shell")
class TestCloneDirGuard:
    """Another user can pre-create the predictable per-worker path; rm -rf must not follow it."""

    def test_refuses_a_symlinked_workdir(self, monkeypatch, tmp_path):
        victim = tmp_path / "home"
        (victim / "repo").mkdir(parents=True)
        (victim / "repo" / "keep.txt").write_text("user data", encoding="utf-8")
        workdir = tmp_path / "vip_git_gw0"
        workdir.symlink_to(victim)

        result = subprocess.run(["sh", "-c", _clone_prefix(monkeypatch, workdir)], check=False)

        assert result.returncode != 0
        assert (victim / "repo" / "keep.txt").read_text(encoding="utf-8") == "user data"

    def test_clears_the_previous_clone_in_its_own_workdir(self, monkeypatch, tmp_path):
        workdir = tmp_path / "vip_git_gw0"
        (workdir / "repo").mkdir(parents=True)

        result = subprocess.run(["sh", "-c", _clone_prefix(monkeypatch, workdir)], check=False)

        assert result.returncode == 0
        assert not (workdir / "repo").exists()
        assert stat.S_IMODE(workdir.stat().st_mode) == 0o700


# ---------------------------------------------------------------------------
# #479 -- Gherkin step order guard
# ---------------------------------------------------------------------------


def _git_ops_feature_path() -> Path:
    spec = find_spec("vip_tests")
    assert spec
    assert spec.submodule_search_locations
    return Path(spec.submodule_search_locations[0]) / "workbench" / "test_git_ops.feature"


class TestFeatureStepOrder:
    """The Git config gate must resolve before the (possibly flaky) login step.

    Otherwise a read-only/config situation is masked by a non-deterministic
    login bounce, surfacing a misleading auth error instead of the real
    config/read-only reason (#479).
    """

    def test_config_gate_precedes_login_in_every_scenario(self):
        parsed = parse_feature_file(_git_ops_feature_path())
        assert parsed["scenarios"], "expected scenarios in test_git_ops.feature"
        for scenario in parsed["scenarios"]:
            steps = scenario["steps"]
            config_idx = next(
                i for i, s in enumerate(steps) if "the Git test config is available" in s
            )
            login_idx = next(
                i for i, s in enumerate(steps) if "Workbench is accessible and I am logged in" in s
            )
            assert config_idx < login_idx, (
                f"scenario {scenario['title']!r}: 'the Git test config is available' "
                f"must precede 'Workbench is accessible and I am logged in', "
                f"got steps: {steps}"
            )

    def test_push_scenarios_check_pushing_before_login(self):
        parsed = parse_feature_file(_git_ops_feature_path())
        push_scenarios = [s for s in parsed["scenarios"] if "push" in s["title"].lower()]
        assert push_scenarios, "expected at least one push scenario"
        for scenario in push_scenarios:
            steps = scenario["steps"]
            pushing_idx = next(
                i for i, s in enumerate(steps) if "the Git test config supports pushing" in s
            )
            login_idx = next(
                i for i, s in enumerate(steps) if "Workbench is accessible and I am logged in" in s
            )
            assert pushing_idx < login_idx, (
                f"scenario {scenario['title']!r}: 'the Git test config supports pushing' "
                f"must precede 'Workbench is accessible and I am logged in', "
                f"got steps: {steps}"
            )


# ---------------------------------------------------------------------------
# #483 -- skip-message wording
# ---------------------------------------------------------------------------


def _make_vip_config(git_test: GitTestConfig | None) -> VIPConfig:
    wc = WorkbenchConfig(url="https://workbench.example.com", git_test=git_test)
    return VIPConfig(workbench=wc)


class TestGitConfigAvailableSkipMessages:
    def test_none_config_message_explains_public_vs_token(self):
        """Defensive fallback: git_test is None only via direct construction."""
        cfg = _make_vip_config(None)
        with pytest.raises(pytest.skip.Exception) as exc_info:
            git_ops.git_config_available(cfg)
        msg = exc_info.value.msg
        assert "auth_method='none'" in msg
        assert "no token required" in msg
        assert "VIP_GIT_TOKEN" in msg

    def test_empty_clone_url_message_explains_public_vs_token(self):
        cfg = _make_vip_config(GitTestConfig(clone_url="", auth_method="none"))
        with pytest.raises(pytest.skip.Exception) as exc_info:
            git_ops.git_config_available(cfg)
        msg = exc_info.value.msg
        assert "auth_method='none'" in msg
        assert "no token" in msg

    def test_valid_none_config_does_not_skip(self):
        cfg = _make_vip_config(
            GitTestConfig(
                clone_url="https://github.com/posit-dev/posit-cli.git", auth_method="none"
            )
        )
        result = git_ops.git_config_available(cfg)
        assert result is cfg.workbench.git_test

    @pytest.mark.parametrize("scheme", ["https", "http"])
    @pytest.mark.parametrize("userinfo", ["user:sekret", "sekret"])
    def test_credentials_in_the_clone_url_are_rejected_without_printing_them(
        self, scheme, userinfo
    ):
        cfg = _make_vip_config(
            GitTestConfig(clone_url=f"{scheme}://{userinfo}@h.example/r.git", auth_method="none")
        )
        with pytest.raises(pytest.skip.Exception) as exc_info:
            git_ops.git_config_available(cfg)
        assert "VIP_GIT_TOKEN" in exc_info.value.msg
        assert "sekret" not in exc_info.value.msg


class TestGitConfigSupportsPushingSkipMessage:
    def test_anonymous_auth_skip_message(self):
        git_cfg = GitTestConfig(clone_url="https://github.com/org/repo.git", auth_method="none")
        with pytest.raises(pytest.skip.Exception) as exc_info:
            git_ops.git_config_supports_pushing(git_cfg, {})
        msg = exc_info.value.msg
        assert "auth_method='none' is anonymous (read-only)" in msg
        assert "auth_method='https-token'" in msg
        assert "VIP_GIT_TOKEN" in msg

    def test_https_token_auth_does_not_skip(self):
        git_cfg = GitTestConfig(
            clone_url="https://github.com/org/repo.git", auth_method="https-token", token="tok"
        )
        # Should not raise/skip.
        git_ops.git_config_supports_pushing(git_cfg, {})


def test_the_positron_push_runs_through_the_r_console_and_other_ides_use_the_terminal(monkeypatch):
    seen: list[str] = []
    out = "@@VIP:" + "".join(f"{n}:0:ok;;" for n in git_ops_plan.STAGES) + "@@END"

    monkeypatch.setattr(
        git_ops, "terminal_run", lambda page, cmd, **kw: seen.append("terminal") or out
    )
    monkeypatch.setattr(
        git_ops, "positron_shell_run", lambda page, cmd, **kw: seen.append("r-console") or out
    )
    cfg = _FakeGitCfg("https://git.example.com/vip/repo.git", "tok")
    for ide in ("Positron", "RStudio", "VS Code"):
        ctx = {"clone_dir": "/tmp/x/repo", "branch": "vip-1", "stamp": 1, "ide": ide}
        git_ops._do_push(object(), ctx, cfg, "r", {"pending": []})
    assert seen == ["r-console", "terminal", "terminal"]


def test_git_terminal_re_raises_only_the_redacted_message(monkeypatch):
    def boom(page, cmd, **kwargs):
        raise git_ops.ExecError(
            f"command {cmd!r} exited with status 128: https://x-token-auth:sekret@h/r.git"
        )

    monkeypatch.setattr(git_ops, "terminal_run", boom)
    monkeypatch.setattr(git_ops, "save_terminal_diagnostics", lambda *a, **k: None)
    with pytest.raises(git_ops.ExecError) as exc:
        git_ops._git_terminal(object(), "clone", "git clone https://x-token-auth:sekret@h/r.git")
    assert "sekret" not in str(exc.value)
    assert exc.value.__cause__ is None


def test_a_failed_delete_stage_fails_the_final_step_and_keeps_the_branch_queued():
    ctx = {
        "branch": "vip-1",
        "stages": {"delete": (1, "denied for https://x-token-auth:tok@h/r.git")},
    }
    state = {"pending": [("https://h/r.git", "tok", "vip-1")]}
    with pytest.raises(AssertionError) as exc:
        git_ops._delete_remote_branch(object(), ctx, _FakeGitCfg("https://h/r.git"), "r", state)
    assert "not deleted" in str(exc.value)
    assert "tok@" not in str(exc.value)
    assert state["pending"] == [("https://h/r.git", "tok", "vip-1")]


def test_a_missing_delete_stage_fails_the_final_step():
    with pytest.raises(AssertionError, match="did not report"):
        git_ops._delete_remote_branch(
            object(),
            {"branch": "vip-1", "stages": {}},
            _FakeGitCfg("https://h/r.git"),
            "r",
            {"pending": []},
        )


def test_the_clone_only_command_uses_a_clean_url_and_the_credential_helper(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(
        git_ops, "terminal_run", lambda page, cmd, **kw: captured.setdefault("cmd", cmd) and ""
    )
    cfg = _FakeGitCfg("https://git.example.com:3000/vip/repo.git", "tok-clone")
    git_ops._do_clone(object(), {}, cfg, "r", workdir="/tmp/w")
    cmd = captured["cmd"]
    assert "git clone https://git.example.com:3000/vip/repo.git" in cmd
    assert "x-token-auth:tok-clone@" not in cmd
    assert cmd.count("tok-clone") == 1
    assert "export VIP_GIT_TOKEN=tok-clone" in cmd


def test_an_anonymous_clone_sets_up_no_credentials(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(
        git_ops, "terminal_run", lambda page, cmd, **kw: captured.setdefault("cmd", cmd) and ""
    )
    cfg = _FakeGitCfg("https://github.com/example/repo.git")
    git_ops._do_clone(object(), {}, cfg, "r", workdir="/tmp/w")
    assert "VIP_GIT_TOKEN" not in captured["cmd"]


@pytest.mark.skipif(sys.platform == "win32", reason="uses a local path as the Git remote")
def test_the_leftover_branch_is_deleted_from_outside_any_checkout(monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    remote, work, elsewhere = tmp_path / "r.git", tmp_path / "work", tmp_path / "elsewhere"
    elsewhere.mkdir()
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    for args in (
        ["init", "-q", "--bare", str(remote)],
        ["init", "-q", str(work)],
        ["-C", str(work), *identity, "commit", "-q", "--allow-empty", "-m", "x"],
        ["-C", str(work), "push", "-q", str(remote), "HEAD:refs/heads/vip-1"],
    ):
        subprocess.run(["git", *args], check=True)
    monkeypatch.chdir(elsewhere)
    monkeypatch.setattr(git_ops, "credential_env", lambda url, token: {})
    warnings: list[str] = []
    monkeypatch.setattr(git_ops, "warn", warnings.append)

    git_ops._delete_leftover_branch(str(remote), "tok", "vip-1")

    refs = subprocess.run(
        ["git", "ls-remote", str(remote)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    assert warnings == []
    assert refs.stdout == ""


def test_a_failed_push_stage_saves_a_snapshot(monkeypatch):
    out = "@@VIP:clone:0:;;config:0:;;branch:0:;;file:0:;;commit:0:;;push:128:;;@@END"
    saved: list[tuple] = []
    monkeypatch.setattr(git_ops, "terminal_run", lambda *a, **k: out)
    monkeypatch.setattr(
        git_ops,
        "save_terminal_diagnostics",
        lambda page, label, cmd, error, *, authenticated, token: saved.append(
            (label, authenticated)
        ),
    )
    ctx = {"clone_dir": "/tmp/x/repo", "branch": "vip-1", "stamp": 1}
    with pytest.raises(AssertionError, match="push"):
        git_ops._do_push(object(), ctx, _FakeGitCfg("https://h/r.git", "tok"), "r", {"pending": []})
    assert saved == [("push-stage", True)]


class TestSaveWorkspacePreference:
    def _patch(self, monkeypatch, events, pane=None):
        def fake_eval(page, expr, timeout=30_000):
            events.append(expr)
            return "ask" if "readRStudioPreference" in expr else ""

        monkeypatch.setattr(git_ops, "rstudio_eval", fake_eval)
        monkeypatch.setattr(
            git_ops,
            "wait_for_git_pane",
            pane or (lambda page, timeout: events.append("pane")),
        )

    def test_opening_the_project_restores_the_users_preference(self, monkeypatch):
        events: list[str] = []
        self._patch(monkeypatch, events)
        ctx = {"clone_dir": "/tmp/x/repo"}
        git_ops.open_clone_as_project(object(), ctx, _FakeGitCfg("https://h/r.git", "tok"))
        assert "readRStudioPreference" in events[0]
        assert "'never'" in events[1]
        assert events[2] == "pane"
        assert "'save_workspace', 'ask'" in events[3]
        assert "save_workspace" not in ctx

    def test_a_failed_switch_leaves_the_preference_for_the_finalizer(self, monkeypatch, tmp_path):
        def no_pane(page, timeout):
            raise AssertionError("no pane")

        monkeypatch.chdir(tmp_path)
        events: list[str] = []
        self._patch(monkeypatch, events, no_pane)
        ctx = {"clone_dir": "/tmp/x/repo"}
        with pytest.raises(AssertionError, match="no pane"):
            git_ops.open_clone_as_project(object(), ctx, _FakeGitCfg("https://h/r.git", "tok"))
        assert ctx["save_workspace"] == "ask"
        git_ops._restore_save_workspace(object(), ctx)
        assert "'save_workspace', 'ask'" in events[-1]
        assert "save_workspace" not in ctx


def test_a_failed_pane_setup_command_hides_the_token(monkeypatch):
    def failing(page, cmd, **kwargs):
        raise git_ops.ExecError(f"command {cmd!r} exited with status 128")

    monkeypatch.setattr(git_ops, "terminal_run", failing)
    monkeypatch.setattr(git_ops, "save_terminal_diagnostics", lambda *a, **k: None)
    cfg = _FakeGitCfg("https://h.example/r.git", "sekret123")
    ctx = {"clone_dir": "/tmp/x/repo", "clone_command": "git clone https://h.example/r.git"}
    with pytest.raises(git_ops.ExecError) as exc:
        git_ops.tracked_branch_rstudio(object(), ctx, cfg, {"pending": []}, None)
    assert "status 128" in str(exc.value)
    assert "sekret123" not in str(exc.value)


@pytest.mark.parametrize("delete", ["delete:1:ZGVuaWVk;;", ""])
def test_a_failed_or_missing_delete_saves_a_snapshot_without_failing_the_push(monkeypatch, delete):
    stages = "".join(f"{n}:0:;;" for n in git_ops_plan.REQUIRED_STAGES)
    monkeypatch.setattr(git_ops, "terminal_run", lambda *a, **k: f"@@VIP:{stages}{delete}@@END")
    saved: list[str] = []
    monkeypatch.setattr(
        git_ops, "save_terminal_diagnostics", lambda page, label, *a, **k: saved.append(label)
    )
    ctx = {"clone_dir": "/tmp/w/repo", "branch": "vip-1", "stamp": 1}
    cfg = _FakeGitCfg("https://git.example.com/vip/repo.git", "tok-x")
    state: dict = {"pending": []}
    git_ops._do_push(object(), ctx, cfg, "r", state)
    assert saved == ["push-delete"]
    with pytest.raises(AssertionError, match="was not deleted"):
        git_ops._delete_remote_branch(object(), ctx, cfg, "r", state)
    assert len(state["pending"]) == 1


def test_a_bad_git_config_count_does_not_break_the_leftover_cleanup(monkeypatch):
    warnings: list[str] = []
    monkeypatch.setenv("GIT_CONFIG_COUNT", "not-a-number")
    monkeypatch.setattr(git_ops, "warn", warnings.append)
    git_ops._delete_leftover_branch("https://h/r.git", "tok-x", "vip-1")
    assert len(warnings) == 1
    assert "vip-1" in warnings[0]
    assert "tok-x" not in warnings[0]


def test_the_push_plan_gets_the_time_of_its_four_network_operations(monkeypatch):
    seen: list[int] = []

    def fake_run(page, cmd, timeout=0, **kwargs):
        seen.append(timeout)
        stages = "".join(f"{n}:0:;;" for n in (*git_ops_plan.REQUIRED_STAGES, "delete"))
        return f"@@VIP:{stages}@@END"

    monkeypatch.setattr(git_ops, "terminal_run", fake_run)
    ctx = {"clone_dir": "/tmp/w/repo", "branch": "vip-1", "stamp": 1}
    git_ops._do_push(object(), ctx, _FakeGitCfg("https://h/r.git", "t"), "r", {"pending": []})
    assert seen == [4 * git_ops._TIMEOUT_GIT_NETWORK]


@pytest.mark.skipif(sys.platform == "win32", reason="runs the step's command in a POSIX shell")
@pytest.mark.parametrize("seeded", [False, True])
def test_the_pane_branch_is_pushed_from_an_empty_and_a_seeded_repository(
    monkeypatch, tmp_path, seeded
):
    def git(*args):
        done = subprocess.run(
            ["git", "-c", "user.email=a@b", "-c", "user.name=n", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        return done.stdout

    def run(page, cmd, **kwargs):
        subprocess.run(["bash", "-c", cmd], check=True, capture_output=True)
        return ""

    remote, clone = tmp_path / "remote.git", tmp_path / "clone"
    git("init", "-q", "--bare", str(remote))
    if seeded:
        git("init", "-q", str(tmp_path / "seed"))
        git("-C", str(tmp_path / "seed"), "commit", "-q", "--allow-empty", "-m", "first")
        git("-C", str(tmp_path / "seed"), "push", "-q", str(remote), "HEAD:refs/heads/main")
        git("-C", str(remote), "symbolic-ref", "HEAD", "refs/heads/main")
    monkeypatch.setattr(git_ops, "terminal_run", run)
    ctx = {"clone_dir": str(clone), "clone_command": f"git clone -q {remote} {clone}"}
    cfg = _FakeGitCfg("https://git.example.com/vip/repo.git", "tok")
    git_ops.tracked_branch_rstudio(object(), ctx, cfg, {"pending": []}, None)
    subjects = git("-C", str(remote), "log", "--format=%s", ctx["branch"]).split("\n")
    assert subjects[0] == ("first" if seeded else "vip seed commit")
    upstream = git("-C", str(clone), "rev-parse", "--abbrev-ref", "@{upstream}")
    assert upstream.strip() == f"origin/{ctx['branch']}"
