"""Step definitions for the Workbench OAuth integration check.

Workbench keeps its OAuth integrations in ``/etc/rstudio/oauth-clients.conf`` (and the
Databricks and Snowflake settings) and exposes no API that lists or verifies them. Each
user receives a token only inside a session, after an interactive authorization. VIP
therefore cannot check an integration list for Workbench, and says so instead of passing.
"""

from __future__ import annotations

import pytest
from pytest_bdd import given, scenario, then

from vip import attest

# Needs no session, so it runs with the other session-free checks, before sign-out.
pytestmark = pytest.mark.order(20)


@scenario("test_oauth_integrations.feature", "Configured OAuth integrations can be verified")
def test_workbench_oauth_integrations():
    pass


@given("OAuth integrations are configured for Workbench in vip.toml")
def workbench_oauth_integrations_configured(vip_config):
    if not vip_config.workbench.oauth_integrations:
        attest.not_applicable("No Workbench OAuth integrations listed in vip.toml")


@then("VIP can verify the configured Workbench integrations")
def workbench_integrations_cannot_be_verified(vip_config):
    attest.unproven(
        f"Workbench integrations {vip_config.workbench.oauth_integrations} are listed in "
        "vip.toml, but Workbench has no API that lists or verifies OAuth integrations: they "
        "live in its configuration files, and a user receives a token only inside a session "
        "after an interactive authorization"
    )
