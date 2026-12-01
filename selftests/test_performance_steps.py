"""Selftests for performance and config-hygiene skip-path behavior.

Covers the guards in ``vip_tests.performance.conftest`` and
``vip_tests.config_hygiene.conftest``. They live in conftest modules, not the
step files, because importing a pytest-bdd step module from a test body can
raise ``IndexError`` (see AGENTS.md).
"""

from __future__ import annotations

import httpx
import pytest

from vip.attest import UNPROVEN_SENTINEL
from vip.config import PackageManagerConfig, PerformanceConfig, VIPConfig
from vip_tests.config_hygiene.conftest import require_config_file
from vip_tests.performance.conftest import (
    measure_login_page,
    require_pm_token,
    require_pm_url_and_token,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_config(**pm_kwargs) -> VIPConfig:
    """Return a VIPConfig with PackageManagerConfig built from kwargs."""
    return VIPConfig(package_manager=PackageManagerConfig(**pm_kwargs))


# ---------------------------------------------------------------------------
# test_login_load_times: pre-connect skip path
# ---------------------------------------------------------------------------


class TestLoginLoadTimeSkips:
    """measure_login_page should skip (not fail) on pre-connect transport errors."""

    def _run_measure(self, monkeypatch, exc, product="Connect"):
        """Invoke measure_load_time with httpx.get patched to raise *exc*."""

        def _raise(*_a, **_kw):
            raise exc

        monkeypatch.setattr("vip_tests.performance.conftest.httpx.get", _raise)
        pc = PerformanceConfig()
        cfg = VIPConfig()
        # Set a non-empty URL so is_configured is True (enabled defaults to True).
        cfg.connect.url = "http://connect.example.com"

        with pytest.raises(pytest.skip.Exception) as exc_info:
            measure_login_page(product, cfg, pc)
        return exc_info.value.msg

    def test_proxy_error_skips(self, monkeypatch):
        msg = self._run_measure(monkeypatch, httpx.ProxyError("proxy refused"))
        assert "not reachable from test runner" in msg
        assert "proxy refused" in msg

    def test_unreachable_is_classified_unproven(self, monkeypatch):
        msg = self._run_measure(monkeypatch, httpx.ConnectError("connection refused"))
        assert msg.startswith(UNPROVEN_SENTINEL)

    def test_connect_timeout_skips(self, monkeypatch):
        msg = self._run_measure(monkeypatch, httpx.ConnectTimeout("timed out"))
        assert "not reachable from test runner" in msg

    def test_connect_error_skips(self, monkeypatch):
        msg = self._run_measure(monkeypatch, httpx.ConnectError("connection refused"))
        assert "not reachable from test runner" in msg

    def test_skip_message_contains_url(self, monkeypatch):
        msg = self._run_measure(monkeypatch, httpx.ProxyError("proxy refused"))
        assert "http://connect.example.com" in msg

    def test_skip_message_mentions_network_path(self, monkeypatch):
        msg = self._run_measure(monkeypatch, httpx.ProxyError("proxy refused"))
        assert "network path" in msg.lower() or "proxy" in msg.lower()


# ---------------------------------------------------------------------------
# test_user_simulation: simulate_pm token guard
# ---------------------------------------------------------------------------


class TestSimulatePmTokenGuard:
    """require_pm_url_and_token should skip when package_manager.token is falsy."""

    def _run_guard(self, token: str, url: str = "http://pm.example.com"):
        """Call the guard with a config built from *token* and *url*."""
        cfg = _make_config(url=url, token=token)

        with pytest.raises(pytest.skip.Exception) as exc_info:
            require_pm_url_and_token(cfg.package_manager)
        return exc_info.value.msg

    def test_empty_token_skips(self):
        msg = self._run_guard(token="")
        assert "token" in msg.lower()

    def test_missing_token_is_classified_unproven(self):
        assert self._run_guard(token="").startswith(UNPROVEN_SENTINEL)

    def test_skip_message_mentions_package_manager(self):
        msg = self._run_guard(token="")
        assert "package manager" in msg.lower()

    def test_no_url_skips_before_token_check(self):
        """URL guard fires before token guard when both are missing."""
        msg = self._run_guard(url="", token="")
        # The URL is checked first, so the message should name the URL.
        assert "url" in msg.lower()
        # A missing URL means the product is not configured: not_applicable, no sentinel.
        assert not msg.startswith(UNPROVEN_SENTINEL)


# ---------------------------------------------------------------------------
# test_load: missing-token guard
# ---------------------------------------------------------------------------


class TestLoadPmTokenGuard:
    """require_pm_token reports a missing token as unproven."""

    def test_missing_token_is_classified_unproven(self):
        cfg = _make_config(url="http://pm.example.com", token="")
        with pytest.raises(pytest.skip.Exception) as exc_info:
            require_pm_token(cfg.package_manager)
        assert exc_info.value.msg.startswith(UNPROVEN_SENTINEL)

    def test_present_token_does_not_skip(self):
        require_pm_token(_make_config(url="http://pm.example.com", token="t").package_manager)


# ---------------------------------------------------------------------------
# test_secrets: missing config file
# ---------------------------------------------------------------------------


class TestSecretsConfigFileMissing:
    """A missing config file means the hygiene check could not run: unproven."""

    def test_missing_config_file_is_classified_unproven(self, tmp_path):
        with pytest.raises(pytest.skip.Exception) as exc_info:
            require_config_file(str(tmp_path / "absent.toml"))
        assert exc_info.value.msg.startswith(UNPROVEN_SENTINEL)

    def test_existing_config_file_is_returned(self, tmp_path):
        p = tmp_path / "vip.toml"
        p.write_text("", encoding="utf-8")
        assert require_config_file(str(p)) == p
