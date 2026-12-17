"""Browser-driven Workbench session-cleanup helpers.

This module lives under ``src/vip/`` (rather than ``src/vip_tests/``,
where most Playwright-driving code for Workbench lives) because
:func:`quit_vip_sessions_via_ui` backs two callers:

* ``vip_tests.workbench.cleanup._cleanup_sessions`` -- the per-test/
  end-of-run safety net that escalates to the UI when the session API
  sweep is unreachable or leaves VIP sessions behind (issue #467).
* ``vip cleanup --workbench-url`` (see :mod:`vip.cli`) -- a standalone CLI
  escape hatch that runs outside of any pytest session.

Keeping one implementation here means both callers share the exact same
selection/quit/retry logic instead of drifting apart.

Note: the Homepage/LoginPage selectors come from
:mod:`vip.clients.workbench_pages`, and the login keywords and scaled timeouts
from :mod:`vip.auth.workbench` and :mod:`vip.timeouts`, so this framework module
has no dependency on ``vip_tests`` (guarded by
``selftests/test_framework_boundary.py``).
"""

from __future__ import annotations

import logging
import re
import time

from playwright.sync_api import Page

from vip.auth.workbench import (
    HOMEPAGE_LOGIN_KEYWORDS,
    _on_login_page,
    wait_for_saml_acs_to_settle,
)
from vip.clients.workbench import is_vip_session_for_owner
from vip.clients.workbench_pages import Homepage, LoginPage
from vip.timeouts import TIMEOUT_DIALOG_PROBE, TIMEOUT_PAGE_LOAD, TIMEOUT_QUICK

logger = logging.getLogger(__name__)

_SELECT_PREFIX = "select "


def vip_names_from_select_labels(labels: list[str], owner: str | None = None) -> list[str]:
    """Extract VIP-named session names from session-row checkbox aria-labels.

    Each homepage session row exposes a checkbox whose aria-label is
    ``"select <session name>"``.  Returns the names (without the ``"select "``
    prefix) that match :func:`is_vip_session_for_owner`, so a real user's
    sessions -- and, when *owner* is set, a sibling xdist worker's live
    sessions -- are never selected for quitting.  Input order is preserved.
    """
    names: list[str] = []
    for label in labels:
        if not label.startswith(_SELECT_PREFIX):
            continue
        name = label[len(_SELECT_PREFIX) :]
        if is_vip_session_for_owner(name, owner):
            names.append(name)
    return names


def _complete_sso_if_needed(page: Page) -> bool:
    """Reach the authenticated homepage, completing a silent OIDC SSO if needed.

    On an OIDC-fronted Workbench, loading saved storage state and navigating to
    the site does not land on the homepage: Workbench redirects to its sign-in
    page, which (rather than auto-redirecting to the IdP) renders a "Sign in
    with OpenID" button.  Clicking it completes a silent SSO round-trip using
    the IdP cookies already in the browser context, landing on the
    authenticated homepage with no credentials required.  This is the same
    mechanism ``vip_tests.workbench.login.workbench_login`` uses under
    ``--interactive-auth``; reusing it lets ``vip cleanup --workbench-url``
    authenticate the same way the session-launching tests did (issue #467).

    Returns True when the authenticated homepage is loaded (it already was, or
    the SSO click succeeded), False when authentication could not be
    established (e.g. a password form with no username we can fill, or the IdP
    session itself has expired).  Best-effort: never raises.
    """
    logo = page.locator(Homepage.POSIT_LOGO)
    # Let an in-flight SAML callback redirect away before classifying the page.
    wait_for_saml_acs_to_settle(page, TIMEOUT_PAGE_LOAD)
    # Decide the login state first. The homepage logo can never appear on the
    # OIDC sign-in page, so only pages that are NOT a login page get the bounded
    # logo wait below -- otherwise every expired-auth cleanup attempt would burn
    # TIMEOUT_QUICK waiting for a logo that will never show (PR #492 review).
    try:
        on_login_page = _on_login_page(page.url, HOMEPAGE_LOGIN_KEYWORDS)
    except Exception:  # noqa: BLE001
        return False
    if not on_login_page:
        # Not a login page -> this is (or is becoming) the authenticated
        # homepage. The 2026.05+ dashboard is a shadcn SPA that mounts the logo
        # a few seconds after the `load` event (and Workbench redirects the root
        # URL into an active session's workspace when sessions exist), so use a
        # bounded wait, not a one-shot is_visible(): a snapshot races hydration
        # and wrongly concludes "not authenticated", aborting the sweep with a
        # misleading expired-session warning even though the session list is
        # reachable -- the same race _wait_for_session_list guards against for
        # the row checkboxes (issue #491).
        try:
            logo.wait_for(state="visible", timeout=TIMEOUT_QUICK)
            return True  # already authenticated (e.g. the in-test page)
        except Exception:  # noqa: BLE001
            return False  # not a login page, but no homepage logo either
    # The OIDC sign-in page renders a "Sign in with OpenID" button. Wait briefly
    # so a slow sign-in page is detected reliably rather than raced.
    try:
        sso_button = page.get_by_role("button", name=re.compile(r"sign in", re.IGNORECASE)).first
        sso_button.wait_for(state="visible", timeout=TIMEOUT_QUICK)
    except Exception:  # noqa: BLE001
        return False
    # A username field means this is a password form, not silent SSO -- nothing
    # we can complete headlessly, so don't click a blank submit.
    try:
        if page.locator(LoginPage.USERNAME).is_visible():
            return False
    except Exception:  # noqa: BLE001
        pass
    try:
        sso_button.click()
        logo.wait_for(state="visible", timeout=TIMEOUT_PAGE_LOAD)
        return True
    except Exception:  # noqa: BLE001
        return False  # no valid IdP session to complete SSO silently


