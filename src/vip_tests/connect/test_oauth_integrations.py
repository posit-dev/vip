"""Step definitions for the Connect OAuth integration check."""

from __future__ import annotations

import httpx
from pytest_bdd import given, scenario, then, when

from vip import attest
from vip_tests.connect.oauth import (
    SERVICE_ACCOUNT,
    endpoints_to_probe,
    integration_auth_type,
    matching_integrations,
    missing_integrations,
    probe_endpoint,
)


@scenario("test_oauth_integrations.feature", "Configured OAuth integrations exist and respond")
def test_oauth_integrations_exist():
    pass


@given("OAuth integrations are configured for Connect in vip.toml")
def oauth_integrations_configured(vip_config):
    if not vip_config.connect.oauth_integrations:
        attest.not_applicable("No Connect OAuth integrations listed in vip.toml")


@when("I look up each configured OAuth integration", target_fixture="oauth_lookup")
def look_up_integrations(connect_client, vip_config):
    try:
        integrations = connect_client.list_oauth_integrations()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (402, 404):
            attest.unproven(
                f"Connect answered HTTP {status} for its OAuth integrations API, so VIP cannot "
                "check the integrations listed in vip.toml (the server may predate the feature "
                "or its license may not include it)"
            )
        raise
    expected = vip_config.connect.oauth_integrations
    found = matching_integrations(expected, integrations)
    return {"integrations": integrations, "found": found}


@then("every configured integration exists on Connect")
def every_integration_exists(vip_config, oauth_lookup):
    missing = missing_integrations(
        vip_config.connect.oauth_integrations, oauth_lookup["integrations"]
    )
    assert not missing, f"OAuth integrations missing on Connect: {missing}"


@then("every integration's endpoints respond")
def integration_endpoints_respond(connect_client, vip_config, oauth_lookup):
    failures: list[str] = []
    for item in oauth_lookup["found"]:
        name = item.get("name")
        if integration_auth_type(item) == SERVICE_ACCOUNT:
            verdict = connect_client.verify_oauth_integration(item["guid"])
            if verdict["status"] != 200:
                failures.append(
                    f"{name}: verify returned HTTP {verdict['status']} {verdict['error']}"
                )
        for key, url in endpoints_to_probe(item).items():
            result = probe_endpoint(key, url, verify=vip_config.verify, proxy=vip_config.proxy)
            if not result["ok"]:
                failures.append(f"{name}: {key} {url} -> {result.get('error')}")
    assert not failures, "OAuth integration checks failed:\n" + "\n".join(failures)
