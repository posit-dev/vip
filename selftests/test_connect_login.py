"""Selftests for the Connect login assertions (issue #606).

The old check passed on any page that was not `/__login__`, which Connect's
login redirect satisfies before a credential is submitted. These pin that the
new checks tell a logged-in dashboard from an unauthenticated one.

No real browser is used: a tiny Page double models the dashboard.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from vip.clients.connect_pages import Dashboard, LoginPage
from vip_tests.connect.conftest import (
    assert_authenticated,
    assert_not_authenticated,
    native_form_provider,
    starts_signed_out,
)


class _FakeLocator:
    def __init__(self, visible: bool):
        self._visible = visible

    def is_visible(self) -> bool:
        return self._visible

    def wait_for(self, *, state=None, timeout=None):
        if not self._visible:
            raise PlaywrightTimeoutError("locator not visible")


class _FakePage:
    """A Connect page: *logged_in* shows the account menu, *login_form* shows the form."""

    def __init__(self, *, logged_in: bool, login_form: bool):
        self.url = "https://connect.example.com/connect/#/login"
        self._visible = {Dashboard.CURRENT_USER: logged_in, LoginPage.FORM: login_form}

    def locator(self, selector):
        return _FakeLocator(self._visible.get(selector, False))


class _FakeNode:
    def __init__(self, name: str, originalname: str):
        self.name = name
        self.originalname = originalname


@pytest.mark.parametrize(
    ("originalname", "provider", "expected"),
    [
        ("test_connect_login_ui", "password", True),
        ("test_connect_login_wrong_password", "password", True),
        ("test_connect_login_wrong_password", "ldap", True),
        ("test_connect_login_wrong_password", "oidc", False),
        ("test_connect_login_ui", "ldap", False),
        ("test_connect_login_ui", "oidc", False),
        ("test_connect_login_api", "password", False),
    ],
)
def test_which_connect_scenarios_start_signed_out(originalname, provider, expected):
    node = _FakeNode(f"{originalname}[chromium]", originalname)
    assert starts_signed_out(node, provider) is expected


@pytest.mark.parametrize(
    ("provider", "expected"), [("password", True), ("ldap", True), ("oidc", False), ("saml", False)]
)
def test_ldap_counts_as_a_native_password_form(provider, expected):
    assert native_form_provider(provider) is expected


def test_unauthenticated_login_page_is_not_authenticated():
    # The state right after Connect's /__login__ redirect, before any credential.
    page = _FakePage(logged_in=False, login_form=True)
    with pytest.raises(AssertionError, match="not authenticated"):
        assert_authenticated(page)


def test_dashboard_with_account_menu_is_authenticated():
    assert_authenticated(_FakePage(logged_in=True, login_form=False))


def test_rejected_login_passes_the_negative_check():
    assert_not_authenticated(_FakePage(logged_in=False, login_form=True))


def test_accepted_login_fails_the_negative_check():
    with pytest.raises(AssertionError, match="login was accepted"):
        assert_not_authenticated(_FakePage(logged_in=True, login_form=False))


def test_blank_page_fails_the_negative_check():
    # No account menu and no login form: a rejection would leave the form up.
    with pytest.raises(AssertionError, match="login form is gone"):
        assert_not_authenticated(_FakePage(logged_in=False, login_form=False))
