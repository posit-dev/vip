"""Resource profile detection and capping for the Workbench capacity scenarios."""

from __future__ import annotations

import logging
import re
import warnings
from urllib.parse import urlparse

from playwright.sync_api import Locator, Page, Response, expect
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from vip.clients.workbench_pages import NewSessionDialog
from vip_tests.workbench.timeouts import TIMEOUT_DIALOG, TIMEOUT_QUICK, TIMEOUT_SESSION_START

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Resource profile helpers
# Shared between test_session_capacity.py and test_session_capacity_k8s.py,
# both of which need to detect and skip resource profiles that Workbench
# renders as visible-but-disabled for the authenticated user.
# ---------------------------------------------------------------------------


class ResourceProfileDisabledError(Exception):
    """Raised when the target resource profile is present but disabled for the user.

    Workbench renders resource profiles the authenticated user is not entitled
    to (e.g. a group-restricted profile) as visible options with
    ``aria-disabled='true'`` / ``data-disabled``.  Clicking one just blocks
    until Playwright's timeout, so ``_launch_session`` raises this instead and
    lets the caller record the profile as unavailable and move on.
    """

    def __init__(self, profile: str) -> None:
        super().__init__(profile)
        self.profile = profile


class ResourceProfileNotOfferedError(ResourceProfileDisabledError):
    """Raised when no resource profile option matches the requested name at all.

    Callers treat it like a disabled profile: the profile was not exercised.
    """


def profile_option_index(texts: list[str], profile: str) -> int | None:
    """Index of the option that names *profile*, or None when none does.

    Workbench labels an option with the profile name plus a resource suffix, as in
    ``Small (1 CPU, 2GB RAM)``. Matching the whole name keeps ``Small`` from selecting
    ``Extra Small``, which a substring match would.
    """
    wanted = profile.strip()
    for index, text in enumerate(texts):
        label = text.strip()
        if label == wanted or label.startswith(f"{wanted} ("):
            return index
    return None


def select_profile_option(page: Page, profile: str) -> None:
    """Pick *profile* in the open custom resource-profile dropdown.

    Raises ``ResourceProfileNotOfferedError`` when no option names it and
    ``ResourceProfileDisabledError`` when its option is disabled for the user; both
    close the dialog first.
    """
    options = page.locator("[role='option']")
    options.first.wait_for(state="visible", timeout=TIMEOUT_QUICK)
    index = profile_option_index(options.all_text_contents(), profile)
    option = options.nth(index) if index is not None else None
    if option is None or _option_is_disabled(option):
        # Clicking a disabled option just blocks until timeout, so close the dialog
        # and let the caller record the profile as not exercised.
        page.keyboard.press("Escape")
        page.keyboard.press("Escape")
        expect(page.locator(NewSessionDialog.DIALOG)).to_be_hidden(timeout=TIMEOUT_DIALOG)
        if option is None:
            raise ResourceProfileNotOfferedError(profile)
        raise ResourceProfileDisabledError(profile)
    option.click(timeout=TIMEOUT_QUICK)


def _option_is_disabled(option: Locator) -> bool:
    """Return True if a ``[role='option']`` is disabled for the current user.

    Radix-based selects mark unavailable options with ``aria-disabled='true'``
    and an (empty-valued) ``data-disabled`` attribute; ``get_attribute``
    returns ``""`` for the latter, so test for presence rather than truthiness.
    """
    return (
        option.get_attribute("aria-disabled") == "true"
        or option.get_attribute("data-disabled") is not None
    )


def _is_launch_session_response(response: Response) -> bool:
    """Return True for the response to Workbench's ``launch_session`` POST."""
    return response.request.method == "POST" and urlparse(response.url).path.endswith(
        "launch_session"
    )


