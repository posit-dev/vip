"""Tests for the RStudio Git pane page object."""

from __future__ import annotations

import os
import subprocess
import sys
import traceback
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from vip_tests.workbench.pages.rstudio_git_pane import (
    ReviewChangesWindow,
    RStudioGitPane,
    capture_on_failure,
    credential_env_setup,
    credential_helper_setup,
    credential_helper_teardown,
    open_project_expr,
    restore_save_workspace_expr,
    save_snapshot,
)


@pytest.fixture(autouse=True)
def _no_git_token(monkeypatch):
    monkeypatch.delenv("VIP_GIT_TOKEN", raising=False)


class TestSelectors:
    def test_pane_ids_are_the_client_element_ids(self):
        assert RStudioGitPane.GIT_TAB == "#rstudio_workbench_tab_git"
        assert RStudioGitPane.GIT_PANEL == "#rstudio_workbench_panel_git"
        assert RStudioGitPane.COMMIT_BUTTON == "#rstudio_tb_vcscommit"
        assert RStudioGitPane.DIFF_BUTTON == "#rstudio_tb_vcsdiff"
        assert RStudioGitPane.REFRESH_BUTTON == "#rstudio_tb_git_refresh"


class TestCredentialHelper:
    CLONE = "/tmp/vip_git_gw0/vip-git-test"
    URL = "https://git.example.com:3000/vip/repo.git"
    KEY = "credential.https://git.example.com:3000.helper"

    def test_setup_keeps_the_token_out_of_every_program_argument(self):
        cmd = credential_helper_setup(self.CLONE, "sekret123", self.URL)
        assert "export VIP_GIT_TOKEN=sekret123" in cmd
        assert 'printf %s "$VIP_GIT_TOKEN" > .git/vip-git-token' in cmd
        assert cmd.count("sekret123") == 1
        assert "x-token-auth:sekret123" not in cmd
        assert "unset" not in cmd

    def test_setup_writes_an_owner_only_file_and_a_helper_scoped_to_the_server(self):
        cmd = credential_helper_setup(self.CLONE, "t", self.URL)
        assert "umask 077" in cmd
        assert f"git config --replace-all {self.KEY} ''" in cmd
        assert f"git config --add {self.KEY} " in cmd
        assert "credential.helper" not in cmd
        assert f"cat {self.CLONE}/.git/vip-git-token" in cmd
        assert "--global" not in cmd

    def test_teardown_unsets_the_scoped_helper_and_removes_the_file(self):
        cmd = credential_helper_teardown(self.CLONE, self.URL)
        assert f"git -C {self.CLONE} config --unset-all {self.KEY}" in cmd
        assert f"rm -f {self.CLONE}/.git/vip-git-token" in cmd

    @pytest.mark.parametrize("path", ["/tmp/a b", "/tmp/a;rm", "/tmp/$(x)"])
    def test_unsafe_clone_paths_are_refused(self, path):
        with pytest.raises(ValueError, match="unsafe clone directory"):
            credential_helper_setup(path, "t", self.URL)
        with pytest.raises(ValueError, match="unsafe clone directory"):
            credential_helper_teardown(path, self.URL)

    def _fill(self, clone: Path, env: dict, host: str):
        return subprocess.run(
            ["git", "-C", str(clone), "credential", "fill"],
            input=f"protocol=https\nhost={host}\n\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env={**env, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true"},
        )

    @pytest.mark.skipif(sys.platform == "win32", reason="runs the helper in a POSIX shell")
    def test_the_helper_answers_for_the_server_only(self, tmp_path: Path):
        clone = tmp_path / "repo"
        subprocess.run(["git", "init", "-q", str(clone)], check=True)
        env = {**os.environ, "HOME": str(tmp_path)}
        subprocess.run(
            ["bash", "-c", credential_helper_setup(str(clone), "sekret123", self.URL)],
            check=True,
            env=env,
        )
        ok = self._fill(clone, env, "git.example.com:3000")
        assert ok.returncode == 0
        assert "username=x-token-auth" in ok.stdout
        assert "password=sekret123" in ok.stdout
        assert oct((clone / ".git" / "vip-git-token").stat().st_mode)[-3:] == "600"
        for other in ("evil.example.org", "git.example.com", "git.example.com:3001"):
            result = self._fill(clone, env, other)
            assert "sekret123" not in result.stdout, other
            assert "username=x-token-auth" not in result.stdout, other
        subprocess.run(
            ["bash", "-c", credential_helper_teardown(str(clone), self.URL)], check=True, env=env
        )
        assert not (clone / ".git" / "vip-git-token").exists()
        assert "sekret123" not in self._fill(clone, env, "git.example.com:3000").stdout


