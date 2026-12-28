"""Session-state waits, failure and timeout messages, and unproven-skip helpers."""

from __future__ import annotations

import logging
import os
import re
import time
import warnings
from typing import NoReturn
from urllib.parse import urlparse

from playwright.sync_api import Locator, Page, expect
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from vip import attest
from vip.clients.workbench_pages import Homepage, LoginPage
from vip_tests.workbench.pages import VSCodeSession
from vip_tests.workbench.timeouts import (
    _SESSION_POLL_INTERVAL,
    TERMINAL_SESSION_FAILURE_STATES,
    TIMEOUT_CLEANUP,
    TIMEOUT_DIALOG,
    TIMEOUT_IDE_LOAD,
    TIMEOUT_PAGE_LOAD,
    TIMEOUT_SESSION_START,
)

logger = logging.getLogger(__name__)


def _skip_workbench_session_unproven(
    *,
    auth_mode: str,
    workbench_auth_error: str | None,
    landed_url: str,
    idp_host: str | None = None,
) -> NoReturn:
    """Skip because a configured Workbench session could never be established.

    This is #596's case: the operator asked for Workbench explicitly, auth did
    not complete, and every browser test fell away. Reporting that as an
    ordinary skip is what let a fully unverified product exit 0, so it is
    raised as *unproven* -- the run stays green only under --allow-unproven.

    Contrast the ``sso_only`` skip further down ``_workbench_login``, which
    stays an ordinary skip on purpose: an SSO deployment genuinely has no
    password form to exercise, so that check is not applicable rather than
    unverified, and flagging it would fail every SSO deployment's own run.
    """
    attest.unproven(
        _workbench_session_skip_message(
            auth_mode=auth_mode,
            workbench_auth_error=workbench_auth_error,
            landed_url=landed_url,
            idp_host=idp_host,
        )
    )


def _workbench_session_skip_message(
    *,
    auth_mode: str,
    workbench_auth_error: str | None,
    landed_url: str,
    idp_host: str | None = None,
) -> str:
    """Build the skip text shown when storage state did not log Workbench in.

    Names the active auth mode's CLI flag, quotes any error captured by
    ``_authenticate_workbench`` during pre-test sign-in, and lists the
    next steps a user can take.  Prior versions said "Interactive auth
    storage state did not authenticate Workbench" regardless of which
    mode was active and without surfacing the underlying cause.

    When *auth_mode* is unknown (a caller forgot to thread the fixture
    through), the message names both ``--interactive-auth`` and
    ``--headless-auth`` so the reader isn't pointed at the wrong flag.

    *idp_host* names the identity provider when the deployment redirected
    sign-in off the Workbench origin entirely, so the reader knows the session
    expired at the IdP rather than looking for a Workbench sign-in page that
    was never rendered.
    """
    if auth_mode == "headless":
        flag = "--headless-auth"
    elif auth_mode == "interactive":
        flag = "--interactive-auth"
    else:
        flag = "--interactive-auth / --headless-auth"
    where = f"redirected to the {idp_host} sign-in page" if idp_host else "landed on login page"
    lines = [f"Workbench session not established by {flag} ({where}: {landed_url})."]
    if workbench_auth_error:
        lines.append(f"Pre-test auth reported: {workbench_auth_error}")
    lines.append(
        "Next steps: rerun with --vip-verbose to see the auth flow, "
        "confirm the OIDC provider issues a session valid for Workbench's domain, "
        "and check that the Workbench auth-sign-in page does not require interaction."
    )
    return " ".join(lines)


def assert_homepage_loaded(page: Page) -> None:
    """Assert that the Workbench homepage has fully loaded.

    Verifies the Posit logo and new-session button are both visible.
    Use .first for NEW_SESSION_BUTTON as there can be two instances.
    """
    expect(page.locator(Homepage.POSIT_LOGO)).to_be_visible(timeout=TIMEOUT_PAGE_LOAD)
    expect(page.locator(Homepage.NEW_SESSION_BUTTON).first).to_be_visible(timeout=TIMEOUT_PAGE_LOAD)


