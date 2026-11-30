"""Performance test fixtures and the skip guards shared by the step modules.

The guards live here, not in the step files, so selftests can import them: a
step module registers scenarios at import time, which fails when it is imported
from inside a test body (see AGENTS.md).
"""

from __future__ import annotations

import time

import httpx
import pytest

from vip import attest
from vip.client_auth import build_client_auth

pytestmark = pytest.mark.performance

_LOGIN_PATHS = {
    "Connect": "/__login__",
    "Workbench": "",
    "Package Manager": "",
}


def check_user_count(users: int, performance_config) -> None:
    """Skip if this user count is not in the configured list."""
    if users not in performance_config.load_user_counts:
        attest.not_applicable(
            f"{users} users not in load_user_counts ({performance_config.load_user_counts})"
        )


def require_pm_token(pm_config) -> None:
    """Report the check as unproven when Package Manager has no token."""
    if not pm_config.token:
        attest.unproven("Package Manager token is not configured")


def require_pm_url_and_token(pm_config) -> None:
    """Skip when Package Manager is not configured, and report no token as unproven.

    Running load against PM's authenticated endpoints without a token produces
    401s that masquerade as load-capacity results rather than surfacing a
    configuration error.
    """
    if not pm_config.url:
        attest.not_applicable("Package Manager URL is not configured")
    require_pm_token(pm_config)


def measure_login_page(product: str, vip_config, performance_config) -> float:
    """Return the seconds taken to load *product*'s login page."""
    product_key = product.lower().replace(" ", "_")
    pc = vip_config.product_config(product_key)
    if not pc.is_configured:
        attest.not_applicable(f"{product} is not configured")
    path = _LOGIN_PATHS[product]
    url = f"{pc.url}{path}"
    auth = build_client_auth(vip_config, product_key, pc.url)
    try:
        start = time.monotonic()
        resp = httpx.get(
            url,
            follow_redirects=True,
            timeout=performance_config.page_load_timeout * 3,
            verify=vip_config.verify,
            auth=auth,
        )
        elapsed = time.monotonic() - start
    except (httpx.ConnectError, httpx.ProxyError, httpx.ConnectTimeout) as exc:
        # Connectivity problem between the test runner and the product URL
        # (proxy/firewall/DNS/closed port) is not a login-performance finding.
        # We catch exactly these three pre-connect failures (not the broader
        # httpx.TransportError) so that mid-transfer errors like ReadError or
        # ReadTimeout still surface as hard failures rather than silently skipping.
        # Reachability itself is already verified by the prerequisites suite
        # (test_components.py), so a skip here avoids double-reporting.
        attest.unproven(
            f"{product} login URL not reachable from test runner "
            f"({url}): {exc}. Check network path, proxy configuration, "
            "DNS resolution, and that the port is open from the runner."
        )
    resp.raise_for_status()
    return elapsed
