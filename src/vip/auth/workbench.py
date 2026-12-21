"""Workbench post-SSO login handling."""

from __future__ import annotations

import time

from playwright.sync_api import (
    Error as PlaywrightError,
)
from playwright.sync_api import (
    Page,
)

from vip.auth.sso import (
    _IDP_ROUNDTRIP_TIMEOUT_SECONDS,
    _describe_final_page_state,
    _fill_product_login,
    _protocol_label,
    _strip_url_query,
    _timeout_label,
)
from vip.errors import AuthConfigError, AuthTimeoutError
from vip.output import debug, info, warn
from vip.timeouts import scaled

# Connect's SPA can take a moment after the OAuth callback before /__api__/me
# reports the new session, so don't probe until the browser has been back on
# the product host this long.
_CONNECT_SESSION_GRACE_SECONDS = 5
_CONNECT_SESSION_POLL_SECONDS = 2


def _connect_has_no_session(page: Page, product_url: str) -> bool:
    """True when Connect answers 401 to ``/__api__/me`` for the page's session."""
    try:
        resp = page.request.get(
            f"{product_url.rstrip('/')}/__api__/me", timeout=int(scaled(10_000))
        )
    except PlaywrightError:
        return False
    return resp.status == 401


def _wait_for_product_redirect(
    page: Page,
    product_url: str,
    *,
    provider: str = "",
    check_connect_session: bool = False,
) -> None:
    """Wait until the browser has returned to the product after IdP auth.

    *provider* names the configured auth provider (``"oidc"``, ``"saml"``,
    ``"oauth2"``) so a timeout error names the protocol that actually ran
    instead of assuming OIDC (see #263). Leave it as "" when unknown here;
    the message falls back to neutral wording.

    With *check_connect_session*, once the browser is back on the Connect host
    but ``/__api__/me`` still says 401, raise instead of waiting out the
    timeout: the IdP step worked but Connect did not create a session.
    """
    base = product_url.rstrip("/").lower()
    deadline = time.monotonic() + scaled(_IDP_ROUNDTRIP_TIMEOUT_SECONDS)
    clicked_oidc_confirm = False
    on_host_since: float | None = None
    last_session_check = 0.0

    while time.monotonic() < deadline:
        try:
            url = page.url.lower()
        except PlaywrightError:
            break
        if url.startswith(base) and not _on_login_page(url):
            return
        if check_connect_session:
            now = time.monotonic()
            if not url.startswith(base):
                on_host_since = None
            else:
                if on_host_since is None:
                    on_host_since = now
                if (
                    now - on_host_since >= _CONNECT_SESSION_GRACE_SECONDS
                    and now - last_session_check >= _CONNECT_SESSION_POLL_SECONDS
                ):
                    last_session_check = now
                    if _connect_has_no_session(page, product_url):
                        raise AuthConfigError(
                            "The IdP sign-in succeeded, but Connect did not create a session "
                            f"(/__api__/me returned 401 at {_strip_url_query(page.url)!r}). "
                            "Check Connect's server log; a common cause is the IdP not "
                            "supplying a claim Connect needs for a new user, such as "
                            "given_name when the account has no first name set."
                        )
        # Workbench lands on an OIDC confirmation page after the IdP
        # round-trip (form action "auth-openid-sign-in"). A human user
        # would click "Sign in with OpenID"; in headless mode we do it
        # for them. Click at most once so a stuck page doesn't loop.
        if (
            not clicked_oidc_confirm
            and url.startswith(base)
            and _click_workbench_oidc_confirm(page)
        ):
            clicked_oidc_confirm = True
        try:
            page.wait_for_timeout(500)
        except PlaywrightError:
            break

    label = _protocol_label(provider)
    verb = f"{label} login" if label else "Login"
    state = _describe_final_page_state(page, product_url)
    raise AuthTimeoutError(
        f"{verb} did not complete within "
        f"{_timeout_label(scaled(_IDP_ROUNDTRIP_TIMEOUT_SECONDS))}. "
        f"Check credentials, IdP configuration, and MFA setup. Browser {state}."
    )