def submit_new_session_dialog(page: Page, session_name: str) -> None:
    """Launch from the open New Session dialog and wait for the launch RPC to finish.

    Workbench clears the launcher's typed name only after the ``launch_session``
    RPC returns, so waiting for it keeps the next dialog's name from being wiped.
    """
    name_field = page.locator(NewSessionDialog.SESSION_NAME)
    expect(name_field).to_have_value(session_name, timeout=TIMEOUT_QUICK)

    clicked = False
    try:
        with page.expect_response(_is_launch_session_response, timeout=TIMEOUT_SESSION_START):
            page.locator(NewSessionDialog.LAUNCH_BUTTON).click(timeout=TIMEOUT_QUICK)
            clicked = True
    except PlaywrightTimeoutError as exc:
        if not clicked:
            raise
        raise AssertionError(
            f"Workbench never answered the launch_session request for '{session_name}' "
            f"within {TIMEOUT_SESSION_START} ms; cannot tell whether the session launched."
        ) from exc

    expect(page.locator(NewSessionDialog.DIALOG)).to_be_hidden(timeout=TIMEOUT_DIALOG)


# Cap on how many auto-detected resource profiles the capacity scenarios launch
# at once (#631).  A deployment that *advertises* N profiles cannot necessarily
# run all N concurrently: the CI Workbench container offers Default, Small,
# Medium and Large, which together request 8 CPUs and 30 GB from a 4-vCPU
# runner, so launching every one measured the runner's limits rather than the
# deployment's.  An explicit ``workbench.session_profiles`` list is never
# capped -- that list is a deliberate statement about the deployment.
MAX_AUTO_DETECTED_PROFILES = 2

_PROFILE_CPU_RE = re.compile(r"(\d+(?:\.\d+)?)\s*v?CPUs?\b", re.IGNORECASE)
_PROFILE_MEM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(G|M)i?B\b", re.IGNORECASE)


def profile_size_key(name: str) -> tuple[float, float]:
    """Sort key approximating a resource profile's size from its dropdown label.

    Workbench renders each profile's allocation inline, e.g. ``Medium (2 CPUs,
    8GB RAM)``, so the label alone orders them smallest-first without asking
    the launcher.  A label carrying no parseable allocation sorts last: an
    unknown size is the one we least want to launch when capping.
    """
    cpu = _PROFILE_CPU_RE.search(name)
    mem = _PROFILE_MEM_RE.search(name)
    cpus = float(cpu.group(1)) if cpu else float("inf")
    if mem is None:
        return (cpus, float("inf"))
    # 1024, so these are mebibytes. The exact unit does not matter -- this is only
    # ever a sort key -- but the name should not claim otherwise.
    mebibytes = float(mem.group(1)) * (1024 if mem.group(2).upper() == "G" else 1)
    return (cpus, mebibytes)


def _quoted(names: list[str]) -> str:
    """Render *names* as a quoted, comma-separated list.

    Resource-profile labels embed their own commas, so an unquoted join produces
    an unparseable run-on list in the warning.
    """
    return ", ".join(repr(n) for n in names)


def cap_auto_detected_profiles(
    names: list[str], *, limit: int = MAX_AUTO_DETECTED_PROFILES
) -> list[str]:
    """Return at most *limit* of the auto-detected *names*, smallest first.

    Only for profiles discovered from the dropdown.  Launching every advertised
    profile at once exhausts a modest host, and a session that loses that
    contention fails the scenario for a reason that is not the deployment's
    capacity -- which is how the CI nightly came to fail on a different profile
    each run (#631).

    Capping is reported through both ``warnings.warn`` and the logger, matching
    :func:`oidc_login_lock`: VIP is a verification tool, so a run that
    exercised fewer profiles than the deployment offers must say so rather than
    report a narrower check as a full one.  ``limit`` of 0 or less disables the
    cap.
    """
    if limit <= 0 or len(names) <= limit:
        return list(names)
    ordered = sorted(names, key=profile_size_key)
    chosen, dropped = ordered[:limit], ordered[limit:]
    # Labels contain commas of their own ("Medium (2 CPUs, 8GB RAM)"), so a bare
    # ", " join reads as one run-on list. Quote each label to keep the boundaries
    # visible.
    message = (
        f"Auto-detected {len(names)} enabled resource profiles; launching only the "
        f"{limit} smallest ({_quoted(chosen)}) and skipping {_quoted(dropped)}. "
        "Launching every advertised profile at once exhausts a modest host and fails "
        "the scenario for a reason that is not the deployment's capacity. Set "
        "workbench.session_profiles in vip.toml to choose the profiles explicitly; "
        "an explicit list is never capped."
    )
    warnings.warn(message, stacklevel=2)
    logger.warning(message)
    return chosen
