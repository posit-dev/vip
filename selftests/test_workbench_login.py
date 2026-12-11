"""Selftests for workbench_login's password-vs-SSO detection (issue #467).

On an OIDC-only Workbench (no password form), the config-less password-login
path must *skip* gracefully rather than fall through to the password retry
loop and fail with "Login failed after 3 attempts". The sign-in page renders
client-side, so detection must wait for either the username field or the
"Sign in with OpenID" button before deciding -- a race that previously misread
a slow OIDC sign-in page as a password deployment.

No real browser is used: a tiny Page double models the sign-in page.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar

import pytest
from _pytest.outcomes import Skipped
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from vip_tests.workbench.conftest import workbench_login


class _AuthFakeLocator:
    def __init__(self, *, visible: Callable[[], bool] = lambda: False, on_click=None):
        self._visible = visible
        self._on_click = on_click

    @property
    def first(self):
        return self

    def is_visible(self) -> bool:
        return self._visible()

    def wait_for(self, *, state=None, timeout=None):
        if not self._visible():
            # Playwright's Locator.wait_for raises PlaywrightTimeoutError on timeout;
            # model that so the SSO-skip path exercises the same typed catch as production.
            raise PlaywrightTimeoutError("locator not visible")

    def click(self, *args, **kwargs):
        if self._on_click is not None:
            self._on_click()

    def or_(self, other):
        """Model Playwright's Locator.or_ -- visible when either side is."""
        return _AuthFakeLocator(visible=lambda: self._visible() or other._visible())


class _OidcLoginFakePage:
    """Models an OIDC-only sign-in page: a "Sign in with OpenID" button and no
    username field. *idp_valid* controls whether clicking the button reaches an
    authenticated homepage (the logo becoming visible).
    """

    def __init__(self, *, idp_valid: bool = True):
        self.url = "https://wb.example.com/auth-sign-in?appUri=&error=2"
        self._logged_in = False
        self._idp_valid = idp_valid
        self.sso_clicked = False

    def goto(self, *args, **kwargs):
        pass

    def wait_for_load_state(self, *args, **kwargs):
        pass

    def locator(self, selector):
        from vip.clients.workbench_pages import Homepage

        if selector == Homepage.POSIT_LOGO:
            return _AuthFakeLocator(visible=lambda: self._logged_in)
        # Everything else this flow queries (the username field, the combined
        # settle-wait selector) is absent on an OIDC-only page.
        return _AuthFakeLocator(visible=lambda: False)

    def get_by_role(self, role, name=None):
        def _click():
            self.sso_clicked = True
            if self._idp_valid:
                self._logged_in = True

        return _AuthFakeLocator(visible=lambda: True, on_click=_click)


def test_password_login_skips_on_oidc_only_deployment():
    # Config-less defaults: auth_provider="password", interactive_auth=False.
    page = _OidcLoginFakePage()
    with pytest.raises(Skipped) as exc:
        workbench_login(page, "https://wb.example.com", "user", "pass")
    assert "SSO/OIDC" in str(exc.value)
    assert page.sso_clicked is False  # password mode never clicks the SSO button


def test_interactive_auth_completes_sso_and_returns():
    # --interactive-auth with a valid pre-loaded IdP session: click SSO, land on
    # the homepage, and return without skipping.
    page = _OidcLoginFakePage(idp_valid=True)
    workbench_login(page, "https://wb.example.com", "", "", interactive_auth=True)
    assert page.sso_clicked is True


def test_interactive_auth_skips_when_sso_cannot_complete():
    # --interactive-auth but the IdP session is gone: clicking SSO never reaches
    # the homepage, so skip gracefully instead of hanging or failing.
    page = _OidcLoginFakePage(idp_valid=False)
    with pytest.raises(Skipped):
        workbench_login(page, "https://wb.example.com", "", "", interactive_auth=True)
    assert page.sso_clicked is True


class _ExternalIdpFakePage:
    """Models a deployment that redirects sign-in out to a third-party IdP.

    Hitting Workbench unauthenticated lands on the IdP's own page (e.g. Okta's
    ``/oauth2/v1/authorize``), which has neither Workbench's ``#username`` field
    nor a "Sign in with ..." button -- Okta's identifier-first submit is named
    "Next".  The old detection read that as a password deployment and ground the
    retry loop into "Login failed after 3 attempts".
    """

    def __init__(self):
        self.url = (
            "https://posit.okta.com/oauth2/v1/authorize?client_id=abc"
            "&redirect_uri=https%3A%2F%2Fsso.example.com%2F__oauth__&response_type=code"
        )
        self.filled: list[tuple[str, str]] = []

    def goto(self, *args, **kwargs):
        pass

    def wait_for_load_state(self, *args, **kwargs):
        pass

    def locator(self, selector):
        # Nothing Workbench-specific exists on the IdP's page.
        return _AuthFakeLocator(visible=lambda: False)

    def get_by_role(self, role, name=None):
        # No control matching /sign in/i -- Okta's button is named "Next".
        return _AuthFakeLocator(visible=lambda: False)

    def fill(self, selector, value):
        self.filled.append((selector, value))


