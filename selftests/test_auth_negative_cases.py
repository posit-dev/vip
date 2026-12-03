"""Negative cases for the authentication checks: each must be able to fail.

An auth check that passes against an open endpoint, a login redirect or a
still-signed-in browser proves nothing (#606). These tests feed the assertion
helpers behind the auth scenarios the state a broken deployment would produce
and require them to fail.
"""

from __future__ import annotations

import httpx
import pytest
from _pytest.outcomes import Skipped
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from vip.attest import UNPROVEN_SENTINEL
from vip.http_semantics import assert_authenticated_ok, assert_unauthenticated_rejected
from vip_tests.workbench.conftest import (
    assert_signed_out,
    assert_wrong_password_rejected,
    native_form_provider,
    starts_signed_out,
    workbench_login,
)


def _resp(status: int, location: str | None = None) -> httpx.Response:
    headers = {"location": location} if location else {}
    return httpx.Response(
        status, headers=headers, request=httpx.Request("GET", "https://x.example.com/__api__/y")
    )


class TestUnauthenticatedRejected:
    @pytest.mark.parametrize("status", [200, 204, 301, 302, 404, 500, 502])
    def test_non_denials_fail(self, status):
        with pytest.raises(AssertionError, match=str(status)):
            assert_unauthenticated_rejected(_resp(status))

    def test_same_host_login_redirect_fails(self):
        with pytest.raises(AssertionError):
            assert_unauthenticated_rejected(_resp(302, "https://x.example.com/__login__"))

    @pytest.mark.parametrize("status", [401, 403])
    def test_denials_pass(self, status):
        assert_unauthenticated_rejected(_resp(status))

    def test_404_only_counts_where_the_caller_allows_it(self):
        assert_unauthenticated_rejected(_resp(404), accepted=(401, 403, 404))
        with pytest.raises(AssertionError):
            assert_unauthenticated_rejected(_resp(200), accepted=(401, 403, 404))


class TestAuthenticatedOk:
    @pytest.mark.parametrize("status", [301, 302, 307, 400, 401, 403, 404, 500])
    def test_anything_but_2xx_fails(self, status):
        with pytest.raises(AssertionError, match=str(status)):
            assert_authenticated_ok(_resp(status, "https://x.example.com/__login__"))

    @pytest.mark.parametrize("status", [200, 204])
    def test_2xx_passes(self, status):
        assert_authenticated_ok(_resp(status))


class _Loc:
    def __init__(self, visible: bool):
        self._visible = visible

    @property
    def first(self):
        return self

    def is_visible(self) -> bool:
        return self._visible

    def wait_for(self, *, state=None, timeout=None):
        return None

    def or_(self, other):
        return _Loc(self._visible or other._visible)


class _SignOutPage:
    def __init__(self, *, logo_visible: bool):
        self.url = "https://wb.example.com/auth-sign-in"
        self._logo = logo_visible

    def locator(self, selector):
        from vip.clients.workbench_pages import Homepage

        return _Loc(self._logo if selector == Homepage.POSIT_LOGO else True)

    def get_by_role(self, role, name=None):
        return _Loc(True)


class TestSignedOut:
    def test_still_authenticated_page_fails(self):
        with pytest.raises(AssertionError, match="still visible"):
            assert_signed_out(_SignOutPage(logo_visible=True))

    def test_signed_out_page_passes(self):
        assert_signed_out(_SignOutPage(logo_visible=False))


class _Text(_Loc):
    def text_content(self):
        return "Incorrect or invalid credentials"


class _RejectedLoginPage:
    """A password form whose submit is answered with the error panel, never the homepage."""

    url = "https://wb.example.com/auth-sign-in"

    def __init__(self):
        self.filled: list[tuple[str, str]] = []

    def goto(self, *a, **k):
        pass

    def wait_for_load_state(self, *a, **k):
        pass

    def locator(self, selector):
        from vip.clients.workbench_pages import Homepage, LoginPage

        if selector == Homepage.POSIT_LOGO:
            return _Loc(False)
        if selector == LoginPage.ERROR_TEXT:
            return _Text(True)
        return _Loc(True) if selector != LoginPage.STAY_SIGNED_IN else _Loc(False)

    def get_by_role(self, role, name=None):
        return _Loc(True)

    def fill(self, selector, value):
        self.filled.append((selector, value))

    def click(self, selector):
        pass


def test_password_login_with_rejected_credentials_fails():
    page = _RejectedLoginPage()
    with pytest.raises(AssertionError, match="Login failed: Incorrect or invalid credentials"):
        workbench_login(
            page, "https://wb.example.com", "user", "wrong", max_retries=1, retry_delay=0
        )
    assert ("#password", "wrong") in page.filled