def assert_signed_out(page: Page) -> None:
    """Assert the browser is signed out: a login affordance shows and the homepage does not.

    Password deployments render the native form (``#username``); SSO/OIDC
    deployments render a "Sign in with <provider>" page that has no username
    field. Accept either affordance, and fall back to the login URL so the
    check is independent of the configured auth provider. The homepage logo must
    also be gone, so a page that merely shows a sign-in control while still
    authenticated cannot pass.
    """
    username = page.locator(LoginPage.USERNAME)
    sign_in_button = page.get_by_role("button", name=re.compile(r"sign in", re.IGNORECASE))
    try:
        username.or_(sign_in_button).wait_for(state="visible", timeout=TIMEOUT_PAGE_LOAD)
    except Exception:  # noqa: BLE001
        expect(page).to_have_url(re.compile(r"sign-in|login|auth"), timeout=TIMEOUT_PAGE_LOAD)
    assert not page.locator(Homepage.POSIT_LOGO).is_visible(), (
        "Workbench homepage is still visible after sign-out"
    )


def _session_failure_message(name: str, state: str, *, expected: str = "Active") -> str:
    """Build the error shown when a session reaches a terminal failure state.

    Replaces the opaque "Locator expected to be visible" timeout with a
    message that names the session, the terminal state observed, the state
    that was *expected*, and the likely cause — so the reader knows the
    deployment (not the test) could not reach the expected state.

    ``expected`` defaults to ``"Active"`` (the launch path).  For other
    targets (e.g. ``"Suspended"``) the cause is phrased as an abnormal exit
    rather than a failed launch, since the session did start before exiting.
    """
    if expected == "Active":
        cause = (
            "Workbench could not launch the session (abnormal exit). Verify the "
            "deployment can launch sessions: check the launcher, the session image, "
            "and available CPU/memory/quota."
        )
    else:
        cause = (
            "the session abnormally exited before reaching that state. Verify the "
            "deployment can suspend and resume sessions, and has available "
            "CPU/memory/quota."
        )
    return f"Session {name!r} reached terminal state {state!r} instead of {expected} — {cause}"


def _session_timeout_message(
    session_name: str, target_state: str, timeout_s: int, worker_count: int
) -> str:
    """Build the message shown when a session never reaches *target_state* before timeout.

    When running across multiple xdist workers (*worker_count* > 1), several sessions
    launch at once; a capacity-limited deployment can leave some stuck in a non-terminal
    "Starting" state. In that case, append a hint pointing at concurrent-session capacity
    so the failure is actionable rather than opaque.
    """
    base = (
        f"Session {session_name!r} did not reach {target_state} within {timeout_s}s "
        f"(no {target_state} or terminal status detected)."
    )
    if worker_count > 1:
        base += (
            f" This run used {worker_count} parallel workers, so multiple sessions were "
            "launching at once; if the deployment has limited concurrent-session capacity, "
            "sessions can stay in 'Starting' until they time out. Try reducing parallelism "
            "(e.g. a lower pytest -n) or verify the deployment/launcher can start that many "
            "sessions concurrently."
        )
    return base


def format_capacity_failure(total: int, failures: list[str], reasons: list[str]) -> str:
    """Build the aggregated failure for the session-capacity scenario.

    Reports how many sessions reached Active and which profiles failed, then
    appends each per-session diagnostic captured from
    :func:`wait_for_session_active`.  Keeping the reasons means an aggregated
    capacity failure still names the terminal state (e.g. ``Failed``) and its
    likely cause, instead of collapsing to a bare profile list.
    """
    passed = total - len(failures)
    lines = [f"{passed}/{total} sessions reached Active. Failed profiles: {', '.join(failures)}"]
    lines.extend(reasons)
    return "\n".join(lines)


def _visible_terminal_state(page: Page, session_name: str, *, target_state: str) -> str | None:
    """Return the terminal failure state currently shown for *session_name*, or None.

    Checks each state in :data:`TERMINAL_SESSION_FAILURE_STATES` (skipping
    *target_state*, the state we are waiting to reach) and returns the first
    whose status badge is visible.
    """
    for state in TERMINAL_SESSION_FAILURE_STATES:
        if state == target_state:
            continue
        loc = page.locator(Homepage.session_row_status(session_name, state))
        if loc.count() > 0 and loc.first.is_visible():
            return state
    return None


