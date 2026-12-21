"""Workbench sign-in through its own login form under password and LDAP auth (#808).

With an IdP, Workbench reuses the session the browser got at the IdP. With a native
form there is no such session, so --headless-auth must sign in to Workbench itself
after Connect, or every Workbench scenario skips as unproven.
"""

from __future__ import annotations

from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from playwright.sync_api import Error as PlaywrightError

from vip import auth as auth_mod
from vip.auth import start_headless_auth
from vip.auth.workbench import _login_workbench_form
from vip.errors import AuthTimeoutError

WB = "http://wb.example.com:8787"


def _page(*urls: str) -> MagicMock:
    """A page whose ``url`` yields *urls* in turn, then repeats the last."""
    page = MagicMock()
    seq = list(urls)
    type(page).url = PropertyMock(side_effect=lambda: seq.pop(0) if len(seq) > 1 else seq[0])
    return page


class TestLoginWorkbenchForm:
    def test_fills_the_form_and_waits_for_the_homepage(self):
        page = _page(f"{WB}/auth-sign-in?appUri=%2F")
        with (
            patch("vip.auth.workbench._fill_product_login") as fill,
            patch("vip.auth.workbench._wait_for_product_redirect") as wait,
        ):
            assert _login_workbench_form(page, WB, "user", "pw", provider="ldap") is None

        page.goto.assert_called_once_with(WB)
        fill.assert_called_once_with(page, "user", "pw")
        wait.assert_called_once_with(page, WB, provider="ldap")

    def test_an_existing_session_is_left_alone(self):
        page = _page(f"{WB}/")
        with (
            patch("vip.auth.workbench._fill_product_login") as fill,
            patch("vip.auth.workbench._wait_for_product_redirect") as wait,
        ):
            assert _login_workbench_form(page, WB, "user", "pw") is None

        fill.assert_not_called()
        wait.assert_not_called()

    def test_a_rejected_sign_in_is_returned_as_a_reason(self):
        page = _page(f"{WB}/auth-sign-in")
        timeout = AuthTimeoutError("Login did not complete within 5 minutes.")
        with (
            patch("vip.auth.workbench._fill_product_login"),
            patch("vip.auth.workbench._wait_for_product_redirect", side_effect=timeout),
        ):
            reason = _login_workbench_form(page, WB, "user", "pw")

        assert reason is not None
        assert "did not complete" in reason
        assert "pw" not in reason

    def test_a_browser_error_is_returned_as_a_reason(self):
        page = _page(f"{WB}/auth-sign-in")
        with patch("vip.auth.workbench._fill_product_login", side_effect=PlaywrightError("boom")):
            reason = _login_workbench_form(page, WB, "user", "pw")

        assert reason is not None
        assert "boom" in reason


class TestHeadlessAuthPicksTheWorkbenchLogin:
    @staticmethod
    def _kwargs_for(provider: str, idp: str = "") -> dict:
        with patch("vip.auth.flows._run_login") as run:
            start_headless_auth(
                connect_url="http://c.example.com",
                workbench_url=WB,
                provider=provider,
                idp=idp,
                username="user",
                password="pw",
            )
        return dict(run.call_args.kwargs)

    @pytest.mark.parametrize("provider", ["ldap", "password"])
    def test_native_form_providers_sign_in_to_workbench_themselves(self, provider):
        form_login = self._kwargs_for(provider)["workbench_form_login"]

        assert form_login is not None
        page = MagicMock()
        with patch.object(auth_mod.flows, "_login_workbench_form", return_value=None) as login:
            assert form_login(page, WB) is None
        login.assert_called_once_with(page, WB, "user", "pw", provider=provider)

    @pytest.mark.parametrize("provider", ["oidc", "oauth2", "saml"])
    def test_idp_providers_share_the_session_instead(self, provider):
        assert self._kwargs_for(provider, idp="keycloak")["workbench_form_login"] is None
