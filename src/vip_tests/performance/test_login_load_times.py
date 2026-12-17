"""Step definitions for login and page load time tests."""

from __future__ import annotations

from pytest_bdd import parsers, scenarios, then, when

from vip_tests.performance.conftest import measure_login_page

scenarios("test_login_load_times.feature")


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


@when(parsers.parse("I measure the {product} login page load time"), target_fixture="load_time")
def measure_load_time(product, vip_config, performance_config):
    return measure_login_page(product, vip_config, performance_config)


@then("the page loads within the configured timeout")
def load_time_ok(load_time, performance_config):
    threshold = performance_config.page_load_timeout
    assert load_time < threshold, f"Page load took {load_time:.2f}s (threshold: {threshold}s)"
