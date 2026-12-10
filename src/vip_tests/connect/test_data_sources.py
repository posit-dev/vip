"""Step definitions for Connect external data source tests."""

from __future__ import annotations

from pytest_bdd import given, scenario, then, when

from vip import attest
from vip_tests.helpers import check_data_source_connectivity


@scenario("test_data_sources.feature", "External data sources are reachable from Connect")
def test_data_sources_reachable():
    pass


@given("external data sources are configured in vip.toml")
def data_sources_configured(data_sources):
    if not data_sources:
        attest.not_applicable("No data sources configured in vip.toml")


@when("I test connectivity to each data source", target_fixture="ds_results")
def check_connectivity_to_each_data_source(data_sources, vip_config):
    if vip_config.insecure:
        verify: bool | str = False
    elif vip_config.ca_bundle is not None:
        verify = str(vip_config.ca_bundle)
    else:
        verify = True
    return check_data_source_connectivity(data_sources, verify=verify)


@then("all data sources respond successfully")
def all_ok(ds_results):
    failures = [r for r in ds_results if not r["ok"] and not r.get("unprobed")]
    assert not failures, f"Data source failures: {failures}"
    unprobed = [r for r in ds_results if r.get("unprobed")]
    if unprobed:
        attest.unproven(f"Data sources VIP could not probe: {unprobed}")
