"""Step definitions for Connect authentication tests."""

from __future__ import annotations

import uuid

import pytest
from playwright.sync_api import Browser
from pytest_bdd import scenario, then, when

from vip import attest
from vip.clients.connect_pages import LoginPage
from vip_tests.connect.conftest import (
    assert_authenticated,
    assert_not_authenticated,
    native_form_provider,
    starts_signed_out,
)


@scenario("test_auth.feature", "User can log in via the web UI")
def test_connect_login_ui():
    pass


@scenario("test_auth.feature", "Login with a wrong password is rejected")
def test_connect_login_wrong_password():
    pass


@scenario("test_auth.feature", "API key authentication works")
def test_connect_login_api():
    pass


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


@pytest.fixture
def page(
    request: pytest.FixtureRequest,
    browser: Browser,
    browser_context_args: dict,
    auth_provider: str,
):
    """Override the default page fixture for the login-form scenarios.

    Under password auth the browser must start logged out, so storage_state
    (injected by --interactive-auth / --headless-auth) is stripped; otherwise a
    pre-loaded session would pass the login check without the form being used.
    The wrong-password scenario is logged out under LDAP too. Other providers
    and tests keep storage_state.
    """
    strip_storage_state = starts_signed_out(request.node, auth_provider)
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


def _submit_login_form(page, username: str, password: str) -> None:
    page.fill(LoginPage.USERNAME, username)
    page.fill(LoginPage.PASSWORD, password)
    page.click(LoginPage.SUBMIT)
    page.wait_for_load_state("networkidle")


@when("a user navigates to the Connect login page")
def navigate_to_login(page, connect_url):
    page.goto(f"{connect_url}/__login__")


@when("enters valid credentials")
def enter_credentials(page, test_username, test_password, auth_provider, interactive_auth):
    if auth_provider == "password":
        if not test_username or not test_password:
            pytest.fail(
                "UI login test requires VIP_TEST_USERNAME and VIP_TEST_PASSWORD "
                "to be set when auth_provider is 'password'."
            )
        _submit_login_form(page, test_username, test_password)
        return
    if interactive_auth:
        # With --interactive-auth (or --headless-auth) the browser is already
        # authenticated via pre-loaded storage state. The login page will
        # redirect immediately — wait for the URL to leave /__login__ rather
        # than relying on networkidle, which can fire before a JS-triggered
        # redirect completes.
        page.wait_for_url(lambda url: "/__login__" not in url, timeout=10000)
        return
    attest.not_applicable(
        f"Login form not available for auth provider {auth_provider!r}. "
        "Pass --interactive-auth or --headless-auth to pre-load browser storage state."
    )


@when("enters a valid username with an incorrect password")
def enter_wrong_password(page, test_username, auth_provider):
    if not native_form_provider(auth_provider):
        attest.not_applicable(
            "A wrong-password login only applies to the password and LDAP providers, "
            f"not {auth_provider!r}."
        )
    if not test_username:
        pytest.fail("The wrong-password login test requires VIP_TEST_USERNAME to be set.")
    _submit_login_form(page, test_username, f"vip-wrong-{uuid.uuid4().hex}")


@then("the user is successfully authenticated")
def user_authenticated(page):
    assert_authenticated(page)


@then("the user is not authenticated")
def user_not_authenticated(page):
    assert_not_authenticated(page)


@then("the Connect dashboard is displayed")
def dashboard_displayed(page):
    # The dashboard should have loaded - check for common elements.
    page.wait_for_selector("body", timeout=10000)
    assert page.title(), "Page has no title after login"


@when("I request the current user via the API", target_fixture="api_user")
def request_current_user(connect_client):
    return connect_client.current_user()


@then("the API returns user information")
def api_returns_user(api_user):
    assert "username" in api_user, f"API response missing 'username': {api_user}"
    assert api_user["username"], "API returned empty username"
