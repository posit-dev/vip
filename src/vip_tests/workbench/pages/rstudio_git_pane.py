"""RStudio Git pane and Review Changes window.

The pane selectors are element IDs assigned by the RStudio client. The Review
Changes window is a separate browser window with no element IDs, so
``ReviewChangesWindow`` drives it by role and accessible name, and every locator
it uses is defined in that class: a selector fix touches one place.

If a Workbench build changes a name, ``capture_on_failure`` saves a screenshot,
the page HTML and an accessibility snapshot of each open window, so the new
names can be read off and corrected here.

The Git pane only exists when the session was started inside a project that is a
Git repository; changing the working directory of a running session does not
create it. ``open_project_expr`` and ``wait_for_git_pane`` cover opening the
clone as a project, which restarts the R session.
"""

from __future__ import annotations

import os
import re
import shlex
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import Page, expect
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from vip_tests.workbench import git_plan
from vip_tests.workbench.git_diagnostics import redact
from vip_tests.workbench.pages.console_pane import ConsolePaneSelectors

DIAGNOSTICS_DIR = Path("git-pane-diagnostics")

# Regions that can show the typed command, and so the token. They are left out of the saved HTML and
# accessibility snapshot, because a terminal can split the token across elements where no text
# search finds it, and painted over in a screenshot, which is taken only when no token is in use.
_MASKED_SELECTORS = (ConsolePaneSelectors.OUTPUT, ConsolePaneSelectors.SHELL, ".xterm")

_HTML_WITHOUT_JS = """selector => {
  const copy = document.documentElement.cloneNode(true);
  copy.querySelectorAll(selector).forEach(node => node.remove());
  return copy.outerHTML;
}"""
_HIDE_JS = """selector => document.querySelectorAll(selector).forEach(node => {
  node.setAttribute('data-vip-aria-hidden', node.getAttribute('aria-hidden') ?? '');
  node.setAttribute('aria-hidden', 'true');
})"""
_UNHIDE_JS = """() => document.querySelectorAll('[data-vip-aria-hidden]').forEach(node => {
  const before = node.getAttribute('data-vip-aria-hidden');
  if (before) node.setAttribute('aria-hidden', before); else node.removeAttribute('aria-hidden');
  node.removeAttribute('data-vip-aria-hidden');
})"""

# A progress dialog that reports one of these never completed the Git command.
_FAILURE_MARKERS = ("fatal:", "error:", "rejected", "authentication failed")


class RStudioGitPane:
    """Selectors for the Git tab of the RStudio IDE."""

    GIT_TAB = "#rstudio_workbench_tab_git"
    GIT_PANEL = "#rstudio_workbench_panel_git"
    DIFF_BUTTON = "#rstudio_tb_vcsdiff"
    COMMIT_BUTTON = "#rstudio_tb_vcscommit"
    REFRESH_BUTTON = "#rstudio_tb_git_refresh"

    # Confirmation shown when RStudio has to end the current R session to switch project.
    SWITCH_PROJECT_CONFIRM = "#rstudio_dlg_yes, button:text-is('Yes')"


def select_git_tab(page: Page, timeout: int) -> None:
    """Select the Git tab; its toolbar is not rendered while another tab of the pane is active."""
    page.locator(RStudioGitPane.GIT_TAB).click(timeout=timeout)
    expect(page.locator(RStudioGitPane.GIT_PANEL)).to_be_visible(timeout=timeout)


TOKEN_FILE = ".git/vip-git-token"
_SAFE_PATH = re.compile(r"^[\w./-]+$")


def credential_helper_setup(clone_dir: str, token: str, url: str) -> str:
    """Shell command that gives the clone at *clone_dir* a repo-local credential helper.

    The Git pane runs Git inside the RStudio session, which has no token in its environment, so the
    helper reads the token from an owner-only file in the clone's ``.git`` directory. Like the push
    plan, the command takes the token through ``VIP_GIT_TOKEN`` set by a shell builtin, so it is
    never an argument of a program. Like the push plan's helper, it is registered for the origin of
    *url* only (``credential.<origin>.helper``), so a request to any other host gets no token. The
    variable stays set for the rest of the same command, whose own Git calls use the environment
    helper from ``credential_env_setup`` (it resets the repo-local helper while it is active);
    later commands and the Git pane use the repo-local one.
    """
    if not _SAFE_PATH.match(clone_dir):
        raise ValueError(f"unsafe clone directory for a credential helper: {clone_dir!r}")
    helper = (
        "!f() { echo username=x-token-auth; "
        f'echo "password=$(cat {clone_dir}/{TOKEN_FILE})"; }}; f'
    )
    key = shlex.quote(git_plan._helper_key(url))
    return (
        f"cd {clone_dir} && export VIP_GIT_TOKEN={shlex.quote(token)} && "
        f'(umask 077 && printf %s "$VIP_GIT_TOKEN" > {TOKEN_FILE}) && '
        f"git config --replace-all {key} '' && "
        f"git config --add {key} {shlex.quote(helper)}"
    )