# True once a session row is painted or the homepage's initial session-model fetch
# (``.../model?timestamp=0``) has finished, i.e. the list can no longer be late.
_SESSION_LIST_SETTLED_JS = """() => !!document.querySelector("[aria-label^='select ']")
    || performance.getEntriesByType('resource').some(
        e => /\\/model\\?timestamp=0(&|$)/.test(e.name) && e.responseEnd > 0)"""
_NEXT_PAINT_JS = "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"


def _wait_for_session_list(page: Page) -> None:
    """Wait for the client-rendered session table before enumerating rows.

    The 2026.05+ homepage is a shadcn SPA that fetches and paints the session
    list *after* the page ``load`` event fires, so enumerating the row
    checkboxes immediately after ``goto``/``reload`` can see zero rows even
    when sessions exist -- which made the UI sweep silently no-op and orphan
    sessions (issue #467).  Wait first for the homepage shell (the New Session
    button, present regardless of session count -- this is the same readiness
    signal ``assert_homepage_loaded`` uses), then for the first session-row
    checkbox *or* the empty-state message, so an account with no sessions
    returns at once instead of waiting out the timeout.  The empty message only
    counts once the page's initial session-model fetch has finished (the
    homepage long-polls, so the network never goes idle); if that cannot be
    confirmed, keep waiting for a row until the time budget runs out.  If
    nothing appears, return quietly and let the caller enumerate zero.
    Best-effort: never raises.
    """
    started = time.monotonic()
    try:
        page.locator(Homepage.NEW_SESSION_BUTTON).first.wait_for(
            state="visible", timeout=TIMEOUT_PAGE_LOAD
        )
    except Exception:  # noqa: BLE001
        pass
    rows = page.locator("[aria-label^='select ']")
    try:
        rows.or_(page.locator(Homepage.SESSION_LIST_EMPTY)).first.wait_for(
            state="visible", timeout=TIMEOUT_PAGE_LOAD
        )
        if rows.count() > 0:
            return
        remaining = TIMEOUT_PAGE_LOAD - int((time.monotonic() - started) * 1000)
        # Playwright reads timeout=0 as "no timeout", so a spent budget skips the wait.
        if remaining <= 0:
            return
        # Whichever comes first: a row paints, or the model fetch ends with no sessions.
        page.wait_for_function(_SESSION_LIST_SETTLED_JS, timeout=remaining)
        if rows.count() == 0:
            # Let React paint the fetched rows before trusting the empty state.
            page.evaluate(_NEXT_PAINT_JS)
    except Exception:  # noqa: BLE001
        pass


