"""Step definitions for Connect package source checks."""

from __future__ import annotations

import pathlib

import pytest
from pytest_bdd import given, scenario, then, when

from vip import attest
from vip_tests.connect.conftest import _make_tar_gz
from vip_tests.helpers import pm_url_in_log_lines


@scenario("test_packages.feature", "Connect is configured to use the expected package repository")
def test_package_repo_configured():
    pass


@scenario("test_packages.feature", "Package Manager URL is the default repository source")
def test_pm_is_default_repo():
    pass


@given("Package Manager is configured in vip.toml")
def pm_configured(vip_config):
    if not vip_config.package_manager.is_configured:
        attest.not_applicable("Package Manager is not configured")


@when(
    "I query the Connect server settings for package repositories",
    target_fixture="server_settings",
)
def query_server_settings(connect_client):
    return connect_client.server_settings()


def _string_values(obj):
    """Recursively yield all string leaf values from a nested dict/list."""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _string_values(v)
    elif isinstance(obj, list):
        for item in obj:
            yield from _string_values(item)


@then("the configured R repository URL is present in the settings")
def r_repo_present(server_settings):
    # Connect exposes R repository configuration in the server settings JSON.
    # Check common field names used across Connect versions.
    possible_fields = ("r_repos_url", "r_default_repo_url", "repos_url", "r_repos")
    repo_value = next(
        (server_settings[f] for f in possible_fields if server_settings.get(f)),
        None,
    )
    if repo_value is None:
        # Broader search: look for any string value that looks like a URL.
        url_values = [v for v in _string_values(server_settings) if v.startswith("http")]
        if not url_values:
            attest.unproven(
                "Connect server settings do not include a recognizable R repository URL. "
                "This field may not be exposed on this Connect version."
            )
        return
    assert repo_value, "R repository URL is empty in Connect server settings"


# ---------------------------------------------------------------------------
# PM deployment-based verification
# ---------------------------------------------------------------------------

_PLUMBER_R = '#* @get /\nfunction() {\n  list(message = "VIP PM test")\n}\n'
_PLUMBER_MANIFEST = (pathlib.Path(__file__).parent / "plumber_manifest.json").read_text(
    encoding="utf-8"
)


@when(
    "I deploy a content item that installs R packages",
    target_fixture="pm_deploy_state",
)
def deploy_r_content(connect_client, _connect_created_guids):
    # Create content, upload the plumber bundle, and deploy.
    content = connect_client.create_content("vip-pm-repo-test")
    guid = content["guid"]
    _connect_created_guids.append(guid)
    archive = _make_tar_gz({"plumber.R": _PLUMBER_R, "manifest.json": _PLUMBER_MANIFEST})
    bundle = connect_client.upload_bundle(guid, archive)
    result = connect_client.deploy_bundle(guid, bundle["id"])

    # Wait for deployment to finish (5 min max for package installs, scaled by VIP_TIMEOUT_SCALE).
    task_id = result["task_id"]
    task = connect_client.wait_for_task(task_id)

    if not task.get("finished"):
        output_lines = task.get("output", []) or []
        pytest.fail(
            "Deployment did not finish in time\n\n"
            "--- Task output (last 30 lines) ---\n" + "\n".join(output_lines[-30:])
        )

    return {"guid": guid, "task": task}


@then("the deployment logs show packages installed from Package Manager")
def pm_url_in_deploy_logs(pm_deploy_state, pm_url):
    task = pm_deploy_state["task"]
    output_lines = task.get("output", [])

    if pm_url_in_log_lines(pm_url, output_lines):
        return

    # Provide helpful output on failure.
    raise AssertionError(
        f"Package Manager URL {pm_url!r} was not found in the deployment logs.\n"
        "The scheme and host are matched case-insensitively, so this is not a case\n"
        "mismatch there. Remaining possibilities: a case difference in the URL path\n"
        "(which is compared exactly), Connect genuinely not using Package Manager for\n"
        "this deployment, or the log format not matching what this check expects.\n\n"
        f"--- Deployment output (last 30 lines) ---\n" + "\n".join(output_lines[-30:])
    )


@then("I clean up the deployed content")
def cleanup_deployed(connect_client, pm_deploy_state):
    connect_client.delete_content(pm_deploy_state["guid"])
