"""Step definitions for the Connect viewer OAuth token exchange.

Registers a throwaway custom Viewer integration backed by the IdP named under
``[connect.oauth_token_exchange]``, deploys a small content item associated with it,
signs the test user in to the integration in the browser, and checks that the content
receives the viewer's access token. The integration and the content are deleted afterwards.
"""

from __future__ import annotations

import json
import time
from urllib.parse import urlparse

import httpx
import pytest
from pytest_bdd import given, scenario, then, when

from vip import attest
from vip.timeouts import TIMEOUT_PAGE_LOAD, scaled
from vip_tests.connect.conftest import _make_tar_gz
from vip_tests.connect.oauth import (
    INTEGRATION_NAME_PREFIX,
    STALE_INTEGRATION_SECONDS,
    build_exchange_bundle,
    connect_api_integration_config,
    content_environment,
    run_integration_name,
    viewer_integration_config,
)

_CONTENT_NAME = "vip-oauth-exchange-test"


@scenario("test_oauth_exchange.feature", "A viewer's OAuth access token reaches content")
def test_oauth_token_exchange():
    pass


@pytest.fixture(scope="session")
def oauth_exchange_integration(connect_client, vip_config):
    """The registered integration's GUID; the integration is deleted at the end of the run.

    The registration lasts the whole run, rather than one scenario, so a later check of
    the integrations listed in vip.toml can name it.
    """
    exchange = vip_config.connect.oauth_token_exchange
    connect_client.cleanup_oauth_integrations(
        INTEGRATION_NAME_PREFIX, older_than_seconds=STALE_INTEGRATION_SECONDS
    )
    try:
        created = connect_client.create_oauth_integration(
            run_integration_name(),
            viewer_integration_config(exchange),
            description="Created by VIP to test the credential exchange",
        )
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (402, 403, 404):
            attest.unproven(
                f"Connect refused to register a custom OAuth integration (HTTP {status}): the "
                "API key must belong to an administrator, and the server needs a version and "
                "license that include OAuth integrations"
            )
        raise
    yield created["guid"]
    connect_client.delete_oauth_integration(created["guid"])


@pytest.fixture(scope="session")
def oauth_connect_api_integration(connect_client, oauth_exchange_integration):
    """A Connect API integration: the content trades the viewer's session token for a key.

    The credential exchange must be made by the content's owner. This hands the content a
    short-lived key bound to its own process, instead of the API key VIP runs with.
    """
    try:
        created = connect_client.create_oauth_integration(
            run_integration_name("connect-api"),
            connect_api_integration_config(),
            template="connect",
            description="Created by VIP to test the credential exchange",
        )
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (402, 403, 404):
            attest.unproven(
                f"Connect refused to register a Connect API integration (HTTP {status}), which "
                "the exchange content needs to authenticate its credential request"
            )
        raise
    yield created["guid"]
    connect_client.delete_oauth_integration(created["guid"])


@given("a token exchange is configured in vip.toml")
def token_exchange_configured(vip_config):
    if vip_config.connect.oauth_token_exchange is None:
        attest.not_applicable("No [connect.oauth_token_exchange] table in vip.toml")


@given("a custom Viewer OAuth integration is registered on Connect")
def integration_registered(oauth_exchange_integration, oauth_connect_api_integration):
    assert oauth_exchange_integration
    assert oauth_connect_api_integration


@when(
    "a content item that requests the viewer's access token is deployed",
    target_fixture="exchange_state",
)
def deploy_exchange_content(
    connect_client,
    vip_config,
    oauth_exchange_integration,
    oauth_connect_api_integration,
    _connect_created_guids,
):
    python_versions = connect_client.python_versions()
    if not python_versions:
        attest.unproven("Connect has no Python installation to run the exchange content")
    content = connect_client.create_content(_CONTENT_NAME)
    guid = content["guid"]
    _connect_created_guids.append(guid)
    connect_client.set_content_environment(
        guid,
        content_environment(
            server=connect_client.base_url,
            integration_guid=oauth_exchange_integration,
            connect_api_integration_guid=oauth_connect_api_integration,
            insecure=vip_config.insecure,
        ),
    )
    ca_pem = vip_config.ca_bundle.read_text(encoding="utf-8") if vip_config.ca_bundle else None
    files = build_exchange_bundle(python_versions[0], ca_pem=ca_pem, insecure=vip_config.insecure)
    bundle = connect_client.upload_bundle(guid, _make_tar_gz(files))
    task_id = connect_client.deploy_bundle(guid, bundle["id"])["task_id"]
    timeout = vip_config.connect.deploy_timeout
    task = connect_client.wait_for_task(task_id, timeout=timeout)
    output = "\n".join(task.get("output", []) or [])
    assert task.get("finished"), f"Deployment did not finish within {timeout}s\n{output}"
    assert task.get("code") == 0, f"Deployment failed: {task.get('error')}\n{output}"
    connect_client.set_content_oauth_integrations(
        guid, [oauth_exchange_integration, oauth_connect_api_integration]
    )
    return {
        "guid": guid,
        "integration": oauth_exchange_integration,
        "content_url": content.get("content_url") or f"{connect_client.base_url}/content/{guid}/",
    }


@when("I sign in to the integration as the test user")
def sign_in_to_integration(page, connect_url, exchange_state):
    login_url = f"{connect_url}/__oauth__/integrations/{exchange_state['integration']}/login"
    page.goto(login_url, wait_until="load", timeout=TIMEOUT_PAGE_LOAD * 4)
    host = urlparse(page.url).hostname
    assert host == urlparse(connect_url).hostname, (
        f"The integration login did not return to Connect; the browser is at {page.url}. "
        "The identity provider asked for credentials instead of reusing the signed-in session."
    )


@when("I open the content item", target_fixture="exchange_result")
def open_content_item(page, exchange_state):
    deadline = time.monotonic() + scaled(180)
    last = "no response"
    while time.monotonic() < deadline:
        resp = page.goto(exchange_state["content_url"], timeout=scaled(60_000))
        text = resp.text() if resp is not None else ""
        try:
            payload = json.loads(text)
        except ValueError:
            payload = None
        if isinstance(payload, dict) and ("has_access_token" in payload or "error" in payload):
            return payload
        last = f"HTTP {resp.status if resp is not None else '?'}: {text[:300]}"
        time.sleep(3)
    pytest.fail(f"The content item never answered with a JSON result; last response: {last}")


@then("the content item receives an OAuth access token")
def content_received_token(exchange_result):
    assert exchange_result.get("has_access_token") is True, (
        f"The content item did not receive an access token: {exchange_result}"
    )
    assert exchange_result.get("token_type"), f"No token_type in {exchange_result}"