def credential_helper_teardown(clone_dir: str, url: str) -> str:
    """Shell command that removes the helper and token file that the setup created."""
    if not _SAFE_PATH.match(clone_dir):
        raise ValueError(f"unsafe clone directory for a credential helper: {clone_dir!r}")
    key = shlex.quote(git_plan._helper_key(url))
    return f"git -C {clone_dir} config --unset-all {key}; rm -f {clone_dir}/{TOKEN_FILE}"


# The R expression that prints the user's `save_workspace` preference.
READ_SAVE_WORKSPACE_EXPR = "cat(.rs.api.readRStudioPreference('save_workspace', 'ask'))"


def restore_save_workspace_expr(value: str) -> str:
    """Return the R expression that sets the ``save_workspace`` preference back to *value*."""
    if not re.fullmatch(r"[a-z]+", value):
        raise ValueError(f"unexpected save_workspace preference: {value!r}")
    return f"invisible(.rs.api.writeRStudioPreference('save_workspace', '{value}'))"


def open_project_expr(path: str) -> str:
    """Return the R expression that opens *path* as an RStudio project.

    Never saving the workspace keeps the restart from stopping on a save prompt. The preference
    is the user's and outlives the session, so the caller reads it first with
    ``READ_SAVE_WORKSPACE_EXPR`` and puts it back with ``restore_save_workspace_expr``.
    RStudio creates an ``.Rproj`` file in *path* when it has none. The call only
    requests the switch; the session restarts after it returns.
    """
    escaped = path.replace("\\", "\\\\").replace('"', '\\"')
    return (
        "invisible(.rs.api.writeRStudioPreference('save_workspace', 'never')); "
        f'invisible(.rs.api.openProject("{escaped}"))'
    )


def wait_for_git_pane(page: Page, timeout: int) -> None:
    """Wait for the Git tab, which appears once the restarted session has the project.

    Confirms a project-switch prompt if RStudio shows one while waiting.
    """
    tab = page.locator(RStudioGitPane.GIT_TAB)
    confirm = page.locator(RStudioGitPane.SWITCH_PROJECT_CONFIRM)
    deadline = time.monotonic() + timeout / 1000
    while time.monotonic() < deadline:
        try:
            if tab.is_visible():
                return
            if confirm.count() and confirm.first.is_visible():
                confirm.first.click(timeout=2_000)
        except PlaywrightTimeoutError:
            pass
        except Exception:  # noqa: BLE001 - the IDE reloads mid-poll; keep polling
            pass
        page.wait_for_timeout(1_000)
    raise AssertionError(
        f"The RStudio Git tab ({RStudioGitPane.GIT_TAB}) did not appear within {timeout} ms "
        "of opening the clone as a project. Either the project did not open (the session "
        "did not restart) or this build uses a different ID for the tab."
    )


class ReviewChangesWindow:
    """The Review Changes window RStudio opens from the Git pane's Commit button."""

    def __init__(self, window: Page) -> None:
        self.window = window

    @classmethod
    def open(cls, page: Page, timeout: int, token: str = "") -> ReviewChangesWindow:
        """Select the Git tab, click Commit and return the window it opens."""
        select_git_tab(page, timeout)
        save_snapshot(page, "git-tab-selected", token=token)
        with page.context.expect_page(timeout=timeout) as opened:
            page.locator(RStudioGitPane.COMMIT_BUTTON).click(timeout=timeout)
        window = opened.value
        window.wait_for_load_state("domcontentloaded", timeout=timeout)
        review = cls(window)
        expect(review.changes_tab).to_be_visible(timeout=timeout)
        return review

    # Locators: every role and name this window is driven by.

    @property
    def changes_tab(self):
        return self.window.get_by_role("button", name="Changes", exact=True)

    def changed_file(self, filename: str):
        return self.window.get_by_role("row").filter(has_text=filename)

    @property
    def stage_button(self):
        return self.window.get_by_role("button", name="Stage", exact=True)

    @property
    def commit_message(self):
        return self.window.get_by_label("Commit message")

    @property
    def commit_button(self):
        return self.window.get_by_role("button", name="Commit", exact=True)

    @property
    def push_button(self):
        return self.window.locator("#rstudio_tb_vcspush")

    @property
    def progress_dialog(self):
        return self.window.get_by_role("dialog").last

    @property
    def close_button(self):
        return self.progress_dialog.get_by_role("button", name="Close", exact=True)

    # Actions

    def show_changes(self, timeout: int) -> None:
        """Make sure the Changes view is showing, and wait for it.

        Commit opens the window on Changes. The Changes/History control flips the
        view whichever half is clicked, so clicking "Changes" while it is already
        pressed switches to History; click only when it is not pressed.
        """
        expect(self.changes_tab).to_be_visible(timeout=timeout)
        if self.changes_tab.get_attribute("aria-pressed", timeout=timeout) != "true":
            self.changes_tab.click(timeout=timeout)
        expect(self.changes_tab).to_have_attribute("aria-pressed", "true", timeout=timeout)

    def stage(self, filename: str, timeout: int) -> None:
        """Select *filename* in the list of changed files and stage it."""
        row = self.changed_file(filename)
        expect(row.first).to_be_visible(timeout=timeout)
        row.first.click(timeout=timeout)
        self.stage_button.click(timeout=timeout)

    def commit(self, message: str, timeout: int) -> str:
        """Commit the staged files with *message*; return the progress output."""
        self.commit_message.fill(message, timeout=timeout)
        self.commit_button.click(timeout=timeout)
        return self._finish_progress(timeout)

    def push(self, timeout: int) -> str:
        """Push the current branch; return the progress output."""
        self.push_button.click(timeout=timeout)
        return self._finish_progress(timeout)

    def _finish_progress(self, timeout: int) -> str:
        """Wait for the progress dialog to finish, close it and return its text."""
        expect(self.close_button).to_be_enabled(timeout=timeout)
        output = self.progress_dialog.inner_text(timeout=timeout)
        lowered = output.lower()
        failed = [m for m in _FAILURE_MARKERS if m in lowered]
        if failed:
            raise AssertionError(f"The Git command reported {failed}. Output: {redact(output)!r}")
        self.close_button.click(timeout=timeout)
        return output