def test_password_login_skips_when_workbench_federates_to_external_idp():
    page = _ExternalIdpFakePage()
    with pytest.raises(Skipped) as exc:
        workbench_login(page, "https://wb.example.com", "user", "pass")
    message = str(exc.value)
    assert "posit.okta.com" in message, "the skip must name the IdP that took over sign-in"
    assert page.filled == [], "must not attempt a password form on the IdP's page"


def test_interactive_auth_skips_when_redirected_to_external_idp():
    page = _ExternalIdpFakePage()
    with pytest.raises(Skipped) as exc:
        workbench_login(page, "https://wb.example.com", "", "", interactive_auth=True)
    assert "posit.okta.com" in str(exc.value)


class _PasswordLoginFakePage:
    """A real Workbench password deployment: own origin, own ``#username`` field."""

    def __init__(self):
        self.url = "https://wb.example.com/auth-sign-in"
        self._logged_in = False
        self.filled: list[tuple[str, str]] = []

    def goto(self, *args, **kwargs):
        pass

    def wait_for_load_state(self, *args, **kwargs):
        pass

    def locator(self, selector):
        from vip.clients.workbench_pages import Homepage, LoginPage

        if selector == Homepage.POSIT_LOGO:
            return _AuthFakeLocator(visible=lambda: self._logged_in)
        if selector in (LoginPage.USERNAME, f"{LoginPage.USERNAME}, button:has-text('Sign in')"):
            return _AuthFakeLocator(visible=lambda: True)
        return _AuthFakeLocator(visible=lambda: False)

    def get_by_role(self, role, name=None):
        # A password form's submit button also matches /sign in/i.
        return _AuthFakeLocator(visible=lambda: True)

    def fill(self, selector, value):
        self.filled.append((selector, value))

    def click(self, selector):
        self._logged_in = True


def test_password_deployment_still_uses_the_login_form():
    """Guard: the SSO detection must not swallow genuine password deployments."""
    page = _PasswordLoginFakePage()
    workbench_login(page, "https://wb.example.com", "user", "pass")
    assert ("#username", "user") in page.filled
    assert ("#password", "pass") in page.filled


# ---------------------------------------------------------------------------
# External-IdP detection edge cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("landed", "configured"),
    [
        # A default port spelled out on one side only is the same origin.
        ("https://wb.example.com/auth-sign-in", "https://wb.example.com:443"),
        ("https://wb.example.com:443/auth-sign-in", "https://wb.example.com"),
        ("http://wb.example.com/auth-sign-in", "http://wb.example.com:80"),
        ("http://wb.example.com:80/auth-sign-in", "http://wb.example.com"),
        # Host comparison is case-insensitive.
        ("https://WB.example.com/auth-sign-in", "https://wb.example.com"),
    ],
)
def test_default_ports_do_not_look_like_an_external_idp(landed, configured):
    """A `:443`/`:80` spelled out on one side must not read as a redirect away.

    Misreading it skips every password-login scenario on a deployment that is
    not federated at all.
    """
    from vip_tests.workbench.conftest import _external_idp_host

    assert _external_idp_host(landed, configured) is None


@pytest.mark.parametrize(
    ("landed", "configured", "expected"),
    [
        ("https://posit.okta.com/oauth2/v1/authorize", "https://wb.example.com", "posit.okta.com"),
        # A non-default port really is a different origin.
        ("https://wb.example.com:8443/x", "https://wb.example.com", "wb.example.com:8443"),
    ],
)
def test_genuinely_different_origins_are_still_detected(landed, configured, expected):
    from vip_tests.workbench.conftest import _external_idp_host

    assert _external_idp_host(landed, configured) == expected


class _SsoRedirectsToIdpFakePage(_OidcLoginFakePage):
    """Workbench's own SSO page whose sign-in click bounces to a dead IdP session.

    The click navigates off-origin and never comes back, so the IdP host is only
    knowable *after* the attempt -- computing it up front yields None.
    """

    def __init__(self):
        super().__init__(idp_valid=False)

    def get_by_role(self, role, name=None):
        def _click():
            self.sso_clicked = True
            self.url = "https://posit.okta.com/oauth2/v1/authorize?client_id=abc"

        return _AuthFakeLocator(visible=lambda: True, on_click=_click)


