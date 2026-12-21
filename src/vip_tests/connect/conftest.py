"""Connect test fixtures and shared step definitions."""

from __future__ import annotations

import io
import tarfile
import uuid

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from pytest_bdd import given

from vip.clients.connect_pages import Dashboard, LoginPage
from vip.timeouts import TIMEOUT_PAGE_LOAD, TIMEOUT_QUICK

pytestmark = [pytest.mark.connect, pytest.mark.xdist_group("connect")]


@given("Connect is accessible at the configured URL")
def connect_accessible(connect_client):
    assert connect_client is not None, "Connect client not configured"
    status = connect_client.health()
    assert status < 400, f"Connect returned HTTP {status}"


@given("a valid API key is configured")
def api_key_configured(vip_config):
    assert vip_config.connect.api_key, (
        "VIP_CONNECT_API_KEY is not set. Set it in vip.toml or as an environment variable."
    )


# Providers whose sign-in is Connect's own username/password form (LDAP checks the
# password against the directory behind the same form), so a wrong password can be submitted.
_NATIVE_FORM_PROVIDERS = ("password", "ldap")


def native_form_provider(auth_provider: str) -> bool:
    """Whether *auth_provider* signs in through Connect's own password form."""
    return auth_provider in _NATIVE_FORM_PROVIDERS


def starts_signed_out(node, auth_provider: str) -> bool:
    """Whether the Connect login scenario *node* must start without stored auth state.

    Under LDAP the login scenario keeps the session --headless-auth signed in with
    through the form; only the wrong-password scenario needs a logged-out browser.
    """
    name = getattr(node, "originalname", node.name)
    if name == "test_connect_login_wrong_password":
        return native_form_provider(auth_provider)
    return name == "test_connect_login_ui" and auth_provider == "password"


def assert_authenticated(page) -> None:
    """Fail unless the dashboard shows the account menu only a signed-in user gets.

    The URL is not evidence: Connect's `/__login__` redirects to the dashboard
    login route before any credential is submitted.
    """
    try:
        page.locator(Dashboard.CURRENT_USER).wait_for(state="visible", timeout=TIMEOUT_PAGE_LOAD)
    except PlaywrightTimeoutError:
        raise AssertionError(
            f"No account menu ({Dashboard.CURRENT_USER}) appeared at {page.url}; "
            "the session is not authenticated"
        ) from None


def assert_not_authenticated(page) -> None:
    """Fail if the account menu appears, or the login form is gone, after a login attempt."""
    try:
        page.locator(Dashboard.CURRENT_USER).wait_for(state="visible", timeout=TIMEOUT_QUICK)
    except PlaywrightTimeoutError:
        pass  # No account menu within the window: the login was rejected.
    else:
        raise AssertionError("The account menu appeared: the login was accepted")
    assert page.locator(LoginPage.FORM).is_visible(), (
        f"The login form is gone at {page.url} but no account menu appeared"
    )


def unique_content_name(prefix: str) -> str:
    """Return *prefix* plus a random suffix, so creating it never collides with other content.

    ``ConnectClient.create_content`` deletes an existing item of the same name on a 409,
    so a fixed name could delete customer content or another run's item.
    """
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _make_tar_gz(files: dict[str, str]) -> bytes:
    """Create an in-memory tar.gz archive from a dict of {filename: content}."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()
