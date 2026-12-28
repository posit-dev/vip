"""Tests for the page snapshot saved when a Git terminal command fails."""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path

import pytest

from vip.config import GitTestConfig
from vip_tests.workbench import git_diagnostics
from vip_tests.workbench import test_git_ops as git_ops
from vip_tests.workbench.exec import ExecError


class _FakeLocator:
    def __init__(self, texts):
        self._texts = texts

    def count(self):
        return len(self._texts)

    def all_inner_texts(self):
        if isinstance(self._texts, Exception):
            raise self._texts
        return self._texts


class _FakePage:
    url = "https://wb.example.com/s/abc/"

    def __init__(self, texts=None, screenshot_error=None):
        self._texts = texts or {}
        self._screenshot_error = screenshot_error

    def locator(self, selector):
        return _FakeLocator(self._texts.get(selector, []))

    def screenshot(self, path, full_page, mask=()):
        self.masked = len(mask)
        if self._screenshot_error:
            raise self._screenshot_error
        Path(path).write_bytes(b"png")


@pytest.fixture(autouse=True)
def _no_git_token(monkeypatch):
    """The snapshot depends on whether a token is set, so start every test without one."""
    monkeypatch.delenv("VIP_GIT_TOKEN", raising=False)


def test_showlocals_does_not_print_the_token_while_locals_are_hidden(pytester):
    pytester.makepyfile(
        """
        import pytest
        from vip_tests.workbench.git_diagnostics import hidden_locals

        @pytest.fixture
        def hide(request):
            with hidden_locals(request.config, active=request.param):
                yield

        @pytest.mark.parametrize("hide", [True, False], indirect=True)
        def test_it(hide):
            token = "-".join(["tok", "value"])
            assert False
        """
    )
    hidden = pytester.runpytest_subprocess("--showlocals", "--vip-verbose", "-k", "True")
    hidden.assert_outcomes(failed=1)
    assert "tok-value" not in hidden.stdout.str()
    shown = pytester.runpytest_subprocess("--showlocals", "--vip-verbose", "-k", "False")
    assert "tok-value" in shown.stdout.str()


def test_the_config_repr_leaves_the_token_out():
    assert "tok-value" not in repr(GitTestConfig(clone_url="https://h/r.git", token="tok-value"))


def test_redact_hides_the_token_in_a_url():
    text = "git push 'https://x-token-auth:abc123def@git.example.com:3000/vip/r.git' main"
    assert "abc123def" not in git_diagnostics.redact(text)
    assert "x-token-auth:***@git.example.com" in git_diagnostics.redact(text)


def test_snapshot_writes_text_and_screenshot_with_the_token_redacted(tmp_path, monkeypatch):
    monkeypatch.setenv("VIP_DIAGNOSTICS_DIR", str(tmp_path))
    page = _FakePage({".xterm-rows": ["$ git push https://x-token-auth:s3cret@h/r.git"]})

    out = git_diagnostics.save_terminal_diagnostics(
        page,
        "push",
        "git push https://x-token-auth:s3cret@h/r.git",
        "timed out",
        authenticated=False,
    )

    assert out is not None
    assert (out / "page.png").read_bytes() == b"png"
    raw = (out / "snapshot.json").read_text(encoding="utf-8")
    assert "s3cret" not in raw
    data = json.loads(raw)
    assert data["label"] == "push"
    assert data["error"] == "timed out"
    assert data["xterm_rows"]
    assert "x-token-auth:***@" in data["xterm_rows"][0]


def test_a_failing_probe_or_screenshot_does_not_stop_the_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("VIP_DIAGNOSTICS_DIR", str(tmp_path))
    page = _FakePage({".xterm-rows": RuntimeError("detached")}, screenshot_error=OSError("no"))

    out = git_diagnostics.save_terminal_diagnostics(
        page, "clone", "git clone x", authenticated=False
    )

    data = json.loads((out / "snapshot.json").read_text(encoding="utf-8"))
    assert "RuntimeError" in data["xterm_rows"]
    assert "OSError" in data["screenshot_error"]


