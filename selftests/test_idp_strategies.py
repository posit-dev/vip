"""Behavioural tests for the Keycloak and Okta strategies in vip.idp.

Playwright pages are MagicMocks that map each selector the strategy queries to
a dedicated locator mock, the way TestEntraLogin in test_idp.py does.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from vip.errors import AuthConfigError
from vip.idp import (
    _fill_keycloak_login,
    _fill_okta_login,
    _sanitize_url,
    _select_totp_authenticator,
)


def _loc(*, count=0, visible=False, text=""):
    loc = MagicMock(name="locator")
    loc.count.return_value = count
    loc.first.count.return_value = count
    loc.is_visible.return_value = visible
    loc.text_content.return_value = text
    loc.first.is_visible.return_value = visible
    loc.first.text_content.return_value = text
    loc.nth.side_effect = lambda i: loc.first
    return loc


class _Page:
    """A page whose locators are looked up by selector, defaulting to an absent element."""

    def __init__(self, locators=None, url="https://idp.example.com/login"):
        self.locators = dict(locators or {})
        self.mock = MagicMock(name="page")
        self.mock.url = url
        self.mock.locator.side_effect = lambda sel: self.locators.setdefault(sel, _loc())
        self.mock.wait_for_timeout.return_value = None


class TestSanitizeUrl:
    def test_strips_query_and_fragment(self):
        url = "https://idp.example.com:8443/auth/realms/x?code=SECRET&state=abc#frag"
        assert _sanitize_url(url) == "https://idp.example.com:8443/auth/realms/x"

    def test_url_without_path(self):
        assert _sanitize_url("https://idp.example.com?token=s") == "https://idp.example.com"


class TestKeycloakLogin:
    @pytest.fixture(autouse=True)
    def _no_temp_stale_code(self, monkeypatch):
        # TEMP: the stale-first-code hack in vip.idp would bypass the patched get_code.
        monkeypatch.setattr("vip.idp._TEMP_STALE_USED", True)
        monkeypatch.setattr("vip.idp._KC_OTP_RESULT_TIMEOUT", 300)

    _USER = "input[id='username']"
    _PASS = "input[id='password']"
    _SUBMIT = "button[id='kc-login']"
    _OTP = "input[id='otp']"

    def _page(self, *, mfa: bool):
        otp = _loc()
        if not mfa:
            otp.wait_for.side_effect = PlaywrightTimeout("no otp")
        return _Page(
            {
                self._USER: _loc(),
                self._PASS: _loc(),
                self._SUBMIT: _loc(),
                self._OTP: otp,
            }
        )

    def test_fills_credentials_and_submits_without_mfa(self):
        page = self._page(mfa=False)

        with patch("vip.idp.totp.get_code") as get_code:
            _fill_keycloak_login(page.mock, "alice", "s3cret")

        page.locators[self._USER].fill.assert_called_once_with("alice")
        page.locators[self._PASS].fill.assert_called_once_with("s3cret")
        page.locators[self._SUBMIT].click.assert_called_once_with()
        page.locators[self._OTP].fill.assert_not_called()
        get_code.assert_not_called()

    def test_mfa_code_is_filled_and_submitted_a_second_time(self):
        page = self._page(mfa=True)

        with patch("vip.idp.totp.get_code", return_value="246810"):
            _fill_keycloak_login(page.mock, "alice", "s3cret")

        page.locators[self._OTP].fill.assert_called_once_with("246810")
        assert page.locators[self._SUBMIT].click.call_count == 2

    _ERROR = "#input-error-otp, input[id='otp'][aria-invalid='true'], .kc-feedback-text"
    _AUTH_URL = "https://keycloak.example.com/realms/vip/login-actions/authenticate?x=1"
    _SEED = "JBSWY3DPEHPK3PXPJBSWY3D"

    def _rejecting_page(self, *, rejections: int):
        """A page whose OTP form shows an error for the first N OTP submits."""
        page = self._page(mfa=True)
        page.mock.url = self._AUTH_URL
        error = _loc(visible=False)
        page.locators[self._ERROR] = error
        state = {"clicks": 0}

        def click():
            state["clicks"] += 1
            # Click 1 submits credentials; click 2 onward submit OTP codes.
            error.first.is_visible.return_value = 2 <= state["clicks"] < 2 + rejections

        page.locators[self._SUBMIT].click.side_effect = click
        return page

    def test_rejected_code_is_replaced_by_the_next_window_code(self, monkeypatch):
        monkeypatch.setenv("VIP_TEST_TOTP_SECRET", self._SEED)
        page = self._rejecting_page(rejections=1)

        with patch("vip.idp.totp.get_code", side_effect=["111111", "222222"]):
            _fill_keycloak_login(page.mock, "alice", "s3cret")

        fills = [c.args for c in page.locators[self._OTP].fill.call_args_list]
        assert fills == [("111111",), ("222222",)]
        assert page.locators[self._SUBMIT].click.call_count == 3
        waited = [c.args[0] for c in page.mock.wait_for_timeout.call_args_list]
        assert any(1000 <= w <= 31_000 for w in waited), waited

    def test_rejected_code_is_retried_only_once(self, monkeypatch):
        monkeypatch.setenv("VIP_TEST_TOTP_SECRET", self._SEED)
        page = self._rejecting_page(rejections=5)

        with patch("vip.idp.totp.get_code", side_effect=["111111", "222222", "333333"]):
            _fill_keycloak_login(page.mock, "alice", "s3cret")

        assert page.locators[self._OTP].fill.call_count == 2

    def test_still_on_otp_form_without_an_error_element_is_a_rejection(self, monkeypatch):
        monkeypatch.setenv("VIP_TEST_TOTP_SECRET", self._SEED)
        page = self._page(mfa=True)
        page.locators[self._OTP].is_visible.return_value = True
        page.mock.url = self._AUTH_URL

        with (
            patch("vip.idp._KC_OTP_RESULT_TIMEOUT", 600),
            patch("vip.idp.totp.get_code", side_effect=["111111", "222222"]),
        ):
            _fill_keycloak_login(page.mock, "alice", "s3cret")

        fills = [c.args for c in page.locators[self._OTP].fill.call_args_list]
        assert fills == [("111111",), ("222222",)]

    def test_post_back_to_the_same_url_with_the_otp_form_is_a_rejection(self, monkeypatch):
        # Submitting a bad code POSTs and re-renders the OTP form at the same login-actions
        # URL. While the new document loads the input is briefly absent, which must not be
        # read as the login moving on.
        monkeypatch.setenv("VIP_TEST_TOTP_SECRET", self._SEED)
        page = self._page(mfa=True)
        page.mock.url = self._AUTH_URL
        otp = page.locators[self._OTP]
        # Absent until the checker has polled twice, then back: the re-rendered form.
        otp.is_visible.side_effect = lambda: page.mock.wait_for_timeout.call_count >= 2

        with patch("vip.idp.totp.get_code", side_effect=["111111", "222222"]):
            _fill_keycloak_login(page.mock, "alice", "s3cret")

        fills = [c.args for c in otp.fill.call_args_list]
        assert fills == [("111111",), ("222222",)]

    def test_leaving_the_authenticate_path_is_acceptance(self, monkeypatch):
        monkeypatch.setenv("VIP_TEST_TOTP_SECRET", self._SEED)
        page = self._page(mfa=True)
        page.mock.url = self._AUTH_URL

        def leave():
            page.mock.url = "https://workbench.example.com/home"

        # Click 1 submits credentials; click 2 submits the OTP, after which the browser leaves.
        clicks = iter([None, leave])
        page.locators[self._SUBMIT].click.side_effect = lambda: (lambda f: f and f())(next(clicks))

        with patch("vip.idp.totp.get_code", return_value="111111"):
            _fill_keycloak_login(page.mock, "alice", "s3cret")

        assert page.locators[self._OTP].fill.call_count == 1

    def test_otp_form_on_another_url_is_not_a_rejection(self, monkeypatch):
        monkeypatch.setenv("VIP_TEST_TOTP_SECRET", self._SEED)
        page = self._page(mfa=True)
        page.locators[self._OTP].is_visible.return_value = True
        page.mock.url = "https://idp.example.com/somewhere-else"

        with (
            patch("vip.idp._KC_OTP_RESULT_TIMEOUT", 600),
            patch("vip.idp.totp.get_code", return_value="111111"),
        ):
            _fill_keycloak_login(page.mock, "alice", "s3cret")

        assert page.locators[self._OTP].fill.call_count == 1

    def test_accepted_code_is_not_resubmitted(self, monkeypatch):
        monkeypatch.setenv("VIP_TEST_TOTP_SECRET", self._SEED)
        page = self._rejecting_page(rejections=0)

        with patch("vip.idp.totp.get_code", return_value="111111"):
            _fill_keycloak_login(page.mock, "alice", "s3cret")

        assert page.locators[self._OTP].fill.call_count == 1

    def test_typed_code_is_not_retried_without_a_seed(self, monkeypatch):
        monkeypatch.delenv("VIP_TEST_TOTP_SECRET", raising=False)
        page = self._rejecting_page(rejections=1)

        with patch("vip.idp.totp.get_code", return_value="111111"):
            _fill_keycloak_login(page.mock, "alice", "s3cret")

        assert page.locators[self._OTP].fill.call_count == 1


class TestSelectTotpAuthenticator:
    _PASSCODE = "input[name='credentials.passcode']"
    _TOTP_OPTION = "[data-se='authenticator-verify-list'] [data-se='okta_verify-totp']"

    def test_noop_when_passcode_input_already_visible(self):
        page = _Page({self._PASSCODE: _loc(count=1, visible=True)})

        _select_totp_authenticator(page.mock)

        page.mock.get_by_text.assert_not_called()
        page.mock.wait_for_load_state.assert_not_called()

    def test_clicks_select_link_of_totp_option_by_data_attribute(self):
        link = _loc(count=1, visible=True)
        option = _loc(count=1, visible=True)
        option.get_by_role.side_effect = lambda role, name: link if role == "link" else _loc()
        page = _Page({self._TOTP_OPTION: option})

        _select_totp_authenticator(page.mock)

        link.first.click.assert_called_once_with()
        page.mock.wait_for_load_state.assert_called_once_with("domcontentloaded")

    def test_falls_back_to_select_button_when_option_has_no_link(self):
        button = _loc(count=1, visible=True)
        option = _loc(count=1, visible=True)
        option.get_by_role.side_effect = lambda role, name: button if role == "button" else _loc()
        page = _Page({self._TOTP_OPTION: option})

        _select_totp_authenticator(page.mock)

        button.first.click.assert_called_once_with()

    def _text_page(self, container_text):
        select = _loc(count=1, visible=True)
        container = MagicMock(name="container")
        container.inner_text.return_value = container_text
        container.get_by_role.side_effect = lambda role, name: select if role == "link" else _loc()
        parent = MagicMock(name="parent")
        parent.count.return_value = 1
        parent.first = container
        enter_code = MagicMock(name="enter-a-code")
        enter_code.is_visible.return_value = True
        enter_code.locator.return_value = parent
        page = _Page()
        page.mock.get_by_text.return_value.all.return_value = [enter_code]
        return page, select

    def test_clicks_select_inside_container_that_mentions_enter_a_code(self):
        page, select = self._text_page("Enter a code\nGet a code from the app\nSelect")

        _select_totp_authenticator(page.mock)

        select.first.click.assert_called_once_with()

    def test_does_not_click_a_container_for_a_different_authenticator(self):
        page, select = self._text_page("Get a push notification\nSelect")

        _select_totp_authenticator(page.mock)

        select.first.click.assert_not_called()

    def test_noop_when_no_selection_page(self):
        page = _Page()
        page.mock.get_by_text.return_value.all.return_value = []

        _select_totp_authenticator(page.mock)

        page.mock.wait_for_load_state.assert_not_called()


class TestOktaLogin:
    _IDENT = "input[name='identifier']"
    _PASSCODE = "input[name='credentials.passcode']"
    _SUBMIT = "input[type='submit'], button[type='submit']"
    _HEADING = "h2, [data-se='o-form-head']"
    _PRODUCT_URL = "https://connect.example.com/__login__/callback"
    _MFA_URL = "https://idp.example.com/signin/challenge/abc"

    def _page(self, *, url_after_password, extra=None):
        """A page that navigates to *url_after_password* once the password step is submitted."""
        passcode = _loc(count=1, visible=False)
        # The TOTP wait chains the candidate selectors with .or_(); collapse it onto one mock.
        passcode.or_.return_value = passcode
        passcode.filter.return_value = passcode
        submit = _loc(count=1, visible=True, text="Next")
        page = _Page(
            {
                self._IDENT: _loc(),
                self._PASSCODE: passcode,
                self._SUBMIT: submit,
                self._HEADING: _loc(),
                **(extra or {}),
            }
        )
        clicks = []

        def click(*_a, **_k):
            clicks.append(1)

        def poll(*_a, **_k):
            # The SPA/redirect lands while the strategy polls after the password click.
            if len(clicks) >= 2:
                page.mock.url = url_after_password

        submit.first.click.side_effect = click
        page.mock.wait_for_timeout.side_effect = poll
        return page

    def test_fills_identifier_then_password_and_proceeds_when_redirected(self):
        page = self._page(url_after_password=self._PRODUCT_URL)

        with patch("vip.idp.totp.get_code") as get_code:
            _fill_okta_login(page.mock, "alice", "s3cret")

        page.locators[self._IDENT].fill.assert_called_once_with("alice")
        page.locators[self._PASSCODE].fill.assert_called_once_with("s3cret")
        assert page.locators[self._SUBMIT].first.click.call_count == 2
        get_code.assert_not_called()

    def test_inline_error_after_password_raises_with_message(self):
        error = _loc(count=1, visible=True, text="  Authentication failed  ")
        page = self._page(
            url_after_password="https://idp.example.com/login",
            extra={"[data-se='o-form-error-container']": error},
        )

        with pytest.raises(AuthConfigError, match="Okta login failed: Authentication failed"):
            _fill_okta_login(page.mock, "alice", "wrong")

    def test_totp_challenge_fills_code_and_submits(self):
        passcode = _loc(count=1, visible=True)
        passcode.or_.return_value = passcode
        passcode.filter.return_value = passcode
        page = self._page(url_after_password=self._MFA_URL, extra={self._PASSCODE: passcode})

        with patch("vip.idp.totp.get_code", return_value="135790"):
            _fill_okta_login(page.mock, "alice", "s3cret")

        passcode.fill.assert_called_once_with("s3cret")
        passcode.first.wait_for.assert_called_once()
        assert passcode.first.wait_for.call_args.kwargs["state"] == "visible"
        passcode.first.clear.assert_called_once_with()
        passcode.first.fill.assert_called_once_with("135790")
        # identifier, password and TOTP submissions
        assert page.locators[self._SUBMIT].first.click.call_count == 3

    def test_totp_wait_skips_an_earlier_hidden_candidate(self):
        """.first on an or_() chain is the first DOM match; only a visible one may win."""
        chosen: list[str] = []

        class _Dom:
            """Locator stand-in over (name, visible) matches in DOM order."""

            def __init__(self, matches):
                self.matches = matches
                self._other = _loc(count=1, visible=True)

            def __getattr__(self, name):  # password-step calls on the same selector
                return getattr(self._other, name)

            def or_(self, other):
                return _Dom(self.matches + other.matches)

            def filter(self, *, visible):
                return _Dom([m for m in self.matches if m[1] == visible])

            @property
            def first(self):
                return self

            def wait_for(self, *, state="visible", timeout=None):
                if not self.matches:
                    raise PlaywrightTimeout("none visible")

            def clear(self):
                chosen.append(self.matches[0][0])

            def fill(self, _code):
                pass

        dom = {
            "input[name='credentials.passcode']": _Dom([("hidden-passcode", False)]),
            "input[name='credentials.totp']": _Dom([("visible-totp", True)]),
        }
        empty = (
            "input[autocomplete='one-time-code']",
            "input[data-se='credentials.passcode']",
        )
        page = self._page(url_after_password=self._MFA_URL)
        base = page.mock.locator.side_effect

        def locate(sel):
            if sel in dom:
                return dom[sel]
            return _Dom([]) if sel in empty else base(sel)

        page.mock.locator.side_effect = locate

        with patch("vip.idp.totp.get_code", return_value="135790"):
            _fill_okta_login(page.mock, "alice", "s3cret")

        assert chosen == ["visible-totp"]

    def test_push_fallback_waits_for_enter_and_challenge_to_clear(self, capsys):
        # MFA URL but no TOTP input ever appears: the strategy asks for a push approval.
        page = self._page(url_after_password=self._MFA_URL)
        page.locators[self._PASSCODE].first.wait_for.side_effect = PlaywrightTimeout("no totp")

        with patch("builtins.input", return_value="") as fake_input:
            _fill_okta_login(page.mock, "alice", "s3cret")

        fake_input.assert_called_once_with()
        assert "Approve the notification on your device" in capsys.readouterr().err
        (predicate,) = page.mock.wait_for_url.call_args.args
        assert predicate("https://idp.example.com/signin/challenge/abc") is False
        assert predicate(self._PRODUCT_URL) is True
