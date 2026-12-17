"""Step definitions for private repository checks."""

from __future__ import annotations

from pytest_bdd import given, scenario, then, when

from vip import attest


@scenario("test_private_repos.feature", "Private repositories are reachable")
def test_private_repos():
    pass


@given("Package Manager is running")
def pm_running(pm_client):
    assert pm_client is not None


@given("private repositories are configured", target_fixture="private_repos")
def private_repos_configured(pm_client):
    repos = pm_client.list_repos()
    # Heuristic: repos that are not the built-in CRAN/PyPI mirrors.
    private = [
        r for r in repos if r.get("private", False) or "internal" in r.get("name", "").lower()
    ]
    if not private:
        attest.not_applicable("No private repositories configured")
    return private


@when("I query each private repository", target_fixture="repo_responses")
def query_private_repos(pm_client, private_repos):
    results = []
    for repo in private_repos:
        name = repo["name"]
        query_url = f"{pm_client.base_url}/__api__/repos/{name}/packages"
        resp = pm_client._client.get(query_url)
        results.append({"name": name, "status": resp.status_code})
    return results


@then("each repository responds successfully")
def repos_respond(repo_responses):
    failures = [r for r in repo_responses if r["status"] >= 400]
    assert not failures, f"Private repos failed: {failures}"