def raise_if_session_failed(page: Page, session_name: str, *, expected: str) -> None:
    """Fail fast if *session_name* is currently in a terminal failure state.

    Raises ``AssertionError`` with an actionable message (naming the terminal
    state observed and the *expected* state) when a session has abnormally
    exited, so waiters and reload loops surface a clear cause instead of
    waiting out their budget and emitting an opaque
    "Locator expected to be visible" error.  No-op otherwise.
    """
    failed_state = _visible_terminal_state(page, session_name, target_state=expected)
    if failed_state is not None:
        raise AssertionError(
            _session_failure_message(session_name, failed_state, expected=expected)
        )


def _wait_for_session_state(
    page: Page, session_name: str, target_state: str, *, timeout: int
) -> Locator:
    """Wait until *session_name* reaches *target_state*, failing fast on terminal states.

    Polls the session row for ``target_state``.  If the session instead
    reaches a terminal failure state (see :data:`TERMINAL_SESSION_FAILURE_STATES`),
    raises ``AssertionError`` immediately with an actionable message rather
    than waiting out the full ``timeout`` and emitting an opaque
    "Locator expected to be visible" error.

    Returns the session row locator so callers can chain further actions.
    """
    row = page.locator(Homepage.session_row(session_name))
    expect(row).to_be_visible(timeout=TIMEOUT_PAGE_LOAD)

    target = page.locator(Homepage.session_row_status(session_name, target_state))

    def _target_now() -> bool:
        return target.count() > 0 and target.first.is_visible()

    deadline = time.monotonic() + timeout / 1000
    while time.monotonic() < deadline:
        if _target_now():
            return row
        raise_if_session_failed(page, session_name, expected=target_state)
        page.wait_for_timeout(_SESSION_POLL_INTERVAL)

    # Final check — the status may have flipped in the last poll interval.
    if _target_now():
        return row
    raise_if_session_failed(page, session_name, expected=target_state)
    worker_count = int(os.environ.get("PYTEST_XDIST_WORKER_COUNT", "1") or "1")
    raise AssertionError(
        _session_timeout_message(session_name, target_state, timeout // 1000, worker_count)
    )


def wait_for_session_active(
    page: Page, session_name: str, *, timeout: int = TIMEOUT_SESSION_START
) -> Locator:
    """Wait until *session_name* reaches Active, failing fast on terminal states.

    Returns the session row locator so callers can chain further actions
    (e.g. clicking the session's join link).
    """
    return _wait_for_session_state(page, session_name, "Active", timeout=timeout)


def wait_for_session_suspended(
    page: Page, session_name: str, *, timeout: int = TIMEOUT_CLEANUP
) -> Locator:
    """Wait until *session_name* reaches Suspended, failing fast on terminal states.

    The suspend counterpart to :func:`wait_for_session_active`.  If the session
    abnormally exits (terminal "Failed") instead of suspending, raises
    ``AssertionError`` immediately with an actionable message naming the
    abnormal exit, rather than waiting out ``timeout`` and emitting an opaque
    "Locator expected to be visible" error.
    """
    return _wait_for_session_state(page, session_name, "Suspended", timeout=timeout)


def _navigated_into_session(url: str) -> bool:
    """Return True if *url* is inside a session, not the homepage.

    Workbench's homepage is itself served under a "/s/<id>/" URL (its
    "workspaces" view), so a bare "/s/" check can't tell the two apart. A
    real session URL has no "workspaces" segment after the id.
    """
    segments = [s for s in urlparse(url).path.split("/") if s]
    if len(segments) < 2 or segments[0] != "s":
        return False
    return "workspaces" not in segments


def _wait_for_session_active_reloading(
    page: Page, session_name: str, *, timeout: int, reload_interval: int
) -> None:
    """Reload the homepage until *session_name* shows Active or the browser enters a session.

    The homepage does not poll after a resume, so a plain locator wait never
    sees Suspended -> Active. Returns early when the URL is already inside a
    session (some Workbench versions navigate on Launch).
    """
    active = page.locator(Homepage.session_row_status(session_name, "Active"))
    deadline = time.monotonic() + timeout / 1000
    while True:
        window_end = time.monotonic() + reload_interval / 1000
        while True:
            if _navigated_into_session(page.url):
                return
            if active.count() > 0 and active.first.is_visible():
                return
            raise_if_session_failed(page, session_name, expected="Active")
            if time.monotonic() >= window_end:
                break
            page.wait_for_timeout(_SESSION_POLL_INTERVAL)
        if time.monotonic() >= deadline:
            worker_count = int(os.environ.get("PYTEST_XDIST_WORKER_COUNT", "1") or "1")
            raise AssertionError(
                _session_timeout_message(session_name, "Active", timeout // 1000, worker_count)
            )
        page.reload(timeout=TIMEOUT_PAGE_LOAD)
        page.locator(Homepage.POSIT_LOGO).wait_for(state="visible", timeout=TIMEOUT_PAGE_LOAD)


def _click_join_and_wait(page: Page, link: Locator, navigation_timeout: int) -> bool:
    """Click *link* and return True once the URL is inside a session.

    The click does not wait for navigations (that wait is what timed out under
    CI load); the URL wait is explicit instead.
    """
    try:
        link.click(no_wait_after=True, timeout=TIMEOUT_DIALOG)
        page.wait_for_url(_navigated_into_session, timeout=navigation_timeout)
    except PlaywrightTimeoutError:
        return False
    return True


def _reload_homepage_and_click_join(page: Page, link: Locator, navigation_timeout: int) -> bool:
    """Load the homepage again, then click *link*; return True once inside the session.

    Workbench 2026.12 sometimes never answers the first request for an Active session's
    page. Playwright holds a second click until that navigation finishes, so the page has
    to abandon it first; a new request is then answered.
    """
    try:
        page.goto(page.url, wait_until="commit", timeout=navigation_timeout)
    except PlaywrightTimeoutError:
        return False
    return _click_join_and_wait(page, link, navigation_timeout)


def join_session(
    page: Page,
    session_name: str,
    *,
    reload: bool = False,
    timeout: int = TIMEOUT_SESSION_START,
    reload_interval: int = 5000,
    navigation_timeout: int = TIMEOUT_PAGE_LOAD,
) -> None:
    """Wait for *session_name* to be Active, join it, and confirm the browser is inside it.

    Reloads the homepage and retries the click once (with a visible warning) if the
    browser stays on the homepage, then raises ``AssertionError`` naming the page URL and every open
    tab. Pass ``reload=True`` after a resume, where the homepage does not
    refresh itself. Returns immediately if the browser is already inside a
    session.
    """
    if _navigated_into_session(page.url):
        return
    if reload:
        _wait_for_session_active_reloading(
            page, session_name, timeout=timeout, reload_interval=reload_interval
        )
        if _navigated_into_session(page.url):
            return
        row = page.locator(Homepage.session_row(session_name))
    else:
        row = wait_for_session_active(page, session_name, timeout=timeout)
    link = row.locator(Homepage.join_link(session_name))
    try:
        link.wait_for(state="visible", timeout=TIMEOUT_DIALOG)
    except PlaywrightTimeoutError as exc:
        raise AssertionError(
            f"The join link for {session_name!r} never became visible on the Active "
            f"session row; page url={page.url}"
        ) from exc

    if _click_join_and_wait(page, link, navigation_timeout):
        return
    message = (
        f"Join link for {session_name!r} did not navigate into the session within "
        f"{navigation_timeout}ms; reloading the homepage and retrying the click once "
        f"(page url={page.url})"
    )
    warnings.warn(message, stacklevel=2)
    logger.warning(message)
    if _navigated_into_session(page.url) or _reload_homepage_and_click_join(
        page, link, navigation_timeout
    ):
        return
    raise AssertionError(
        f"Clicked the join link for {session_name!r} twice but the browser never "
        f"entered the session; page url={page.url}, "
        f"open tabs={[p.url for p in page.context.pages]}"
    )


def wait_for_vscode_load(page: Page) -> None:
    """Wait for the VS Code workbench to render inside a joined session.

    A timeout means VS Code is not installed or not usable on this deployment, so
    the check is not applicable. Any other Playwright error is a real failure and
    propagates.
    """
    try:
        page.locator(VSCodeSession.WORKBENCH).wait_for(state="visible", timeout=TIMEOUT_IDE_LOAD)
    except PlaywrightTimeoutError:
        attest.not_applicable(
            "VS Code did not load within timeout — "
            "the IDE may not be installed on this Workbench instance"
        )