def test_skip_names_the_idp_when_silent_sso_lands_there():
    page = _SsoRedirectsToIdpFakePage()
    with pytest.raises(Skipped) as exc:
        workbench_login(page, "https://wb.example.com", "", "", interactive_auth=True)
    assert page.sso_clicked is True
    # Not merely "the URL happens to contain the host": the message must *say*
    # sign-in was redirected there, which is only knowable after the attempt.
    assert "redirected to the posit.okta.com sign-in page" in str(exc.value), (
        f"the skip must name where sign-in actually ended up: {exc.value}"
    )


# ---------------------------------------------------------------------------
# Sign-out must not leave the shared session signed out (issue #467 / #263)
# ---------------------------------------------------------------------------


def test_restore_shared_session_reports_failure_to_reauthenticate(caplog):
    """When silent SSO cannot get back in, say so loudly rather than silently.

    A failed restore leaves every later scenario -- and the cached auth session
    on disk -- pointing at a signed-out server session, so it must not be
    swallowed.
    """
    import logging

    from vip_tests.workbench.conftest import restore_shared_session

    class _DeadPage:
        url = "https://wb.example.com/auth-sign-in"

        def goto(self, *a, **k):
            pass

        def wait_for_load_state(self, *a, **k):
            pass

        def locator(self, selector):
            return _AuthFakeLocator(visible=lambda: False)

        def get_by_role(self, role, name=None):
            return _AuthFakeLocator(visible=lambda: False)

    with caplog.at_level(logging.WARNING):
        assert restore_shared_session(_DeadPage(), "https://wb.example.com") is False
    assert any("sign" in r.message.lower() for r in caplog.records), caplog.records


class _PasswordLoginPage:
    """A signed-out password sign-in page: a native Sign In button, no homepage logo."""

    url = "https://wb.example.com/auth-sign-in"

    def __init__(self):
        self.calls: list[str] = []

    def goto(self, *a, **k):
        self.calls.append("goto")

    def wait_for_load_state(self, *a, **k):
        pass

    def locator(self, selector):
        return _AuthFakeLocator(visible=lambda: False)

    def get_by_role(self, role, name=None):
        self.calls.append("get_by_role")
        return _AuthFakeLocator(visible=lambda: True)


class _FakeConfig:
    def __init__(self, session=None):
        import pytest

        from vip.stash import _auth_session_key

        self.stash = pytest.Stash()
        if session is not None:
            self.stash[_auth_session_key] = session


def test_restore_after_signout_does_nothing_without_a_shared_auth_session():
    """Password auth has no pre-loaded session: touching the page only burns the SSO timeout."""
    from vip_tests.workbench.conftest import restore_session_after_signout

    page = _PasswordLoginPage()

    assert restore_session_after_signout(_FakeConfig(), page, "https://wb.example.com") is None
    assert page.calls == []


def test_restore_after_signout_restores_under_a_shared_auth_session(monkeypatch):
    import vip_tests.workbench.login as wb

    seen = []
    monkeypatch.setattr(wb, "restore_shared_session", lambda page, url: seen.append(url) or True)

    result = wb.restore_session_after_signout(
        _FakeConfig(session=object()), _PasswordLoginPage(), "https://wb.example.com"
    )

    assert result is True
    assert seen == ["https://wb.example.com"]


def test_has_shared_auth_session_tracks_the_stash():
    from vip_tests.workbench.conftest import has_shared_auth_session

    assert has_shared_auth_session(_FakeConfig()) is False
    assert has_shared_auth_session(_FakeConfig(session=object())) is True


def test_restore_shared_session_returns_true_when_homepage_comes_back():
    from vip_tests.workbench.conftest import restore_shared_session

    class _RecoveredPage:
        url = "https://wb.example.com/"

        def goto(self, *a, **k):
            pass

        def wait_for_load_state(self, *a, **k):
            pass

        def locator(self, selector):
            from vip.clients.workbench_pages import Homepage

            visible = selector == Homepage.POSIT_LOGO
            return _AuthFakeLocator(visible=lambda: visible)

        def get_by_role(self, role, name=None):
            return _AuthFakeLocator(visible=lambda: True)

    assert restore_shared_session(_RecoveredPage(), "https://wb.example.com") is True


# ---------------------------------------------------------------------------
# A restored session must also refresh the cache on disk
# ---------------------------------------------------------------------------