def test_git_terminal_snapshots_then_reraises(tmp_path, monkeypatch):
    monkeypatch.setenv("VIP_DIAGNOSTICS_DIR", str(tmp_path))

    def boom(page, cmd, **kwargs):
        raise ExecError("terminal_run timed out")

    monkeypatch.setattr(git_ops, "terminal_run", boom)

    with pytest.raises(ExecError):
        git_ops._git_terminal(_FakePage(), "push", "git push", timeout=1)

    assert len(list(tmp_path.glob("*-push-*/snapshot.json"))) == 1


def test_an_authenticated_run_saves_no_screenshot(tmp_path, monkeypatch):
    monkeypatch.setenv("VIP_DIAGNOSTICS_DIR", str(tmp_path))
    monkeypatch.setenv("VIP_GIT_TOKEN", "tok")
    out = git_diagnostics.save_terminal_diagnostics(_FakePage(), "push", "git push")
    assert not (out / "page.png").exists()
    assert (
        "skipped" in json.loads((out / "snapshot.json").read_text(encoding="utf-8"))["screenshot"]
    )


def test_redact_hides_the_token_in_an_environment_assignment():
    text = "export VIP_GIT_TOKEN='tok 1'; x; VIP_GIT_TOKEN=abc123 git push"
    redacted = git_diagnostics.redact(text)
    assert "tok 1" not in redacted
    assert "abc123" not in redacted


def test_a_step_that_used_a_credential_saves_no_screenshot_even_without_the_env_var(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("VIP_DIAGNOSTICS_DIR", str(tmp_path))
    monkeypatch.delenv("VIP_GIT_TOKEN", raising=False)
    out = git_diagnostics.save_terminal_diagnostics(_FakePage(), "push", "git push")
    assert not (out / "page.png").exists()


def test_a_step_that_used_a_credential_saves_no_rendered_text(tmp_path, monkeypatch):
    monkeypatch.setenv("VIP_DIAGNOSTICS_DIR", str(tmp_path))
    # A terminal wraps a long token across rows, where no exact match can find it.
    page = _FakePage(
        {".xterm-rows": ["VIP_GIT_TOKEN=s3c", "ret"], ".tabs-container .tab .label-name": ["a.py"]}
    )
    out = git_diagnostics.save_terminal_diagnostics(page, "push", "git push")
    data = json.loads((out / "snapshot.json").read_text(encoding="utf-8"))
    assert data["xterm_rows"] == "2 element(s), text not saved"
    assert data["open_tabs"] == ["a.py"]


def test_redact_hides_the_literal_token_in_any_text(monkeypatch):
    monkeypatch.setenv("VIP_GIT_TOKEN", "env-s3cret")
    text = "remote: bad credential cfg-s3cret, or env-s3cret"
    assert git_diagnostics.redact(text, "cfg-s3cret") == "remote: bad credential ***, or ***"


def test_redact_hides_the_encoded_output_tails_of_a_result_line(monkeypatch):
    monkeypatch.delenv("VIP_GIT_TOKEN", raising=False)
    tail = base64.b64encode(b"password=s3cret").decode()
    redacted = git_diagnostics.redact(f"@@VIP:clone:0:;;push:128:{tail};;@@END")
    assert redacted == "@@VIP:clone:0:;;push:128:***;;@@END"


def test_the_snapshot_and_the_error_hide_a_token_that_is_only_in_the_config(tmp_path, monkeypatch):
    monkeypatch.setenv("VIP_DIAGNOSTICS_DIR", str(tmp_path))
    monkeypatch.delenv("VIP_GIT_TOKEN", raising=False)

    def boom(page, cmd, **kwargs):
        raise ExecError("the IDE said cfg-s3cret is wrong")

    monkeypatch.setattr(git_ops, "terminal_run", boom)
    with pytest.raises(ExecError) as caught:
        git_ops._git_terminal(_FakePage(), "push", "echo cfg-s3cret", token="cfg-s3cret")
    assert "cfg-s3cret" not in str(caught.value)
    (saved,) = tmp_path.glob("*-push-*/snapshot.json")
    assert "cfg-s3cret" not in saved.read_text(encoding="utf-8")


def test_redact_stays_fast_on_a_long_base64_run():
    text = "A" * 400_000
    started = time.monotonic()
    assert git_diagnostics.redact(text) == text
    assert time.monotonic() - started < 5
