"""Negative cases for the authentication checks: each must be able to fail.

An auth check that passes against an open endpoint, a login redirect or a
still-signed-in browser proves nothing (#606). These tests feed the assertion
helpers behind the auth scenarios the state a broken deployment would produce
and require them to fail.
"""

from __future__ import annotations

import httpx
import pytest

from vip.http_semantics import assert_authenticated_ok, assert_unauthenticated_rejected
from vip_tests.workbench.conftest import assert_signed_out, workbench_login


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