class TestOpenProjectExpr:
    def test_opens_the_path_as_a_project(self):
        expr = open_project_expr("/tmp/vip_git_gw0/vip-git-test")
        assert '.rs.api.openProject("/tmp/vip_git_gw0/vip-git-test")' in expr

    def test_never_saves_the_workspace_first(self):
        expr = open_project_expr("/tmp/x")
        assert expr.index("save_workspace") < expr.index("openProject")

    def test_restores_the_preference_by_name(self):
        expr = restore_save_workspace_expr("ask")
        assert "writeRStudioPreference('save_workspace', 'ask')" in expr

    @pytest.mark.parametrize("value", ["", "ask'); quit('", "Error in x"])
    def test_refuses_a_value_that_is_not_a_preference(self, value):
        with pytest.raises(ValueError, match="unexpected save_workspace"):
            restore_save_workspace_expr(value)

    def test_escapes_quotes_and_backslashes(self):
        expr = open_project_expr('/tmp/a"b\\c')
        assert 'openProject("/tmp/a\\"b\\\\c")' in expr


class TestOpen:
    def test_selects_the_git_tab_before_clicking_commit(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(
            "vip_tests.workbench.pages.rstudio_git_pane.expect", lambda _locator: MagicMock()
        )
        page = MagicMock()
        clicked: list[str] = []
        page.locator.side_effect = lambda sel: MagicMock(
            click=lambda **_: clicked.append(sel), is_visible=lambda: True
        )
        ReviewChangesWindow.open(page, 1000)
        assert clicked == [RStudioGitPane.GIT_TAB, RStudioGitPane.COMMIT_BUTTON]


class TestReviewChangesWindow:
    def test_locators_use_roles_and_names(self):
        window = MagicMock()
        review = ReviewChangesWindow(window)
        _ = (review.stage_button, review.commit_button, review.push_button, review.commit_message)
        window.get_by_role.assert_any_call("button", name="Stage", exact=True)
        window.get_by_role.assert_any_call("button", name="Commit", exact=True)
        window.locator.assert_any_call("#rstudio_tb_vcspush")
        window.get_by_label.assert_called_with("Commit message")

    def test_show_changes_clicks_the_toggle_when_history_is_showing(self, monkeypatch):
        expected: list[tuple] = []
        monkeypatch.setattr(
            "vip_tests.workbench.pages.rstudio_git_pane.expect",
            lambda locator: MagicMock(
                to_be_visible=lambda **_: None,
                to_have_attribute=lambda *args, **_: expected.append(args),
            ),
        )
        window = MagicMock()
        window.get_by_role.return_value.get_attribute.return_value = "false"
        ReviewChangesWindow(window).show_changes(1000)
        window.get_by_role.assert_called_with("button", name="Changes", exact=True)
        window.get_by_role.return_value.click.assert_called_once()
        assert expected == [("aria-pressed", "true")]

    def test_show_changes_does_not_click_when_changes_is_already_showing(self, monkeypatch):
        monkeypatch.setattr(
            "vip_tests.workbench.pages.rstudio_git_pane.expect", lambda _locator: MagicMock()
        )
        window = MagicMock()
        window.get_by_role.return_value.get_attribute.return_value = "true"
        ReviewChangesWindow(window).show_changes(1000)
        window.get_by_role.return_value.click.assert_not_called()

    def test_stage_clicks_the_file_row_then_stage(self, monkeypatch):
        monkeypatch.setattr(
            "vip_tests.workbench.pages.rstudio_git_pane.expect", lambda _locator: MagicMock()
        )
        window = MagicMock()
        ReviewChangesWindow(window).stage("vip_pane_1.txt", 1000)
        row = window.get_by_role.return_value.filter
        row.assert_called_with(has_text="vip_pane_1.txt")
        row.return_value.first.click.assert_called_once()
        window.get_by_role.assert_any_call("button", name="Stage", exact=True)

    @pytest.mark.parametrize(
        "text", ["fatal: unable to access", "! [rejected] main", "error: failed"]
    )
    def test_failed_progress_output_raises(self, text, monkeypatch):
        review = ReviewChangesWindow(MagicMock())
        monkeypatch.setattr(
            "vip_tests.workbench.pages.rstudio_git_pane.expect", lambda _locator: MagicMock()
        )
        review.window.get_by_role.return_value.last.inner_text.return_value = text
        with pytest.raises(AssertionError, match="Git command reported"):
            review._finish_progress(1000)

    def test_clean_progress_output_closes_the_dialog(self, monkeypatch):
        review = ReviewChangesWindow(MagicMock())
        monkeypatch.setattr(
            "vip_tests.workbench.pages.rstudio_git_pane.expect", lambda _locator: MagicMock()
        )
        dialog = review.window.get_by_role.return_value.last
        dialog.inner_text.return_value = "[main abc] vip commit"
        assert review._finish_progress(1000) == "[main abc] vip commit"
        dialog.get_by_role.return_value.click.assert_called_once()


class TestDiagnosticsRedaction:
    TOKEN_URL = "https://x-token-auth:sekret123@git.example.com/vip/repo.git"

    def _page(self):
        window = MagicMock()
        window.url = "https://example.com/popup"
        window.evaluate.return_value = f"<pre>{self.TOKEN_URL}</pre>"
        window.locator.return_value.aria_snapshot.return_value = f"- text: {self.TOKEN_URL}"
        page = MagicMock()
        page.context.pages = [window]
        return page, window

    def test_saved_files_and_message_never_hold_the_token(self, tmp_path: Path):
        page, _ = self._page()
        with pytest.raises(AssertionError) as caught, capture_on_failure(page, "step", tmp_path):
            raise RuntimeError(f"clone {self.TOKEN_URL} failed")
        assert "sekret123" not in str(caught.value)
        for path in tmp_path.iterdir():
            assert "sekret123" not in path.read_text(encoding="utf-8")

    def test_the_printed_traceback_never_holds_the_token(self, tmp_path: Path):
        page, _ = self._page()
        with (
            pytest.raises(AssertionError) as caught,
            capture_on_failure(page, "step", tmp_path, token="plain-tok"),
        ):
            raise RuntimeError(f"clone {self.TOKEN_URL} failed with plain-tok")
        text = "".join(traceback.format_exception(caught.value))
        assert "clone https" in text
        # The source lines of this test are part of the traceback, so look for the raised message.
        assert "failed with plain-tok')" not in text
        assert "sekret123" not in text

    def test_a_token_from_the_config_file_is_masked_and_stops_the_screenshot(self, tmp_path: Path):
        page, window = self._page()
        window.evaluate.return_value = "<pre>plain-tok</pre>"
        window.locator.return_value.aria_snapshot.return_value = "- text: plain-tok"
        save_snapshot(page, "step", tmp_path, token="plain-tok")
        window.screenshot.assert_not_called()
        assert len(list(tmp_path.iterdir())) == 2
        for path in tmp_path.iterdir():
            assert "plain-tok" not in path.read_text(encoding="utf-8")

    def test_the_console_and_terminal_are_left_out_of_the_saved_text(self, tmp_path: Path):
        page, window = self._page()
        save_snapshot(page, "step", tmp_path)
        window.content.assert_not_called()
        scripts = [call.args for call in window.evaluate.call_args_list]
        regions = "#rstudio_workbench_panel_console, #rstudio_shell_widget, .xterm"
        assert [args[1:] for args in scripts] == [(regions,), (regions,), ()]
        assert "node.remove()" in scripts[0][0]
        assert "aria-hidden" in scripts[1][0]

    def test_hidden_regions_are_restored_when_the_snapshot_fails(self, tmp_path: Path):
        page, window = self._page()
        window.locator.return_value.aria_snapshot.side_effect = RuntimeError("closed")
        save_snapshot(page, "step", tmp_path)
        assert "removeAttribute('data-vip-aria-hidden')" in window.evaluate.call_args.args[0]

    def test_no_screenshot_is_taken_when_a_token_is_set(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("VIP_GIT_TOKEN", "sekret123")
        page, window = self._page()
        with pytest.raises(AssertionError), capture_on_failure(page, "step", tmp_path):
            raise RuntimeError("boom")
        window.screenshot.assert_not_called()
        assert any(p.suffix == ".html" for p in tmp_path.iterdir())

    def test_screenshots_mask_the_console_and_terminal(self, tmp_path: Path, monkeypatch):
        monkeypatch.delenv("VIP_GIT_TOKEN", raising=False)
        page, window = self._page()
        with pytest.raises(AssertionError), capture_on_failure(page, "step", tmp_path):
            raise RuntimeError("boom")
        masked = [c.args[0] for c in window.locator.call_args_list if c.args]
        assert "#rstudio_workbench_panel_console" in masked
        assert "#rstudio_shell_widget" in masked
        assert window.screenshot.call_args.kwargs["mask"]

    def test_progress_failure_text_hides_the_token(self, monkeypatch):
        monkeypatch.setattr(
            "vip_tests.workbench.pages.rstudio_git_pane.expect", lambda _locator: MagicMock()
        )
        review = ReviewChangesWindow(MagicMock())
        review.window.get_by_role.return_value.last.inner_text.return_value = (
            f"fatal: {self.TOKEN_URL} denied"
        )
        with pytest.raises(AssertionError) as caught:
            review._finish_progress(1000)
        assert "sekret123" not in str(caught.value)


class TestDiagnosticsDirectoryErrors:
    def test_an_unwritable_directory_does_not_abort_a_passing_step(self, tmp_path: Path):
        blocker = tmp_path / "file"
        blocker.write_text("x", encoding="utf-8")
        save_snapshot(MagicMock(), "step", blocker / "sub")

    def test_an_unwritable_directory_keeps_the_original_failure(self, tmp_path: Path):
        blocker = tmp_path / "file"
        blocker.write_text("x", encoding="utf-8")
        with (
            pytest.raises(AssertionError, match="boom"),
            capture_on_failure(MagicMock(), "step", blocker / "sub"),
        ):
            raise RuntimeError("boom")


class TestCredentialEnvSetup:
    def test_exports_the_token_and_the_env_credential_helper(self):
        cmd = credential_env_setup("sekret123", "https://git.example.com:3000/vip/repo.git")
        assert cmd.startswith("export VIP_GIT_TOKEN=sekret123; ")
        assert "credential.https://git.example.com:3000.helper" in cmd
        assert cmd.count("sekret123") == 1


class TestCaptureOnFailure:
    def _page(self):
        window = MagicMock()
        window.url = "https://example.com/popup"
        window.evaluate.return_value = "<html></html>"
        window.locator.return_value.aria_snapshot.return_value = "- button 'Commit'"
        page = MagicMock()
        page.context.pages = [window]
        return page, window

    def test_passes_through_without_error(self, tmp_path: Path):
        page, _ = self._page()
        with capture_on_failure(page, "step", tmp_path):
            pass
        assert list(tmp_path.iterdir()) == []

    def test_failure_saves_files_and_reports_the_snapshot(self, tmp_path: Path):
        page, window = self._page()
        with (
            pytest.raises(AssertionError) as caught,
            capture_on_failure(page, "pane commit", tmp_path),
        ):
            raise RuntimeError("boom")
        assert "button 'Commit'" in str(caught.value)
        assert "boom" in str(caught.value)
        assert caught.value.__cause__ is None
        suffixes = sorted(p.name.split("window0")[1] for p in tmp_path.iterdir())
        assert suffixes == [".aria.txt", ".html"]
        window.screenshot.assert_called_once()

    def test_capture_errors_do_not_hide_the_failure(self, tmp_path: Path):
        page, window = self._page()
        window.screenshot.side_effect = RuntimeError("page closed")
        with (
            pytest.raises(AssertionError, match="boom"),
            capture_on_failure(page, "step", tmp_path),
        ):
            raise RuntimeError("boom")
