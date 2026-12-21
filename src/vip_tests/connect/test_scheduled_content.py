"""Step definitions for Connect scheduled content tests.

The scenario deploys a small static report, gives it a one-minute schedule and
waits for Connect to render it again without being asked.  The content is
tagged ``_vip_test``; the schedule and the content are removed on pass or
fail so the scenario is safe on a customer server.
"""

from __future__ import annotations

import logging
import time

import httpx
import pytest
from pytest_bdd import scenario, then, when

from vip import attest
from vip.output import info
from vip.timeouts import scaled
from vip_tests.connect.bundles import build_quarto_bundle_files
from vip_tests.connect.conftest import _make_tar_gz, unique_content_name

logger = logging.getLogger(__name__)

# Connect renders a schedule that is already due on its next scheduler pass,
# then once a minute, so three minutes allows for a slow pass and a slow render.
_RENDERING_WAIT_SECONDS = 180
_POLL_SECONDS = 5


@scenario("test_scheduled_content.feature", "A scheduled report is rendered again on its own")
def test_scheduled_report_renders():
    pass


@pytest.fixture
def schedule_state(connect_client):
    """Per-scenario state; removes any schedule still in place at teardown."""
    state: dict = {}
    yield state
    schedule_id = state.get("schedule_id")
    if schedule_id is None:
        return
    try:
        connect_client.delete_schedule(schedule_id)
    except Exception:
        # Best-effort: the content cleanup fixture deletes the item, which
        # removes its schedule, so a failed removal here must not fail the test.
        logger.warning("could not remove schedule %s", schedule_id, exc_info=True)


def _unproven_if_forbidden(exc: httpx.HTTPStatusError, action: str) -> None:
    if exc.response.status_code == 403:
        attest.unproven(
            f"The Connect user is not allowed to {action} (HTTP 403); "
            "use an API key for a publisher or administrator"
        )


@when("I create a VIP test content item for a scheduled report", target_fixture="schedule_state")
def create_content(connect_client, schedule_state, _connect_created_guids):
    try:
        content = connect_client.create_content(unique_content_name("vip-scheduled-test"))
    except httpx.HTTPStatusError as exc:
        _unproven_if_forbidden(exc, "publish content")
        raise
    _connect_created_guids.append(content["guid"])
    schedule_state.update(guid=content["guid"], app_id=content["id"])
    return schedule_state


@when("I deploy a minimal Quarto report and wait for it to render")
def deploy_report(connect_client, schedule_state, vip_config):
    quarto_versions = connect_client.quarto_versions()
    if not quarto_versions:
        attest.not_applicable("No Quarto installations available on Connect")
    files = build_quarto_bundle_files(quarto_versions, connect_client.r_versions())
    guid = schedule_state["guid"]
    bundle = connect_client.upload_bundle(guid, _make_tar_gz(files))
    task_id = connect_client.deploy_bundle(guid, bundle["id"])["task_id"]
    timeout = vip_config.connect.deploy_timeout
    task = connect_client.wait_for_task(task_id, timeout=timeout)
    if not task.get("finished"):
        pytest.fail(f"Deployment did not complete within {timeout} seconds")
    if task.get("code") != 0:
        output = "\n".join(task.get("output", []) or [])
        pytest.fail(f"Deployment failed: {task.get('error', 'unknown error')}\n\n{output}")
    variants = connect_client.list_variants(guid)
    default = next((v for v in variants if v.get("is_default")), None)
    if default is None:
        pytest.fail(f"The deployed report has no default variant: {variants!r}")
    schedule_state["variant_id"] = default["id"]
    schedule_state["baseline"] = {r["id"] for r in connect_client.list_renderings(default["id"])}


@when("I give the report a one-minute schedule")
def schedule_report(connect_client, schedule_state):
    try:
        schedule = connect_client.create_schedule(
            schedule_state["app_id"], schedule_state["variant_id"], every_minutes=1
        )
    except httpx.HTTPStatusError as exc:
        _unproven_if_forbidden(exc, "schedule content")
        raise
    schedule_state["schedule_id"] = schedule["id"]


@then("a new rendering of the report appears within three minutes")
def new_rendering_appears(connect_client, schedule_state):
    deadline = time.monotonic() + scaled(_RENDERING_WAIT_SECONDS)
    baseline = schedule_state["baseline"]
    while True:
        new = [
            r
            for r in connect_client.list_renderings(schedule_state["variant_id"])
            if r["id"] not in baseline
        ]
        if new:
            info(f">>> scheduled render appeared: rendering {new[0]['id']}")
            return
        if time.monotonic() >= deadline:
            history = connect_client.list_renderings(schedule_state["variant_id"])
            pytest.fail(
                f"No new rendering appeared within {_RENDERING_WAIT_SECONDS} seconds of "
                f"scheduling (schedule {schedule_state['schedule_id']}); "
                f"{len(history)} rendering(s) exist, all present before the schedule"
            )
        time.sleep(_POLL_SECONDS)


@then("I remove the schedule and the test content")
def remove_schedule_and_content(connect_client, schedule_state):
    connect_client.delete_schedule(schedule_state.pop("schedule_id"))
    connect_client.delete_content(schedule_state["guid"])