def quit_vip_sessions_via_ui(
    page: Page, base_url: str, *, max_iterations: int = 10, owner: str | None = None
) -> int:
    """Quit orphaned VIP-named sessions through the homepage UI.

    Fallback for deployments whose session API is unreachable (see
    :meth:`~vip.clients.workbench.WorkbenchClient.sessions_api_reachable`) or
    where the cookie/API sweep is a no-op (the DELETE call "succeeds" without
    actually terminating the session -- issue #467).  *owner* scopes the sweep
    to one xdist worker's own sessions; leave it ``None`` for a global sweep.
    Navigates to the homepage, selects only VIP-named session rows (validated
    via :func:`is_vip_session_for_owner`), clicks Quit, and dismisses any
    confirmation/force-quit dialogs, repeating until no VIP rows remain or
    *max_iterations* is hit.  Never uses "Quit All".  Best-effort: all
    Playwright errors are swallowed and it never raises.  Returns the number
    of distinct VIP sessions a quit was issued for (a session that persists
    across iterations is counted once, not per attempt).
    """
    quit_names: set[str] = set()
    first_rows: int | None = None
    first_vip: int | None = None
    try:
        # The session list lives on the homepage at the site root (same URL the
        # tests use via ``page.goto(workbench_url)``), NOT at ``/home`` -- on WB
        # 2026.06 ``/home`` does not render the session table, so the sweep saw
        # zero rows and orphaned sessions (issue #467).
        page.goto(base_url.rstrip("/"), wait_until="load", timeout=TIMEOUT_PAGE_LOAD)
        if not _complete_sso_if_needed(page):
            logger.warning(
                "UI cleanup at %s: could not reach an authenticated homepage "
                "(Workbench redirected to its OIDC sign-in page and the cached session "
                "could not silently complete SSO -- it may have expired). Quit 0 sessions.",
                base_url,
            )
            return 0
        _wait_for_session_list(page)
        for _ in range(max_iterations):
            checkboxes = page.locator("[aria-label^='select ']")
            labels = [
                checkboxes.nth(i).get_attribute("aria-label") or ""
                for i in range(checkboxes.count())
            ]
            vip_names = vip_names_from_select_labels(labels, owner)
            # Record the state on the first pass so the closing summary can
            # report what the sweep actually saw (and whether it cleared it).
            if first_rows is None:
                first_rows = len(labels)
                first_vip = len(vip_names)
            if not vip_names:
                break
            selected: list[str] = []
            for name in vip_names:
                try:
                    page.locator(Homepage.session_checkbox(name)).first.click(timeout=TIMEOUT_QUICK)
                    selected.append(name)
                except Exception as exc:  # noqa: BLE001
                    # A row can detach or a click can time out for any Playwright reason
                    # between listing and clicking; skip this session, not the whole sweep.
                    logger.warning(
                        "UI cleanup: could not select session %r at %s: %s", name, base_url, exc
                    )
                    continue
            if not selected:
                break
            try:
                page.locator(Homepage.QUIT_BUTTON).first.click(timeout=TIMEOUT_QUICK)
            except Exception as exc:  # noqa: BLE001
                # Same rationale as the row-click above, but with no Quit click there is
                # nothing left to do this iteration, so stop instead of continuing on.
                logger.warning(
                    "UI cleanup: could not click the Quit button at %s: %s", base_url, exc
                )
                break
            # Confirm/force-quit dialogs are optional -- a normal quit completes
            # without them (see session_cleaned_up). Probe each within a short
            # window so an absent dialog doesn't dominate runtime; if one does
            # appear, click it with the normal timeout so a present-but-slow
            # dialog still completes (a short click timeout could drop it).
            for sel in (Homepage.CONFIRM_QUIT, Homepage.FORCE_QUIT, Homepage.CONFIRM_FORCE_QUIT):
                dialog = page.locator(sel)
                try:
                    dialog.wait_for(state="visible", timeout=TIMEOUT_DIALOG_PROBE)
                except Exception:  # noqa: BLE001
                    continue
                try:
                    dialog.first.click(timeout=TIMEOUT_QUICK)
                except Exception:  # noqa: BLE001
                    pass
            quit_names.update(selected)
            try:
                page.reload(wait_until="load", timeout=TIMEOUT_PAGE_LOAD)
            except Exception as exc:  # noqa: BLE001
                # A reload can fail for any navigation reason; without it the session list
                # can't be re-checked, so stop the sweep instead of looping on stale state.
                logger.warning("UI cleanup: could not reload %s after quitting: %s", base_url, exc)
                break
            _complete_sso_if_needed(page)  # a reload can bounce back to sign-in
            _wait_for_session_list(page)
    except Exception as exc:  # noqa: BLE001
        # This sweep is a best-effort fallback (see docstring); any unexpected failure in
        # the navigate/select/quit/reload sequence is caught here so a broken deployment
        # never fails the test run itself.
        logger.warning("UI cleanup at %s failed before completing: %s", base_url, exc)
    # One always-visible summary so the sweep is never a silent black box.
    if first_rows == 0:
        logger.info(
            "UI cleanup at %s: no VIP session rows were visible; nothing to quit.",
            base_url,
        )
    elif first_vip and len(quit_names) < first_vip:
        logger.warning(
            "UI cleanup at %s: found %d VIP session(s) across %d visible row(s) but only "
            "confirmed %d quit; some may still be running.",
            base_url,
            first_vip,
            first_rows,
            len(quit_names),
        )
    else:
        logger.info(
            "UI cleanup at %s: quit %d VIP session(s) (%s row(s) visible).",
            base_url,
            len(quit_names),
            first_rows if first_rows is not None else "?",
        )
    return len(quit_names)