def _click_workbench_oidc_confirm(page: Page) -> bool:
    """Click Workbench's post-OIDC 'Sign in with OpenID' button if present.

    After the IdP round-trip, Workbench shows a confirmation form
    (``<form action="auth-openid-sign-in">``) with a "Sign in with
    OpenID" submit button.  The button POSTs back to Workbench to
    establish the session.  In a headed flow the human clicks it; for
    ``--headless-auth`` we click it automatically.

    Returns ``True`` when a click was issued, ``False`` otherwise (no
    such page, button not visible, or Playwright error).
    """
    selector = "form[action='auth-openid-sign-in'] #signinbutton"
    try:
        btn = page.locator(selector)
        if btn.count() == 0 or not btn.first.is_visible():
            return False
        debug(">>> Workbench: clicking 'Sign in with OpenID' to complete OIDC flow ...")
        btn.first.click()
        return True
    except PlaywrightError:
        return False


_LOGIN_KEYWORDS = ("sign-in", "login", "auth-sign-in", "/saml/acs")

# URL fragments that mark a Workbench sign-in or IdP page when deciding whether a
# navigation landed on the homepage; shared by vip.workbench_ui and the test login helper.
HOMEPAGE_LOGIN_KEYWORDS = ("sign-in", "login", "auth")


def _on_login_page(url: str, keywords: tuple[str, ...] = _LOGIN_KEYWORDS) -> bool:
    """Return True if *url* looks like a login page or an in-flight auth callback.

    *keywords* defaults to this module's tuple. The Workbench test helpers pass
    their own tuple, which matches any ``auth`` URL but not ``/saml/acs``; they
    call :func:`wait_for_saml_acs_to_settle` first so the callback has already
    redirected by the time they classify the page.

    ``/saml/acs`` is Workbench's SAML Assertion Consumer Service endpoint --
    the raw POST target the IdP redirects to before Workbench validates the
    assertion and issues its own session cookie. Every caller here uses this
    check to decide "is the round-trip actually finished", and landing on
    that URL means it is not: :func:`_authenticate_workbench` and
    :func:`_wait_for_product_redirect` must not treat ``networkidle`` firing
    as completion while still on this URL, because Workbench's own
    post-assertion redirect has not run yet -- accepting it early captures a
    storage state with no valid Workbench session cookie, so a real SAML
    login looks successful during --headless-auth but fails once
    ``test_workbench_login`` reuses that state.
    """
    lower = url.lower()
    return any(kw in lower for kw in keywords)


def wait_for_saml_acs_to_settle(page: Page, timeout: float) -> None:
    """Wait up to *timeout* ms for *page* to leave the SAML ``/saml/acs`` callback.

    Never raises: on timeout the caller classifies the page as it stands, which
    keeps best-effort callers such as ``_complete_sso_if_needed`` non-throwing.
    """
    try:
        if "/saml/acs" in page.url.lower():
            page.wait_for_url(lambda u: "/saml/acs" not in u.lower(), timeout=timeout)
    except Exception:  # noqa: BLE001 - a stuck callback is classified by the caller
        pass


def _login_workbench_form(
    page: Page, workbench_url: str, username: str, password: str, *, provider: str = ""
) -> str | None:
    """Sign in to Workbench through its own login form, for password and LDAP auth.

    Under those providers Workbench shares no session with Connect, so after the
    Connect login the browser has to sign in to Workbench separately. Returns
    ``None`` on success, or a short reason Workbench sign-in did not complete,
    stashed on :class:`InteractiveAuthSession` like :func:`_authenticate_workbench`'s.
    """
    wb_base = workbench_url.rstrip("/").lower()
    info(f"\n>>> Signing in to Workbench at {workbench_url} ...")
    try:
        page.goto(workbench_url)
        page.wait_for_load_state("domcontentloaded")
        if page.url.lower().startswith(wb_base) and not _on_login_page(page.url):
            info(f">>> Workbench already signed in. Landed at: {page.url}\n")
            return None
        _fill_product_login(page, username, password)
        _wait_for_product_redirect(page, workbench_url, provider=provider)
    except AuthTimeoutError as exc:
        return f"Workbench sign-in with the test credentials did not complete: {exc}"
    except PlaywrightError as exc:
        return f"Workbench sign-in with the test credentials failed: {exc}"
    return None