class _RestorablePage:
    """A page whose SSO click gets back in, exposing a context storage state."""

    STATE: ClassVar[dict[str, list]] = {
        "cookies": [{"name": "fresh", "value": "new"}],
        "origins": [],
    }

    def __init__(self, *, recovers: bool = True):
        self.url = "https://wb.example.com/auth-sign-in"
        self._logged_in = False
        self._recovers = recovers

        class _Context:
            def storage_state(self):
                return _RestorablePage.STATE

        self.context = _Context()

    def goto(self, *a, **k):
        pass

    def wait_for_load_state(self, *a, **k):
        pass

    def locator(self, selector):
        from vip.clients.workbench_pages import Homepage

        if selector == Homepage.POSIT_LOGO:
            return _AuthFakeLocator(visible=lambda: self._logged_in)
        return _AuthFakeLocator(visible=lambda: False)

    def get_by_role(self, role, name=None):
        def _click():
            if self._recovers:
                self._logged_in = True

        return _AuthFakeLocator(visible=lambda: True, on_click=_click)


def test_successful_restore_refreshes_the_cached_auth_session(monkeypatch):
    """Otherwise the next run finds a signed-out cache and re-auths interactively."""
    from vip_tests.workbench import conftest as wb
    from vip_tests.workbench import login

    saved: list[dict] = []
    monkeypatch.setattr(
        login, "refresh_auth_cache_from_storage_state", lambda state: saved.append(state) or True
    )

    assert wb.restore_shared_session(_RestorablePage(), "https://wb.example.com") is True
    assert saved == [_RestorablePage.STATE]


def test_failed_restore_does_not_touch_the_cache(monkeypatch):
    """A dead session must not overwrite whatever the cache still holds."""
    from vip_tests.workbench import conftest as wb
    from vip_tests.workbench import login

    saved: list[dict] = []
    monkeypatch.setattr(
        login, "refresh_auth_cache_from_storage_state", lambda state: saved.append(state) or True
    )

    assert (
        wb.restore_shared_session(_RestorablePage(recovers=False), "https://wb.example.com")
        is False
    )
    assert saved == []


class _SamlAcsFakePage:
    """Models a page parked on Workbench's SAML ACS callback.

    *redirects* controls whether the callback ever redirects to the homepage,
    where the logo becomes visible; otherwise ``wait_for_url`` times out.
    """

    def __init__(self, *, url="https://wb.example.com/saml/acs", redirects=True):
        self.url = url
        self._redirects = redirects
        self.wait_for_url_calls: list[float] = []

    @property
    def _home(self):
        return self.url == "https://wb.example.com/home"

    def wait_for_url(self, predicate, *, timeout=None):
        self.wait_for_url_calls.append(timeout)
        if not self._redirects:
            raise PlaywrightTimeoutError("still on /saml/acs")
        self.url = "https://wb.example.com/home"
        assert predicate(self.url)

    def goto(self, *args, **kwargs):
        pass

    def wait_for_load_state(self, *args, **kwargs):
        pass

    def locator(self, selector):
        return _AuthFakeLocator(visible=lambda: self._home)

    def get_by_role(self, role, name=None):
        return _AuthFakeLocator(visible=lambda: False)


def test_saml_acs_settle_waits_until_the_url_leaves_the_callback():
    from vip.auth.workbench import wait_for_saml_acs_to_settle

    page = _SamlAcsFakePage()
    wait_for_saml_acs_to_settle(page, 1234)
    assert page.wait_for_url_calls == [1234]
    assert page.url == "https://wb.example.com/home"


def test_saml_acs_settle_does_not_wait_off_the_callback():
    from vip.auth.workbench import wait_for_saml_acs_to_settle

    page = _SamlAcsFakePage(url="https://wb.example.com/home")
    wait_for_saml_acs_to_settle(page, 1234)
    assert page.wait_for_url_calls == []


def test_saml_acs_settle_swallows_a_timeout():
    from vip.auth.workbench import wait_for_saml_acs_to_settle

    page = _SamlAcsFakePage(redirects=False)
    wait_for_saml_acs_to_settle(page, 1234)  # must not raise
    assert page.wait_for_url_calls == [1234]
    assert page.url == "https://wb.example.com/saml/acs"


def test_workbench_login_returns_once_the_saml_callback_redirects_home():
    page = _SamlAcsFakePage()
    workbench_login(page, "https://wb.example.com", "", "", interactive_auth=True)
    assert page.wait_for_url_calls != []
    assert page.url == "https://wb.example.com/home"


def test_complete_sso_succeeds_once_the_saml_callback_redirects_home():
    from vip.workbench_ui import _complete_sso_if_needed

    page = _SamlAcsFakePage()
    assert _complete_sso_if_needed(page) is True
    assert page.url == "https://wb.example.com/home"


def test_complete_sso_does_not_raise_when_the_saml_callback_never_redirects():
    from vip.workbench_ui import _complete_sso_if_needed

    page = _SamlAcsFakePage(redirects=False)
    assert _complete_sso_if_needed(page) is False
