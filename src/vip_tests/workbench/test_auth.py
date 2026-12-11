"""Step definitions for Workbench authentication tests."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, Page, expect
from pytest_bdd import given, scenario, then, when

from vip import attest
from vip.clients.workbench_pages import Homepage
from vip.plugin import _auth_session_key
from vip_tests.workbench.barrier import SIGNOUT_BARRIER_TIMEOUT, wait_for_other_workers
from vip_tests.workbench.conftest import (
    TIMEOUT_DIALOG,
    assert_homepage_loaded,
    assert_signed_out,
    assert_wrong_password_rejected,
    native_form_provider,
    restore_shared_session,
    starts_signed_out,
    workbench_login,
)

# Both scenarios carry their own order mark rather than sharing a module-level
# one: they must run at opposite ends of the suite, and stacking a per-function
# mark on top of a module-level `pytestmark` leaves which one wins up to
# pytest-order's mark resolution. Explicit beats inherited here.
_LOGIN_ORDER = 10

# Sign-out is the one Workbench scenario that destroys shared state: under
# --interactive-auth / --headless-auth every scenario authenticates as the same
# account, so signing out ends the session all of them (and the cached auth
# session on disk) are using. Inheriting the module's order(10) -- the earliest
# mark in the whole Workbench suite -- ran it before nearly everything else,
# while sibling xdist workers were mid-test. Order it last instead, and have it
# put the session back afterwards (see restore_shared_session in conftest).
_SIGNOUT_ORDER = 95


@pytest.mark.order(_LOGIN_ORDER)
@scenario("test_auth.feature", "User can log in to Workbench via the web UI")
def test_workbench_login():
    pass


# Right after the login scenario, so a wrong password is tried before any other
# scenario has a reason to sign this account in.
@pytest.mark.order(_LOGIN_ORDER + 1)
@scenario("test_auth.feature", "Sign-in with a wrong password is rejected")
def test_workbench_rejects_wrong_password():
    pass


@pytest.mark.order(_SIGNOUT_ORDER)
@scenario("test_auth.feature", "User can sign out of Workbench")
def test_workbench_signout():
    pass


@pytest.fixture
def _other_workers_finished(request: pytest.FixtureRequest) -> None:
    """Under a shared auth session, wait until no other xdist worker can still be using it.

    Workbench sign-out revokes every cookie the account holds, not just this browser's.
    """
    if request.config.stash.get(_auth_session_key, None) is None:
        return
    waiting = wait_for_other_workers(request.config, SIGNOUT_BARRIER_TIMEOUT)
    if waiting:
        attest.unproven(
            f"Workers {', '.join(waiting)} were still running after "
            f"{SIGNOUT_BARRIER_TIMEOUT:.0f}s; signing out would end the session they share. "
            "Raise VIP_SIGNOUT_BARRIER_TIMEOUT or rerun this scenario with -n 0."
        )


@pytest.fixture
def _restore_session_after_signout(page: Page, workbench_url: str):
    """Put the shared Workbench session back after the sign-out scenario."""
    yield
    import time as _t  # TEMP-DEBUG
    _s = _t.monotonic()
    _ok = restore_shared_session(page, workbench_url)
    import logging as _l  # TEMP-DEBUG
    _l.getLogger("vip.tmp").warning("TIMING restore=%.1fs ok=%s url=%s", _t.monotonic() - _s, _ok, page.url)


@pytest.fixture
def page(
    request: pytest.FixtureRequest,
    browser: Browser,
    browser_context_args: dict,
    auth_provider: str,
):
    """Override the default page fixture for the login-form scenarios.

    The login and wrong-password scenarios must genuinely exercise the password login form, so
    under password auth it needs a *logged-out* context: storage_state
    (injected by --interactive-auth / --headless-auth) is stripped. Under
    SSO/OIDC, storage_state instead carries the pre-loaded IdP session that
    workbench_login's silent SSO round-trip depends on, so it must stay --
    stripping it would leave the browser with no IdP session to reuse. Every
    other test in this module — notably the sign-out scenario — must stay
    *logged in* via that session regardless of auth provider, so they keep
    storage_state too.

    All other context args (TLS, CA bundle, etc.) are preserved so this page
    behaves consistently with the rest of the suite. The autouse
    _cleanup_sessions fixture in workbench/cleanup.py uses this same page,
    keeping cleanup and execution in the same context.
    """
    strip_storage_state = starts_signed_out(request.node.name, auth_provider)
    args = {
        k: v
        for k, v in browser_context_args.items()
        if not (strip_storage_state and k == "storage_state")
    }
    context = browser.new_context(**args)
    pg = context.new_page()
    try:
        yield pg
    finally:
        context.close()


@given("Workbench is accessible at the configured URL")
def workbench_accessible(workbench_client):
    assert workbench_client is not None, "Workbench client not configured"
    status = workbench_client.health()
    assert status < 400, f"Workbench health-check returned HTTP {status}"


@when("a user navigates to the Workbench login page and enters valid credentials")
def navigate_and_login(
    page: Page,
    workbench_url: str,
    test_username: str,
    test_password: str,
    auth_provider: str,
    interactive_auth: bool,
    auth_mode: str,
    workbench_auth_error: str | None,
):
    """Log in using password auth form, or the real SSO round-trip under SSO/OIDC."""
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


@when("a user enters a valid username with an incorrect password on the Workbench login page")
def enter_wrong_password(
    page: Page, workbench_url: str, test_username: str, test_password: str, auth_provider: str
):
    if not native_form_provider(auth_provider):
        attest.not_applicable(
            "A wrong-password sign-in only applies to the password and LDAP providers, "
            f"not {auth_provider!r}."
        )
    if not test_username or not test_password:
        pytest.fail(
            "The wrong-password sign-in test requires VIP_TEST_USERNAME and "
            "VIP_TEST_PASSWORD to be set."
        )
    assert_wrong_password_rejected(page, workbench_url, test_username, test_password)


@then("Workbench rejects the sign-in")
def sign_in_rejected():
    """The When step fails if the homepage appeared; reaching here means the error panel did."""


@then("the Workbench homepage is displayed")
def homepage_displayed(page: Page):
    assert_homepage_loaded(page)


@then("the current user element is visible and non-empty in the header")
def current_user_displayed(page: Page):
    current_user = page.locator(Homepage.CURRENT_USER)
    expect(current_user).to_be_visible(timeout=TIMEOUT_DIALOG)
    expect(current_user).not_to_be_empty(timeout=TIMEOUT_DIALOG)


# ---------------------------------------------------------------------------
# Sign-out steps
# ---------------------------------------------------------------------------


@when("I sign out of Workbench")
def sign_out(page: Page, _other_workers_finished, _restore_session_after_signout):
    """Click the sign-out button on the Workbench homepage.

    Tries the legacy ``#signOutBtn`` first; on newer Workbench versions the
    sign-out form is not rendered until the user menu is opened, so click the
    current-user button to reveal it before submitting.
    """
    old_btn = page.locator(Homepage.SIGN_OUT_BTN_OLD)
    if old_btn.is_visible():
        old_btn.click()
    else:
        page.locator(Homepage.CURRENT_USER).click()
        sign_out_form = page.locator(Homepage.SIGN_OUT_FORM)
        expect(sign_out_form).to_be_visible(timeout=TIMEOUT_DIALOG)
        submit = sign_out_form.locator("button, input[type='submit'], a")
        if submit.count() > 0:
            submit.first.click()
        else:
            # The form renders as the menu entry itself with no submit
            # control inside it; submit it directly to fire the sign-out POST.
            sign_out_form.evaluate("form => form.submit()")


@then("I am redirected to the Workbench login page")
def redirected_to_login_page(page: Page):
    assert_signed_out(page)