class _WrongPasswordPage:
    """A Workbench sign-in page answering each submit with the next scripted outcome.

    Each outcome is "homepage" (signed in), "no-form" (no username field),
    "no-response" (nothing appears after submit), or the text the error panel
    shows. Locators read the page state when queried, as Playwright's do, so a
    locator taken before the submit sees its result.
    """

    url = "https://wb.example.com/auth-sign-in"

    def __init__(self, outcomes: list[str]):
        self._outcomes = list(outcomes)
        self._shown: str | None = None
        self.submits = 0
        self.filled: list[tuple[str, str]] = []

    def goto(self, *a, **k):
        self._shown = None

    def wait_for_load_state(self, *a, **k):
        pass

    def fill(self, selector, value):
        self.filled.append((selector, value))

    def click(self, selector):
        self.submits += 1
        self._shown = self._outcomes.pop(0)

    def locator(self, selector):
        from vip.clients.workbench_pages import Homepage, LoginPage

        if selector == Homepage.POSIT_LOGO:
            return _LazyLoc(lambda: self._shown == "homepage")
        if selector == LoginPage.ERROR_PANEL:
            return _LazyLoc(lambda: self._shown not in (None, "homepage", "no-response"))
        if selector == LoginPage.ERROR_TEXT:
            return _ErrorText(lambda: self._shown or "")
        if selector == LoginPage.USERNAME:
            return _LazyLoc(lambda: not self._outcomes or self._outcomes[0] != "no-form")
        return _LazyLoc(lambda: True)


class _LazyLoc:
    def __init__(self, visible):
        self._visible = visible

    def is_visible(self) -> bool:
        return self._visible()

    def wait_for(self, *, state=None, timeout=None):
        if not self._visible():
            raise PlaywrightTimeoutError("not visible")

    def or_(self, other):
        return _LazyLoc(lambda: self._visible() or other._visible())


class _ErrorText:
    def __init__(self, text):
        self._text = text

    def text_content(self):
        return self._text()


_REJECTED = "Error: Incorrect or invalid username/password"
_THROTTLED = "Error: Temporary server error, please try again"


class TestWrongPasswordRejected:
    def test_credentials_error_passes(self):
        page = _WrongPasswordPage([_REJECTED])
        assert_wrong_password_rejected(page, "https://wb.example.com", "u")
        assert page.submits == 1
        password = dict(page.filled)["#password"]
        assert password.startswith("vip-wrong-")

    def test_signed_in_with_wrong_password_fails(self):
        page = _WrongPasswordPage(["homepage"])
        with pytest.raises(AssertionError, match="signed 'u' in with a wrong password"):
            assert_wrong_password_rejected(page, "https://wb.example.com", "u")

    def test_throttle_error_is_retried_not_counted_as_a_rejection(self):
        page = _WrongPasswordPage([_THROTTLED, _REJECTED])
        assert_wrong_password_rejected(page, "https://wb.example.com", "u", retry_delay=0)
        assert page.submits == 2

    def test_throttle_then_signed_in_still_fails(self):
        page = _WrongPasswordPage([_THROTTLED, "homepage"])
        with pytest.raises(AssertionError, match="wrong password"):
            assert_wrong_password_rejected(page, "https://wb.example.com", "u", retry_delay=0)

    @pytest.mark.parametrize("error", ["Error: Unable to connect to service", ""])
    def test_any_other_error_is_unproven_not_a_rejection(self, error):
        page = _WrongPasswordPage([error])
        with pytest.raises(Skipped, match="not an invalid-credentials error") as skip:
            assert_wrong_password_rejected(page, "https://wb.example.com", "u")
        assert skip.value.msg.startswith(UNPROVEN_SENTINEL)

    def test_no_response_after_submit_is_unproven_not_a_failure(self):
        page = _WrongPasswordPage(["no-response"])
        with pytest.raises(Skipped, match="neither an error nor the homepage") as skip:
            assert_wrong_password_rejected(page, "https://wb.example.com", "u")
        assert skip.value.msg.startswith(UNPROVEN_SENTINEL)

    def test_throttled_every_time_is_unproven(self):
        page = _WrongPasswordPage([_THROTTLED] * 3)
        with pytest.raises(Skipped, match="throttle") as skip:
            assert_wrong_password_rejected(page, "https://wb.example.com", "u", retry_delay=0)
        assert skip.value.msg.startswith(UNPROVEN_SENTINEL)
        assert page.submits == 3

    def test_no_password_form_is_unproven(self):
        page = _WrongPasswordPage(["no-form"])
        with pytest.raises(Skipped, match="No Workbench password form"):
            assert_wrong_password_rejected(page, "https://wb.example.com", "u")
        assert page.submits == 0


@pytest.mark.parametrize(
    ("test_name", "provider", "expected"),
    [
        ("test_workbench_rejects_wrong_password[chromium]", "password", True),
        ("test_workbench_rejects_wrong_password[chromium]", "ldap", True),
        ("test_workbench_rejects_wrong_password[chromium]", "oidc", False),
        ("test_workbench_login[chromium]", "password", True),
        # Under LDAP the login scenario keeps the pre-loaded session it relies on.
        ("test_workbench_login[chromium]", "ldap", False),
        ("test_workbench_signout[chromium]", "password", False),
    ],
)
def test_which_auth_scenarios_start_signed_out(test_name, provider, expected):
    assert starts_signed_out(test_name, provider) is expected


@pytest.mark.parametrize(
    ("provider", "expected"), [("password", True), ("ldap", True), ("saml", False)]
)
def test_ldap_counts_as_a_native_password_form(provider, expected):
    assert native_form_provider(provider) is expected