@contextmanager
def capture_on_failure(
    page: Page, label: str, directory: Path | None = None, *, token: str = ""
) -> Iterator[None]:
    """Save a screenshot, HTML and accessibility snapshot of every open window on failure.

    The files go to *directory* (default ``git-pane-diagnostics/``) and the
    accessibility snapshots are repeated in the raised message, so the CI log
    alone shows the real roles and names. The original exception is replaced by an
    ``AssertionError`` that quotes it with *token* masked; it is not chained, because
    pytest would print the unmasked original above it.
    """
    try:
        yield
    except Exception as exc:  # noqa: BLE001 - any failure is re-raised below with the token masked
        raise AssertionError(
            redact(
                f"{label} failed: {exc!r}\n{_save_diagnostics(page, label, directory, token)}",
                token,
            )
        ) from None


def save_snapshot(
    page: Page, label: str, directory: Path | None = None, *, token: str = ""
) -> None:
    """Save the diagnostics files for a passing step, so a run shows the real DOM at that point."""
    _save_diagnostics(page, label, directory, token)


def credential_env_setup(token: str, url: str) -> str:
    """Shell prefix that lets the commands after it authenticate with *token* from the environment.

    It is the same mechanism the push plan uses (``VIP_GIT_TOKEN`` plus a credential helper set
    through ``GIT_CONFIG_*``), so a clone that runs before the repo-local helper exists can read a
    private repository. Both are builtins and environment, never an argument of a program.
    """
    return f"{git_plan.credential_setup(url, token)}; "


def _page_text(window: Page, token: str) -> tuple[str, str]:
    """Return the HTML and accessibility snapshot of *window* without the masked regions."""
    selector = ", ".join(_MASKED_SELECTORS)
    html = window.evaluate(_HTML_WITHOUT_JS, selector)
    window.evaluate(_HIDE_JS, selector)
    try:
        snapshot = window.locator("body").aria_snapshot()
    finally:
        window.evaluate(_UNHIDE_JS)
    return redact(html, token), redact(snapshot, token)


def _save_diagnostics(page: Page, label: str, directory: Path | None, token: str = "") -> str:
    target = directory if directory is not None else DIAGNOSTICS_DIR
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return f"Diagnostics unavailable: {exc!r}"
    stamp = f"{label.replace(' ', '-')}-{time.time_ns()}"
    lines = [f"Diagnostics saved under {target}:"]
    try:
        windows = list(page.context.pages)
    except Exception as exc:  # noqa: BLE001
        return f"Diagnostics unavailable: {exc!r}"
    for index, window in enumerate(windows):
        base = target / f"{stamp}-window{index}"
        try:
            if not (token or os.environ.get("VIP_GIT_TOKEN")):
                window.screenshot(
                    path=str(base.with_suffix(".png")),
                    full_page=True,
                    mask=[window.locator(selector) for selector in _MASKED_SELECTORS],
                )
            html, snapshot = _page_text(window, token)
            base.with_suffix(".html").write_text(html, encoding="utf-8")
            base.with_suffix(".aria.txt").write_text(snapshot, encoding="utf-8")
            lines.append(
                f"window {index} ({window.url}) accessibility snapshot:\n{snapshot[:4000]}"
            )
        except Exception as exc:  # noqa: BLE001
            lines.append(f"window {index} could not be captured: {exc!r}")
    return "\n".join(lines)
