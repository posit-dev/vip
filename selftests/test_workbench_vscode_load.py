"""Selftests for ``wait_for_vscode_load``, the VS Code load-wait in the publish-to-Connect flow.

A Playwright timeout is recorded as not-applicable (a skip); any other
Playwright error must propagate so a real deployment defect fails the test.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from vip.attest import UNPROVEN_SENTINEL
from vip_tests.workbench.conftest import wait_for_vscode_load


def _page_whose_wait_raises(exc: Exception | None) -> MagicMock:
    page = MagicMock()
    page.locator.return_value.wait_for.side_effect = exc
    return page


def test_load_returns_when_vscode_becomes_visible():
    wait_for_vscode_load(_page_whose_wait_raises(None))


def test_timeout_is_recorded_as_not_applicable():
    page = _page_whose_wait_raises(PlaywrightTimeoutError("Timeout 60000ms exceeded."))
    with pytest.raises(pytest.skip.Exception) as excinfo:
        wait_for_vscode_load(page)
    # attest.unproven also raises pytest.skip.Exception; only the absent sentinel
    # proves the timeout is classified not_applicable and keeps the run green.
    assert UNPROVEN_SENTINEL not in excinfo.value.msg
    assert excinfo.value.msg == (
        "VS Code did not load within timeout — "
        "the IDE may not be installed on this Workbench instance"
    )


def test_non_timeout_playwright_error_propagates():
    page = _page_whose_wait_raises(PlaywrightError("Target page, context or browser closed"))
    with pytest.raises(PlaywrightError, match="browser closed"):
        wait_for_vscode_load(page)


def test_unrelated_exception_propagates():
    page = _page_whose_wait_raises(RuntimeError("boom"))
    with pytest.raises(RuntimeError, match="boom"):
        wait_for_vscode_load(page)
