"""Step definitions for Workbench Git operations tests.

Tests cover terminal-based Git operations (clone, branch, commit, push) in
RStudio, VS Code, and Positron sessions, plus a commit and push driven through
the RStudio Git pane.

Clone scenarios run out-of-the-box against a default public repo (auth_method
"none", no token) when [workbench.git_test] is absent from vip.toml.  Push
scenarios require auth_method "https-token" with VIP_GIT_TOKEN set and
auto-skip as read-only otherwise.  The config-availability gate runs before
the login step so a read-only/config situation is reported deterministically,
without depending on a (possibly flaky) login attempt.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
import time
from pathlib import Path
from typing import NoReturn
from urllib.parse import urlparse, urlunparse

import pytest
from playwright.sync_api import Page, expect
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from pytest_bdd import given, scenario, then, when

from vip import attest
from vip.clients.workbench_pages import Homepage, NewSessionDialog, dismiss_new_session_dialog
from vip.output import warn
from vip.timeouts import timeout_scale
from vip_tests.workbench.conftest import (
    TIMEOUT_DIALOG,
    TIMEOUT_QUICK,
    assert_homepage_loaded,
    join_session,
    unique_session_name,
    workbench_login,
)
from vip_tests.workbench.exec import (
    ExecError,
    ensure_positron_console,
    file_exists,
    positron_shell_run,
    rstudio_eval,
    terminal_run,
)
from vip_tests.workbench.git_diagnostics import (
    hidden_locals,
    redact,
    save_terminal_diagnostics,
)
from vip_tests.workbench.git_plan import (
    build_push_plan,
    credential_env,
    credential_setup,
    delete_problem,
    first_failure,
    parse_stages,
)
from vip_tests.workbench.naming import current_worker_id
from vip_tests.workbench.pages import RStudioSession, VSCodeSession
from vip_tests.workbench.pages.rstudio_git_pane import (
    READ_SAVE_WORKSPACE_EXPR,
    ReviewChangesWindow,
    capture_on_failure,
    credential_env_setup,
    credential_helper_setup,
    credential_helper_teardown,
    open_project_expr,
    restore_save_workspace_expr,
    save_snapshot,
    wait_for_git_pane,
)

pytestmark = pytest.mark.order(60)

_FILENAME = Path(__file__).name

# Extra timeout (ms) for Git network operations (clone / push). Scaled by
# VIP_TIMEOUT_SCALE so slow deployments don't time out mid-clone.
_TIMEOUT_GIT_NETWORK = int(120_000 * timeout_scale())

# The push plan runs four network operations (clone, push, remote check, delete) in one command.
_TIMEOUT_GIT_PLAN = 4 * _TIMEOUT_GIT_NETWORK

# Timeout (ms) for waiting for the IDE to be functional after session join.
# Scaled by VIP_TIMEOUT_SCALE — Positron's console can take well over the
# unscaled 60s to appear on slow/cold deployments.
_TIMEOUT_IDE_READY = int(60_000 * timeout_scale())

# Prefix used for test branches; mirrors unique_session_name style
_BRANCH_PREFIX = "vip"


def _git_terminal(
    page: Page,
    label: str,
    cmd: str,
    *,
    runner=None,
    authenticated: bool = True,
    token: str = "",
    **kwargs,
) -> str:
    """Run *cmd* with ``terminal_run`` or *runner*; on ExecError snapshot the page and re-raise.

    The re-raised error carries only the redacted message: ``terminal_run`` quotes the command in
    it, and the command can hold a credential (*token*). A screenshot is saved only when
    *authenticated* is False.
    """
    try:
        return (runner or terminal_run)(page, cmd, tag="git", **kwargs)
    except ExecError as exc:
        save_terminal_diagnostics(
            page, label, cmd, str(exc), authenticated=authenticated, token=token
        )
        raise ExecError(redact(str(exc), token)) from None


def _make_branch_name() -> str:
    """Return a unique test branch name: vip-<nanosecond timestamp>."""
    return f"{_BRANCH_PREFIX}-{time.time_ns()}"


def _inject_token_into_url(clone_url: str, token: str) -> str:
    """Embed *token* into an HTTPS clone URL for credential-less cloning.

    Transforms ``https://github.com/org/repo.git`` into
    ``https://x-token-auth:<token>@github.com/org/repo.git``.
    Returns the URL unchanged when token is empty.
    Raises ValueError when the URL scheme is not https.
    """
    if not token:
        return clone_url
    parsed = urlparse(clone_url)
    if parsed.scheme != "https":
        raise ValueError(
            f"Token injection is only supported for https:// URLs; got scheme {parsed.scheme!r}. "
            "Use an https clone URL or configure a different auth method."
        )
    netloc_with_creds = f"x-token-auth:{token}@{parsed.hostname}"
    if parsed.port:
        netloc_with_creds += f":{parsed.port}"
    return urlunparse(parsed._replace(netloc=netloc_with_creds))


def _repo_dir_from_url(clone_url: str) -> str:
    """Return the bare repository directory name that ``git clone`` would create."""
    name = clone_url.rstrip("/").split("/")[-1]
    if name.endswith(".git"):
        name = name[:-4]
    return name


# ---------------------------------------------------------------------------
# Scenario bindings
# ---------------------------------------------------------------------------


@scenario("test_git_ops.feature", "Clone a Git repository in RStudio terminal")
def test_clone_rstudio():
    pass


@scenario("test_git_ops.feature", "Create a branch, commit, and push from RStudio terminal")
def test_push_rstudio():
    pass


@scenario("test_git_ops.feature", "Commit and push using the RStudio Git pane")
def test_git_pane_rstudio():
    pass


@scenario("test_git_ops.feature", "Clone a Git repository in VS Code terminal")
def test_clone_vscode():
    pass


@scenario("test_git_ops.feature", "Create a branch, commit, and push from VS Code terminal")
def test_push_vscode():
    pass


@scenario("test_git_ops.feature", "Clone a Git repository in Positron terminal")
def test_clone_positron():
    pass


@scenario("test_git_ops.feature", "Create a branch, commit, and push from a Positron session")
def test_push_positron():
    pass


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def git_session_ctx():
    """Carry shared state across steps: session name, IDE, clone dir, branch name."""
    return {
        "name": None,
        "ide": None,
        "clone_dir": None,
        "branch": None,
    }


@pytest.fixture(autouse=True)
def _no_locals_with_token(request, vip_config):
    """Keep ``--showlocals`` from printing the token or the commands that hold it."""
    git_test = vip_config.workbench.git_test
    with hidden_locals(request.config, active=bool(git_test and git_test.token)):
        yield


@pytest.fixture(scope="session", autouse=True)
def _wb_git_cleanup_state():
    """Session-scoped safety net: track pushed branches that need remote deletion.

    Populated by push steps.  On session teardown this fixture attempts to
    delete any branches that were not cleaned up by the scenario's final Then
    step (e.g. because an intermediate step failed).

    The cleanup runs terminal_run against a Playwright page, which is not
    available at session scope.  We therefore store (clone_url, token, branch)
    tuples and delete them using subprocess git commands as a last resort, handing the token
    to Git through the environment.  When the page-level cleanup already deleted the branch,
    ``git push origin --delete`` is a no-op (branch not found) and is silently ignored.
    """
    state: dict = {"pending": []}
    yield state
    # Best-effort cleanup using subprocess; Playwright pages are gone by now.
    for clone_url, token, branch in state["pending"]:
        _delete_leftover_branch(clone_url, token, branch)


def _delete_leftover_branch(clone_url: str, token: str, branch: str) -> None:
    """Delete *branch* from *clone_url* with the local git, warning instead of raising.

    ``git push`` needs a local repository even for an explicit URL, and ``vip verify`` can run
    outside any checkout, so the delete runs from an empty temporary bare repository.
    """
    try:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", **credential_env(clone_url, token)}
        with tempfile.TemporaryDirectory(prefix="vip-git-cleanup-") as repo:
            for args in (["init", "-q", "--bare"], ["push", clone_url, "--delete", branch]):
                done = subprocess.run(
                    ["git", f"--git-dir={repo}", *args],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                    check=False,
                    env=env,
                )
                if done.returncode != 0:
                    detail = redact(done.stderr.strip(), token)
                    warn(f"Could not delete leftover branch {branch!r}: {detail}")
                    return
    except Exception as exc:  # noqa: BLE001 - cleanup must not mask the original failure/skip
        warn(f"Could not delete leftover branch {branch!r}: {type(exc).__name__}")


# ---------------------------------------------------------------------------
# Shared Given steps
# ---------------------------------------------------------------------------


@given("Workbench is accessible and I am logged in")
def workbench_accessible(
    page: Page,
    workbench_url: str,
    test_username: str,
    test_password: str,
    auth_provider: str,
    interactive_auth: bool,
    auth_mode: str,
    workbench_auth_error: str | None,
):
    workbench_login(
        page,
        workbench_url,
        test_username,
        test_password,
        auth_provider,
        interactive_auth,
        auth_mode=auth_mode,
        workbench_auth_error=workbench_auth_error,
    )
    assert_homepage_loaded(page)


@given("the Git test config is available", target_fixture="git_cfg")
def git_config_available(vip_config):
    """Skip the scenario when [workbench.git_test] is not configured."""
    from urllib.parse import urlparse as _urlparse

    cfg = vip_config.workbench.git_test
    if cfg is None:
        # Defensive fallback: WorkbenchConfig.from_dict always populates
        # git_test with a default (anonymous clone of a public repo) when the
        # [workbench.git_test] block is absent, so this should rarely fire —
        # it only guards direct construction of WorkbenchConfig (e.g. tests).
        attest.not_applicable(
            "Git test config is not configured. "
            "Cloning a public repo needs only clone_url and auth_method='none' "
            "in a [workbench.git_test] block of vip.toml (no token required). "
            "Push/private-repo scenarios additionally need auth_method='https-token' "
            "with VIP_GIT_TOKEN set in the environment."
        )
    if cfg.auth_method not in ("https-token", "none"):
        attest.unproven(
            f"workbench.git_test.auth_method={cfg.auth_method!r} is not supported. "
            "Supported values: 'https-token', 'none'."
        )
    if not cfg.clone_url:
        attest.not_applicable(
            "workbench.git_test.clone_url is empty. "
            "Set clone_url in the [workbench.git_test] block of vip.toml — "
            "a public repo needs only clone_url with auth_method='none' (no token)."
        )
    if "@" in _urlparse(cfg.clone_url).netloc:
        # The URL is not quoted: it holds the credential this check rejects.
        attest.unproven(
            "workbench.git_test.clone_url contains a username or password. "
            "Remove it from the URL and put the token in the VIP_GIT_TOKEN environment "
            "variable with auth_method='https-token'."
        )
    if _urlparse(cfg.clone_url).scheme != "https":
        attest.unproven(
            f"workbench.git_test.clone_url scheme is not https: {cfg.clone_url!r}. "
            "Git test scenarios require an https:// clone URL "
            "(token injection for auth_method='https-token' relies on it)."
        )
    if cfg.auth_method == "https-token" and not cfg.token:
        attest.unproven(
            "VIP_GIT_TOKEN is not set. "
            "Export VIP_GIT_TOKEN=<personal-access-token> before running Git test scenarios, "
            "or set auth_method='none' for an anonymous public-repo clone."
        )
    return cfg


@given("the Git test config supports pushing")
def git_config_supports_pushing(git_cfg, git_session_ctx: dict):
    """Skip write scenarios under anonymous (read-only) auth; mark the scenario as a push."""
    if git_cfg.auth_method == "none":
        attest.not_applicable(
            "workbench.git_test.auth_method='none' is anonymous (read-only). "
            "Push/commit scenarios require auth_method='https-token' with VIP_GIT_TOKEN set."
        )
    git_session_ctx["push_scenario"] = True


# ---------------------------------------------------------------------------
# Session launch helpers
# ---------------------------------------------------------------------------


def _start_session(page: Page, ide_name: str, session_name: str) -> None:
    """Open the New Session dialog and launch a session of the given IDE type."""
    page.locator(Homepage.NEW_SESSION_BUTTON).first.click(timeout=TIMEOUT_DIALOG)

    dialog = page.locator(NewSessionDialog.DIALOG)
    expect(dialog.locator(NewSessionDialog.TITLE)).to_have_text(
        "New Session", timeout=TIMEOUT_DIALOG
    )

    ide_display = NewSessionDialog.ide_display_name(ide_name)
    ide_tab = dialog.get_by_role("tab", name=ide_display)
    if ide_tab.count() == 0:
        _cancel_dialog_and_skip(page, f"{ide_name} IDE not available in this Workbench deployment")
    ide_tab.click(timeout=TIMEOUT_QUICK)

    launch_btn = page.locator(NewSessionDialog.LAUNCH_BUTTON)
    try:
        launch_btn.wait_for(state="visible", timeout=TIMEOUT_QUICK)
    except PlaywrightTimeoutError:
        _cancel_dialog_and_skip(
            page,
            f"{ide_name} tab opened but Launch button did not appear — "
            "the IDE may not be installed or fully available on this Workbench instance",
        )

    page.fill(NewSessionDialog.SESSION_NAME, session_name)

    checkbox = page.locator(NewSessionDialog.JOIN_CHECKBOX)
    if checkbox.is_checked():
        checkbox.click()
    expect(checkbox).not_to_be_checked(timeout=TIMEOUT_QUICK)

    launch_btn.click(timeout=TIMEOUT_QUICK)


def _cancel_dialog_and_skip(page: Page, reason: str) -> NoReturn:
    """Best-effort cancel the New Session dialog, then skip."""
    dismiss_new_session_dialog(page)
    attest.not_applicable(reason)


def _launch_and_join(page: Page, ide_name: str, git_session_ctx: dict) -> None:
    """Start an IDE session and navigate into it, populating *git_session_ctx*."""
    session_name = unique_session_name(_FILENAME)
    git_session_ctx["name"] = session_name
    git_session_ctx["ide"] = ide_name
    _start_session(page, ide_name, session_name)
    join_session(page, session_name)


# ---------------------------------------------------------------------------
# Session launch When steps
# ---------------------------------------------------------------------------


@when("I launch an RStudio session")
def launch_rstudio(page: Page, git_session_ctx: dict):
    _launch_and_join(page, "RStudio", git_session_ctx)
    try:
        page.locator(RStudioSession.CONTAINER).wait_for(state="visible", timeout=_TIMEOUT_IDE_READY)
    except PlaywrightTimeoutError:
        attest.not_applicable(
            "RStudio did not load within timeout — "
            "the IDE may not be installed on this Workbench instance"
        )


@when("I launch a VS Code session")
def launch_vscode(page: Page, git_session_ctx: dict):
    _launch_and_join(page, "VS Code", git_session_ctx)
    try:
        page.locator(VSCodeSession.WORKBENCH).wait_for(state="visible", timeout=_TIMEOUT_IDE_READY)
    except PlaywrightTimeoutError:
        attest.not_applicable(
            "VS Code did not load within timeout — "
            "the IDE may not be installed on this Workbench instance"
        )


@when("I launch a Positron session")
def launch_positron(page: Page, git_session_ctx: dict):
    _launch_and_join(page, "Positron", git_session_ctx)
    # Positron opens to a Welcome page with no console; start one explicitly.
    if not ensure_positron_console(page, timeout=_TIMEOUT_IDE_READY):
        attest.unproven(
            "Positron loaded but no console session could be started — the "
            '"Start New Console Session" control was unavailable, no R/Python '
            "interpreter resolved, or the console did not render."
        )


# ---------------------------------------------------------------------------
# Clone steps — per IDE
# ---------------------------------------------------------------------------


def _do_clone(
    page: Page,
    git_session_ctx: dict,
    git_cfg,
    readback_lang: str,
    *,
    workdir: str | None = None,
) -> str:
    """Run ``git clone`` in the IDE terminal and return the cloned directory path.

    Defaults to ``/tmp/vip_git_<worker>`` so parallel workers, which may be different
    users, never remove or clone over each other's checkout. The command stops unless
    *workdir* is a real directory this user owns, so another user who pre-creates that
    predictable path (say, as a symlink into the test account's home) can't aim ``rm -rf``
    at it; /tmp's sticky bit then keeps anyone else from swapping it out.
    """
    if workdir is None:
        workdir = f"/tmp/vip_git_{current_worker_id()}"
    push_scenario = bool(git_session_ctx.get("push_scenario"))
    # The clone URL never carries the token: Git gets it from the environment through a credential
    # helper for this origin, so it appears in no argument list and not in the checkout's
    # remote URL. A push scenario's plan sets that up itself; a clone-only command does it here.
    clone_url = git_cfg.clone_url
    repo_dir = _repo_dir_from_url(git_cfg.clone_url)
    clone_dir = f"{workdir}/{repo_dir}"
    q_workdir = shlex.quote(workdir)
    credentials = (
        credential_setup(clone_url, git_cfg.token) + "; "
        if git_cfg.token and not push_scenario
        else ""
    )
    clone_command = (
        f"{credentials}mkdir -p {q_workdir} && test ! -L {q_workdir} && test -O {q_workdir} && "
        f"chmod 700 {q_workdir} && rm -rf {shlex.quote(clone_dir)} && cd {q_workdir} && "
        f"GIT_TERMINAL_PROMPT=0 git clone {shlex.quote(clone_url)}"
    )
    git_session_ctx["clone_dir"] = clone_dir
    in_vscode = git_session_ctx.get("ide") == "VS Code"
    if in_vscode and not push_scenario:
        # VS Code can lose a second terminal command, so the directory check runs in this one.
        q_clone_dir = shlex.quote(clone_dir)
        clone_command += (
            f" && {{ test -d {q_clone_dir} || "
            f"{{ echo 'VIP: the cloned directory is missing'; false; }}; }}"
        )
    if push_scenario:
        # A push scenario clones as the first stage of its single terminal command.
        git_session_ctx["clone_command"] = clone_command
        return clone_dir

    _git_terminal(
        page,
        "clone",
        clone_command,
        authenticated=bool(git_cfg.token),
        token=git_cfg.token,
        timeout=_TIMEOUT_GIT_NETWORK,
        readback_lang=readback_lang,
    )
    git_session_ctx["clone_dir_checked"] = in_vscode
    return clone_dir


@when("I clone the repository in the RStudio terminal", target_fixture="clone_dir")
def clone_rstudio(page: Page, git_session_ctx: dict, git_cfg):
    return _do_clone(page, git_session_ctx, git_cfg, readback_lang="r")


@when("I clone the repository in the VS Code terminal", target_fixture="clone_dir")
def clone_vscode(page: Page, git_session_ctx: dict, git_cfg):
    return _do_clone(page, git_session_ctx, git_cfg, readback_lang="python")


@when("I clone the repository in the Positron terminal", target_fixture="clone_dir")
@when("I clone the repository in the Positron session", target_fixture="clone_dir")
def clone_positron(page: Page, git_session_ctx: dict, git_cfg):
    # Positron supports both R and Python; use "r" as the default readback
    # language. read_file/file_exists auto-detect Positron and route to
    # positron_eval_r (R path) or positron_eval_python (Python path).
    return _do_clone(page, git_session_ctx, git_cfg, readback_lang="r")


# ---------------------------------------------------------------------------
# Branch / commit / push steps
# ---------------------------------------------------------------------------


def _do_branch_commit(
    page: Page,
    git_session_ctx: dict,
    git_cfg,
    readback_lang: str,
) -> str:
    """Plan the branch, identity, file and commit; nothing runs until the push step.

    VS Code and Positron can lose a second or later terminal command in a session, so the
    whole sequence runs as one command in :func:`_do_push`.
    """
    branch = _make_branch_name()
    git_session_ctx["branch"] = branch
    git_session_ctx["stamp"] = time.time_ns()
    return branch


def _do_push(
    page: Page,
    git_session_ctx: dict,
    git_cfg,
    readback_lang: str,
    _wb_git_cleanup_state: dict,
) -> None:
    """Run clone, branch, commit, push, remote check and remote delete as one terminal command."""
    clone_dir = git_session_ctx["clone_dir"]
    branch = git_session_ctx["branch"]
    clone_command = git_session_ctx.get("clone_command")
    plan = build_push_plan(
        clone_dir,
        branch,
        git_cfg.clone_url,
        git_session_ctx["stamp"],
        token=git_cfg.token,
        clone_command=clone_command,
    )

    # Registered first: if the push lands but a later stage or the readback fails, the
    # session-level safety net still deletes the branch.
    _wb_git_cleanup_state["pending"].append((git_cfg.clone_url, git_cfg.token, branch))
    # Positron's integrated terminal intermittently drops typed lines, so its push runs the same
    # plan through the R console instead.
    runner = positron_shell_run if git_session_ctx.get("ide") == "Positron" else None
    output = _git_terminal(
        page,
        "push",
        plan,
        runner=runner,
        authenticated=bool(git_cfg.token),
        token=git_cfg.token,
        timeout=_TIMEOUT_GIT_PLAN,
        readback_lang=readback_lang,
    )
    results = parse_stages(output)
    git_session_ctx["stages"] = results
    problem = first_failure(results, with_clone=bool(clone_command))
    # A failed delete does not fail this step; the scenario's final step reports it.
    unreported = problem or delete_problem(results)
    if unreported:
        # The shell command itself succeeded, so _git_terminal took no snapshot of this failure.
        save_terminal_diagnostics(
            page,
            "push-stage" if problem else "push-delete",
            plan,
            unreported,
            authenticated=bool(git_cfg.token),
            token=git_cfg.token,
        )
    if problem:
        raise AssertionError(redact(f"git push sequence failed: {problem}", git_cfg.token))


@when("I create a branch and commit a file in the RStudio terminal")
def branch_commit_rstudio(page: Page, git_session_ctx: dict, git_cfg):
    _do_branch_commit(page, git_session_ctx, git_cfg, readback_lang="r")


@when("I push the branch from the RStudio terminal")
def push_rstudio(page: Page, git_session_ctx: dict, git_cfg, _wb_git_cleanup_state: dict):
    _do_push(page, git_session_ctx, git_cfg, "r", _wb_git_cleanup_state)


@when("I create a branch and commit a file in the VS Code terminal")
def branch_commit_vscode(page: Page, git_session_ctx: dict, git_cfg):
    _do_branch_commit(page, git_session_ctx, git_cfg, readback_lang="python")


@when("I push the branch from the VS Code terminal")
def push_vscode(page: Page, git_session_ctx: dict, git_cfg, _wb_git_cleanup_state: dict):
    _do_push(page, git_session_ctx, git_cfg, "python", _wb_git_cleanup_state)


@when("I create a branch and commit a file in the Positron session")
def branch_commit_positron(page: Page, git_session_ctx: dict, git_cfg):
    _do_branch_commit(page, git_session_ctx, git_cfg, readback_lang="r")


@when("I push the branch from the Positron session")
def push_positron(page: Page, git_session_ctx: dict, git_cfg, _wb_git_cleanup_state: dict):
    _do_push(page, git_session_ctx, git_cfg, "r", _wb_git_cleanup_state)


# ---------------------------------------------------------------------------
# RStudio Git pane steps
# ---------------------------------------------------------------------------

# Time for the R session to restart into the project and the Git tab to appear.
_TIMEOUT_PROJECT_OPEN = int(180_000 * timeout_scale())


def _remove_pane_credentials(page: Page, git_session_ctx: dict) -> None:
    """Remove the repo-local helper and token file if the scenario left them behind."""
    clone_dir = git_session_ctx.pop("credential_clone", None)
    url = git_session_ctx.get("credential_url")
    if not clone_dir or not url:
        return
    try:
        terminal_run(
            page, credential_helper_teardown(clone_dir, url), timeout=30_000, readback_lang="r"
        )
    except Exception:  # noqa: BLE001 - best-effort teardown: the session may already be gone
        pass


def _restore_save_workspace(page: Page, git_session_ctx: dict) -> None:
    """Put back the ``save_workspace`` preference that opening the project changed."""
    value = git_session_ctx.get("save_workspace")
    if value is None:
        return
    rstudio_eval(page, restore_save_workspace_expr(value))
    # Forgotten only once restored, so the finalizer tries again after a failure here.
    del git_session_ctx["save_workspace"]


@pytest.fixture
def _pane_cleanup(page: Page, git_session_ctx: dict):
    """Finalizer for what the Git pane scenario leaves behind, run before the page is torn down."""
    yield
    try:
        _restore_save_workspace(page, git_session_ctx)
    except Exception as exc:  # noqa: BLE001 - best-effort teardown: the session may be gone
        warn(
            "Could not restore the RStudio save_workspace preference "
            f"({git_session_ctx.get('save_workspace')!r}): {type(exc).__name__}"
        )
    _remove_pane_credentials(page, git_session_ctx)


@when("I create a branch that tracks the remote in the RStudio terminal")
def tracked_branch_rstudio(
    page: Page,
    git_session_ctx: dict,
    git_cfg,
    _wb_git_cleanup_state: dict,
    _pane_cleanup,
):
    """Clone if still deferred, then branch and push with upstream set for the pane's Push."""
    clone_dir = git_session_ctx["clone_dir"]
    branch = _make_branch_name()
    git_session_ctx["branch"] = branch
    q_clone_dir = shlex.quote(clone_dir)
    q_branch = shlex.quote(branch)
    # A scenario that supports pushing defers its clone to the first command that needs it.
    clone_command = git_session_ctx.pop("clone_command", None)
    # The clone has no credentials of its own, so it reads the token from the environment first.
    clone_prefix = (
        f"{credential_env_setup(git_cfg.token, git_cfg.clone_url)}{clone_command} && "
        if clone_command
        else ""
    )
    # Registered before the push so a later failure still leaves the branch to the safety net.
    _wb_git_cleanup_state["pending"].append((git_cfg.clone_url, git_cfg.token, branch))
    # The clone of a push scenario carries no credentials, and the Git pane's own Git calls run in
    # the session with no token in its environment, so the clone gets a repo-local helper.
    setup = credential_helper_setup(clone_dir, git_cfg.token, git_cfg.clone_url)
    # Marked before the command runs, so the finalizer removes the token file even if it fails.
    git_session_ctx["credential_clone"] = clone_dir
    git_session_ctx["credential_url"] = git_cfg.clone_url
    _git_terminal(
        page,
        "pane-branch",
        f"{clone_prefix}{setup} && cd {q_clone_dir} && git config user.email vip@posit.co && "
        f"git config user.name VIP && "
        # An empty repository leaves the new branch without a commit, and that cannot be pushed.
        f"git checkout -b {q_branch} && {{ git rev-parse -q --verify HEAD > /dev/null || "
        f"git commit -q --allow-empty -m 'vip seed commit'; }} && "
        f"GIT_TERMINAL_PROMPT=0 git push -u origin {q_branch}",
        # The command holds a clone and a push.
        timeout=2 * _TIMEOUT_GIT_NETWORK,
        readback_lang="r",
        token=git_cfg.token,
    )


@when("I open the cloned repository as an RStudio project")
def open_clone_as_project(page: Page, git_session_ctx: dict, git_cfg):
    """Open the clone as a project: the Git pane exists only for a session started in one."""
    with capture_on_failure(page, "open-project", token=git_cfg.token):
        # Remembered before the switch changes it, so the finalizer can restore it on a failure.
        git_session_ctx["save_workspace"] = rstudio_eval(page, READ_SAVE_WORKSPACE_EXPR)
        rstudio_eval(page, open_project_expr(git_session_ctx["clone_dir"]))
        wait_for_git_pane(page, _TIMEOUT_PROJECT_OPEN)
        _restore_save_workspace(page, git_session_ctx)


@when("I add a file to the project in the RStudio session")
def add_file_in_session(page: Page, git_session_ctx: dict, git_cfg):
    filename = f"vip_pane_{time.time_ns()}.txt"
    git_session_ctx["pane_file"] = filename
    path = f"{git_session_ctx['clone_dir']}/{filename}"
    with capture_on_failure(page, "add-file", token=git_cfg.token):
        rstudio_eval(page, f'writeLines("vip git pane test", "{path}")')


@when("I commit the file from the RStudio Git pane")
def commit_from_git_pane(page: Page, git_session_ctx: dict, git_cfg):
    message = f"vip git pane commit {time.time_ns()}"
    git_session_ctx["pane_message"] = message
    with capture_on_failure(page, "pane-commit", token=git_cfg.token):
        window = ReviewChangesWindow.open(page, TIMEOUT_DIALOG, token=git_cfg.token)
        git_session_ctx["review_window"] = window
        save_snapshot(page, "review-opened", token=git_cfg.token)
        window.show_changes(TIMEOUT_DIALOG)
        save_snapshot(page, "review-changes", token=git_cfg.token)
        window.stage(git_session_ctx["pane_file"], TIMEOUT_DIALOG)
        save_snapshot(page, "review-staged", token=git_cfg.token)
        window.commit(message, _TIMEOUT_GIT_NETWORK)
        save_snapshot(page, "review-committed", token=git_cfg.token)


@when("I push the commit from the RStudio Git pane")
def push_from_git_pane(page: Page, git_session_ctx: dict, git_cfg):
    with capture_on_failure(page, "pane-push", token=git_cfg.token):
        git_session_ctx["review_window"].push(_TIMEOUT_GIT_NETWORK)
        save_snapshot(page, "review-pushed", token=git_cfg.token)


@then("the remote branch holds the commit made in the Git pane")
def remote_has_pane_commit(page: Page, git_session_ctx: dict, git_cfg):
    clone_dir = shlex.quote(git_session_ctx["clone_dir"])
    branch = git_session_ctx["branch"]
    local = _git_terminal(
        page,
        "pane-log",
        f"cd {clone_dir} && git log -1 --format='%H %s'",
        readback_lang="r",
        token=git_cfg.token,
    ).strip()
    sha, _, subject = local.partition(" ")
    assert subject == git_session_ctx["pane_message"], (
        f"The latest commit in the clone is {subject!r}, not the message committed in the "
        f"Git pane ({git_session_ctx['pane_message']!r}). Output: {local!r}"
    )
    remote = _git_terminal(
        page,
        "pane-ls-remote",
        f"cd {clone_dir} && GIT_TERMINAL_PROMPT=0 "
        f"git ls-remote origin refs/heads/{shlex.quote(branch)}",
        timeout=_TIMEOUT_GIT_NETWORK,
        readback_lang="r",
        token=git_cfg.token,
    )
    assert sha in remote, (
        f"The remote branch {branch!r} does not point at the Git pane commit {sha}. "
        f"git ls-remote output: {remote!r}"
    )


# ---------------------------------------------------------------------------
# Verification Then steps
# ---------------------------------------------------------------------------


@then("the cloned repository directory exists")
def cloned_dir_exists(page: Page, git_session_ctx: dict):
    clone_dir = git_session_ctx["clone_dir"]
    if git_session_ctx.get("clone_dir_checked"):
        # The clone command tested the directory itself and fails the clone step without it.
        return
    assert file_exists(page, clone_dir, lang="r"), (
        f"Cloned repository directory {clone_dir!r} does not exist on the server. "
        "Check that git clone succeeded and the repository is accessible."
    )


@then("the pushed branch exists on the remote")
def pushed_branch_exists(git_session_ctx: dict, git_cfg):
    """Verify the branch is on the remote, from the ``git ls-remote`` stage of the push command."""
    branch = git_session_ctx["branch"]
    code, tail = git_session_ctx["stages"]["ls-remote"]
    assert code == 0, f"git ls-remote exited with status {code}: {redact(tail, git_cfg.token)}"
    assert branch in tail, (
        f"Branch {branch!r} not found in remote refs. "
        f"git ls-remote output: {redact(tail, git_cfg.token)!r}"
    )


# ---------------------------------------------------------------------------
# Cleanup Then steps (scenario-level, layer 1 of 2)
# ---------------------------------------------------------------------------


def _delete_branch_in_session(
    page: Page, git_session_ctx: dict, git_cfg, readback_lang: str
) -> str:
    """Delete the pushed branch from the clone's origin in the terminal; return the error or ""."""
    clone = git_session_ctx["clone_dir"]
    clone_dir = shlex.quote(clone)
    branch = shlex.quote(git_session_ctx["branch"])
    try:
        _git_terminal(
            page,
            "delete",
            f"cd {clone_dir} && GIT_TERMINAL_PROMPT=0 git push origin --delete {branch}; rc=$?; "
            f"{credential_helper_teardown(clone, git_session_ctx['credential_url'])}; exit $rc",
            timeout=_TIMEOUT_GIT_NETWORK,
            readback_lang=readback_lang,
            token=git_cfg.token,
        )
    except ExecError as exc:
        return str(exc)
    return ""


def _delete_remote_branch(
    page: Page,
    git_session_ctx: dict,
    git_cfg,
    readback_lang: str,
    _wb_git_cleanup_state: dict,
) -> None:
    """Delete the pushed branch from the remote via the terminal."""
    branch = git_session_ctx.get("branch")
    if not branch:
        return
    # Guard: never push-delete main or master
    if branch in ("main", "master"):
        raise AssertionError(
            f"Refusing to delete protected branch {branch!r}. "
            "Test branches must use the vip-<timestamp> naming convention."
        )
    stages = git_session_ctx.get("stages")
    if stages is None:
        # No push command ran (the Git pane scenario pushes through the IDE), so delete here.
        error = _delete_branch_in_session(page, git_session_ctx, git_cfg, readback_lang)
        if error:
            raise AssertionError(
                f"The remote branch {branch!r} was not deleted from the clone's terminal: {error}"
            )
        git_session_ctx.pop("credential_clone", None)
    else:
        # The delete ran as the last stage of the push command. If it did not succeed, the
        # branch stays registered for the session-level safety net and this step fails.
        problem = delete_problem(stages)
        if problem:
            raise AssertionError(
                redact(f"The remote branch {branch!r} was not deleted: {problem}", git_cfg.token)
            )

    # Mark as cleaned up so the session-level safety net skips this branch
    pending = _wb_git_cleanup_state.get("pending", [])
    _wb_git_cleanup_state["pending"] = [entry for entry in pending if entry[2] != branch]


@then("I delete the pushed branch from the RStudio terminal")
def delete_branch_rstudio(page: Page, git_session_ctx: dict, git_cfg, _wb_git_cleanup_state):
    _delete_remote_branch(page, git_session_ctx, git_cfg, "r", _wb_git_cleanup_state)


@then("I delete the pushed branch from the VS Code terminal")
def delete_branch_vscode(page: Page, git_session_ctx: dict, git_cfg, _wb_git_cleanup_state):
    _delete_remote_branch(page, git_session_ctx, git_cfg, "python", _wb_git_cleanup_state)


@then("I delete the pushed branch from the Positron session")
def delete_branch_positron(page: Page, git_session_ctx: dict, git_cfg, _wb_git_cleanup_state):
    _delete_remote_branch(page, git_session_ctx, git_cfg, "r", _wb_git_cleanup_state)