def _authenticate_workbench(page: Page, workbench_url: str, *, provider: str = "") -> str | None:
    """Navigate to Workbench to establish an SSO session.

    After the user authenticated to Connect via OIDC, the identity provider
    already has an active session.  The typical redirect chain is:

    1. Workbench ``/`` → 302 to ``/auth-sign-in``
    2. ``/auth-sign-in`` → (auto-redirect or click) → IdP
    3. IdP (active session) → redirect back to Workbench with token
    4. Workbench sets session cookie → dashboard

    ``networkidle`` may fire at step 2 before the IdP redirect completes,
    so we poll until the URL is on the Workbench domain *and* is no longer
    a login page.

    If SSO does not resolve automatically (e.g. the auth-sign-in page
    requires a click), we attempt to click through.  The headed browser is
    still visible so the user can also intervene manually.

    *provider* names the configured auth provider (``"oidc"``, ``"saml"``,
    ``"oauth2"``), same convention as :func:`_wait_for_product_redirect`, so
    the timeout reason names the protocol that actually ran instead of
    assuming OIDC (see #263). Leave it as "" when unknown here; the message
    falls back to neutral wording.

    Returns ``None`` on success, or a short string describing why
    Workbench authentication did not complete.  Callers stash this on
    :class:`InteractiveAuthSession` so test-time skip messages can quote
    the underlying cause instead of guessing.
    """
    wb_base = workbench_url.rstrip("/").lower()
    info(f"\n>>> Authenticating to Workbench at {workbench_url} ...")

    try:
        page.goto(workbench_url)
        page.wait_for_load_state("networkidle")
    except PlaywrightError as exc:
        reason = f"could not reach Workbench at {workbench_url}: {exc}"
        warn(
            f">>> Warning: Could not reach Workbench at {workbench_url}: {exc}\n"
            ">>> Verify the URL is correct and accessible. "
            "Workbench tests may be skipped.\n"
        )
        return reason

    # Quick check — already on the Workbench dashboard?
    url = page.url
    if url.lower().startswith(wb_base) and not _on_login_page(url):
        info(f">>> Workbench authenticated via SSO. Landed at: {url}\n")
        return None

    # We're likely on /auth-sign-in.  Try clicking a sign-in button to
    # trigger the OIDC redirect (some Workbench configs don't auto-redirect).
    for selector in (
        "a:has-text('Sign in')",
        "button:has-text('Sign in')",
        "a:has-text('Log in')",
        "button:has-text('Log in')",
        "#auth-sign-in-link",
    ):
        try:
            page.click(selector, timeout=int(scaled(2_000)))
            break
        except PlaywrightError:
            continue

    # Wait for the OIDC redirect chain to complete.
    warn(">>> Waiting for Workbench SSO redirect chain ...")
    warn(">>> If prompted, please complete authentication in the browser.\n")

    # Share the single round-trip timeout (see _IDP_ROUNDTRIP_TIMEOUT_SECONDS)
    # rather than this function's own, shorter one.
    deadline = time.monotonic() + scaled(_IDP_ROUNDTRIP_TIMEOUT_SECONDS)
    last_url = url
    while time.monotonic() < deadline:
        try:
            page.wait_for_load_state("networkidle", timeout=int(scaled(5_000)))
        except PlaywrightError:
            pass
        try:
            last_url = page.url
        except PlaywrightError:
            break
        if last_url.lower().startswith(wb_base) and not _on_login_page(last_url):
            info(f">>> Workbench authenticated. Landed at: {last_url}\n")
            return None
        try:
            page.wait_for_timeout(500)
        except PlaywrightError:
            break

    timeout_label = _timeout_label(scaled(_IDP_ROUNDTRIP_TIMEOUT_SECONDS))
    try:
        last_title = page.title()
    except PlaywrightError:
        last_title = "<unknown>"
    label = _protocol_label(provider)
    session_desc = f"{label} session" if label else "The login session"
    warn(
        f">>> Warning: Workbench authentication did not complete within {timeout_label}.\n"
        ">>> Workbench browser tests may skip.\n"
    )
    return (
        f"Workbench authentication did not complete within {timeout_label} "
        f"(last URL: {_strip_url_query(last_url)}, page title: {last_title!r}). "
        f"{session_desc} may not be shared between Connect and Workbench, "
        "or the auth-sign-in page required interaction."
    )
