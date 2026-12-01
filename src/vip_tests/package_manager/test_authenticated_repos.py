"""Step definitions for Package Manager authenticated repository checks.

Authenticated repos require a token to download package content
(see https://docs.posit.co/rspm/admin/repositories.html#authenticated-repos).
These scenarios are all skipped when no PM token is configured.
"""

from __future__ import annotations

import httpx
from pytest_bdd import given, scenario, then, when

from vip import attest
from vip.http_semantics import assert_authenticated_ok, assert_unauthenticated_rejected


@scenario("test_authenticated_repos.feature", "At least one authenticated repository is configured")
def test_authenticated_repo_exists():
    pass


@scenario(
    "test_authenticated_repos.feature",
    "Authenticated repository denies access without a token",
)
def test_authenticated_repo_denies_without_token():
    pass


@scenario(
    "test_authenticated_repos.feature",
    "Authenticated repository allows access with a token",
)
def test_authenticated_repo_allows_with_token():
    pass


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


@given("Package Manager is running")
def pm_running(pm_client):
    assert pm_client is not None, "Package Manager client not configured"
    status = pm_client.health()
    assert status < 400, f"Package Manager returned HTTP {status}"


@given("a Package Manager token is configured")
def pm_token_configured(vip_config):
    if not vip_config.package_manager.token:
        attest.not_applicable(
            "No Package Manager token configured "
            "(set [package_manager].token or VIP_PACKAGE_MANAGER_TOKEN)"
        )


@given("an authenticated repository is configured", target_fixture="auth_repo")
def authenticated_repo(pm_client):
    auth_repos = pm_client.list_authenticated_repos()
    if not auth_repos:
        attest.not_applicable("No authenticated repositories configured in Package Manager")
    testable = [r.get("name") for r in auth_repos if r.get("name") is not None]
    if not testable:
        types = sorted({r.get("type", "?") for r in auth_repos})
        attest.unproven(
            f"No authenticated repositories have a name to query via "
            f"/__api__/repos/{{name}}/packages (found types: {types})"
        )
    return testable[0]


@when("I list authenticated repositories", target_fixture="auth_repo_list")
def list_authenticated_repos(pm_client):
    return pm_client.list_authenticated_repos()


@when(
    "I query the authenticated repository without a token",
    target_fixture="unauth_response",
)
def query_without_token(pm_client, auth_repo):
    return httpx.get(
        f"{pm_client.base_url}/__api__/repos/{auth_repo}/packages",
        timeout=15,
        verify=pm_client.verify,
    )


@when(
    "I query the authenticated repository with the configured token",
    target_fixture="auth_response",
)
def query_with_token(pm_client, vip_config, auth_repo):
    return pm_client._client.get(f"{pm_client.base_url}/__api__/repos/{auth_repo}/packages")


@then("at least one authenticated repository exists")
def auth_repos_exist(auth_repo_list):
    if not auth_repo_list:
        attest.not_applicable("No authenticated repositories configured in Package Manager")
    assert len(auth_repo_list) > 0


@then("access is denied")
def access_denied(unauth_response):
    assert_unauthenticated_rejected(
        unauth_response,
        accepted=(401, 403, 404),
        subject="Unauthenticated request to the authenticated repository",
    )


@then("the repository responds successfully")
def repo_responds(auth_response):
    assert_authenticated_ok(auth_response, subject="Authenticated request to the repository")
