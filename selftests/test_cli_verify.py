"""Tests for run_verify command assembly in vip.cli."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch

import pytest

from vip.cli import DEFAULT_TEST_TIMEOUT_SECONDS
from vip.output import VERBOSITY_ENV_VAR, Verbosity, set_verbosity


def _make_args(**overrides) -> argparse.Namespace:
    """Build a minimal args namespace for run_verify."""
    defaults: dict[str, Any] = {
        "config": None,
        "connect_url": None,
        "connect_version": None,
        "workbench_url": None,
        "workbench_version": None,
        "package_manager_url": None,
        "package_manager_version": None,
        "report": "report/results.json",
        "interactive_auth": False,
        "no_auth": False,
        "api_auth": False,
        "extensions": [],
        "categories": None,
        "filter_expr": None,
        "pytest_args": [],
        "verbose": False,
        "test_timeout": DEFAULT_TEST_TIMEOUT_SECONDS,
        "headless_auth": False,
        "idp": None,
        "provider": None,
        "performance_tests": False,
        "basic": False,
        "smoke": False,
        "insecure": False,
        "ca_bundle": None,
        "proxy": None,
        "no_proxy": None,
        "format": "json",
        "ci": False,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def _capture_call(args: argparse.Namespace) -> tuple[list[str], dict]:
    """Run run_verify with mocked subprocess and return (cmd, kwargs)."""
    captured: list[tuple[list[str], dict]] = []

    def fake_run(cmd, **kwargs):
        captured.append((list(cmd), kwargs))
        result = MagicMock()
        result.returncode = 0
        return result

    with (
        patch("vip.cli.verify.subprocess.run", side_effect=fake_run),
        patch("vip.cli.verify.sys.exit"),
    ):
        from vip.cli import run_verify

        run_verify(args)

    assert captured, "subprocess.run was never called"
    return captured[0]


def _capture_cmd(args: argparse.Namespace) -> list[str]:
    """Run run_verify with mocked subprocess and return the command."""
    cmd, _kwargs = _capture_call(args)
    return cmd


def _marker_expr(cmd: list[str]) -> str:
    """Return the value passed to pytest's -m in the assembled command.

    ``cmd[0:2]`` is always ``[sys.executable, "-m"]`` (invoking pytest as a
    module), so the marker expression is the value after the *second*
    ``-m`` occurrence.
    """
    first = cmd.index("-m")
    second = cmd.index("-m", first + 1)
    return cmd[second + 1]


def _vip_tests_path() -> str:
    """Return the resolved vip_tests package path for assertions."""
    from importlib.util import find_spec

    spec = find_spec("vip_tests")
    assert spec
    assert spec.submodule_search_locations
    return spec.submodule_search_locations[0]


class TestVerifyLocalTestPath:
    """The CLI must pass the vip_tests package path to pytest so tests are
    found even when running outside the source tree (pip install).
    """

    def test_vip_tests_path_included_by_default(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg)))
        assert _vip_tests_path() in cmd

    def test_vip_tests_path_skipped_when_user_passes_test_file(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), pytest_args=["tests/foo.py"]))
        assert _vip_tests_path() not in cmd

    def test_vip_tests_path_skipped_when_user_passes_nodeid(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), pytest_args=["tests/foo.py::test_bar"]))
        assert _vip_tests_path() not in cmd

    def test_vip_tests_path_kept_with_flag_only_pytest_args(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), pytest_args=["-x", "--tb=short"]))
        assert _vip_tests_path() in cmd

    def test_vip_tests_path_skipped_when_user_passes_directory_target(self, tmp_path):
        """A positional directory argument is a test target."""
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        target_dir = tmp_path / "my_tests"
        target_dir.mkdir()
        cmd = _capture_cmd(_make_args(config=str(cfg), pytest_args=[str(target_dir)]))
        assert _vip_tests_path() not in cmd

    def test_vip_tests_path_kept_when_dir_is_rootdir_value(self, tmp_path):
        """--rootdir value must not trigger false-positive target detection."""
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), pytest_args=["--rootdir", str(tmp_path)]))
        assert _vip_tests_path() in cmd

    def test_vip_tests_path_kept_when_dir_is_confcutdir_value(self, tmp_path):
        """--confcutdir value must not trigger false-positive target detection."""
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), pytest_args=["--confcutdir", str(tmp_path)]))
        assert _vip_tests_path() in cmd


class TestVerifyLocalSkipNotes:
    """Unconfigured products should produce a note before tests run."""

    def test_disabled_product_says_disabled(self, tmp_path, capsys):
        cfg = tmp_path / "vip.toml"
        cfg.write_text(
            "[general]\n"
            "[connect]\nenabled = false\n"
            "[workbench]\nenabled = false\n"
            '[package_manager]\nurl = "http://localhost:4242/"\n',
            encoding="utf-8",
        )
        _capture_cmd(_make_args(config=str(cfg)))
        out = capsys.readouterr().err
        assert "Connect disabled" in out
        assert "Workbench disabled" in out
        assert "Package Manager" not in out

    def test_missing_url_says_no_url(self, tmp_path, capsys):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        _capture_cmd(_make_args(config=str(cfg)))
        out = capsys.readouterr().err
        assert "Connect no URL given" in out
        assert "Workbench no URL given" in out
        assert "Package Manager no URL given" in out

    def test_no_notes_when_all_products_configured(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("VIP_TEST_USERNAME", "admin")
        monkeypatch.setenv("VIP_TEST_PASSWORD", "secret")
        cfg = tmp_path / "vip.toml"
        cfg.write_text(
            "[general]\n"
            '[connect]\nurl = "https://c.example.com"\n'
            '[workbench]\nurl = "https://w.example.com"\n'
            '[package_manager]\nurl = "https://pm.example.com"\n',
            encoding="utf-8",
        )
        _capture_cmd(_make_args(config=str(cfg)))
        captured = capsys.readouterr()
        assert "will not be collected" not in captured.out + captured.err

    def test_notes_from_url_args(self, tmp_path, monkeypatch, capsys):
        """URL-argument flow generates a temp config; notes should reflect it."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        _capture_cmd(_make_args(package_manager_url="http://localhost:4242/"))
        out = capsys.readouterr().err
        assert "Connect disabled" in out
        assert "will not be collected" in out
        assert "Workbench disabled" in out
        assert "Package Manager" not in out


class TestVerifyLocalCredentialCheck:
    """Exit early when products are configured but credentials are missing."""

    def _run_and_expect_exit(self, args):
        from vip.cli import run_verify
        from vip.errors import ConfigError

        with pytest.raises(ConfigError) as exc_info:
            run_verify(args)
        assert exc_info.value.exit_code == 1
        return exc_info

    def test_workbench_url_without_creds_exits(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        monkeypatch.delenv("VIP_TEST_USERNAME", raising=False)
        monkeypatch.delenv("VIP_TEST_PASSWORD", raising=False)
        exc_info = self._run_and_expect_exit(_make_args(workbench_url="https://wb.example.com"))
        message = str(exc_info.value)
        assert "Workbench" in message
        assert "VIP_TEST_USERNAME" in message

    def test_connect_url_without_creds_exits(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        monkeypatch.delenv("VIP_TEST_USERNAME", raising=False)
        monkeypatch.delenv("VIP_TEST_PASSWORD", raising=False)
        monkeypatch.delenv("VIP_CONNECT_API_KEY", raising=False)
        exc_info = self._run_and_expect_exit(_make_args(connect_url="https://c.example.com"))
        assert "Connect" in str(exc_info.value)

    def test_both_urls_without_creds_exits(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        monkeypatch.delenv("VIP_TEST_USERNAME", raising=False)
        monkeypatch.delenv("VIP_TEST_PASSWORD", raising=False)
        monkeypatch.delenv("VIP_CONNECT_API_KEY", raising=False)
        exc_info = self._run_and_expect_exit(
            _make_args(
                connect_url="https://c.example.com",
                workbench_url="https://wb.example.com",
            )
        )
        assert "Connect and Workbench" in str(exc_info.value)

    def test_username_only_still_exits(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        monkeypatch.setenv("VIP_TEST_USERNAME", "admin")
        monkeypatch.delenv("VIP_TEST_PASSWORD", raising=False)
        self._run_and_expect_exit(_make_args(workbench_url="https://wb.example.com"))

    def test_password_only_still_exits(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        monkeypatch.delenv("VIP_TEST_USERNAME", raising=False)
        monkeypatch.setenv("VIP_TEST_PASSWORD", "secret")
        self._run_and_expect_exit(_make_args(workbench_url="https://wb.example.com"))

    def test_connect_with_api_key_still_exits(self, tmp_path, monkeypatch):
        """Connect UI/user-management scenarios need username/password even with an API key."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        monkeypatch.delenv("VIP_TEST_USERNAME", raising=False)
        monkeypatch.delenv("VIP_TEST_PASSWORD", raising=False)
        monkeypatch.setenv("VIP_CONNECT_API_KEY", "abc123")
        self._run_and_expect_exit(_make_args(connect_url="https://c.example.com"))

    def test_with_both_creds_no_exit(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        monkeypatch.setenv("VIP_TEST_USERNAME", "admin")
        monkeypatch.setenv("VIP_TEST_PASSWORD", "secret")
        _capture_cmd(_make_args(workbench_url="https://wb.example.com"))

    def test_interactive_auth_no_exit(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        monkeypatch.delenv("VIP_TEST_USERNAME", raising=False)
        monkeypatch.delenv("VIP_TEST_PASSWORD", raising=False)
        _capture_cmd(_make_args(workbench_url="https://wb.example.com", interactive_auth=True))

    def test_package_manager_only_no_exit(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        monkeypatch.delenv("VIP_TEST_USERNAME", raising=False)
        monkeypatch.delenv("VIP_TEST_PASSWORD", raising=False)
        _capture_cmd(_make_args(package_manager_url="https://pm.example.com"))

    def test_category_filter_skips_unselected_product(self, tmp_path, monkeypatch):
        """Workbench configured but only package-manager category selected."""
        cfg = tmp_path / "vip.toml"
        cfg.write_text(
            "[general]\n"
            '[workbench]\nurl = "https://wb.example.com"\n'
            '[package_manager]\nurl = "https://pm.example.com"\n',
            encoding="utf-8",
        )
        monkeypatch.delenv("VIP_TEST_USERNAME", raising=False)
        monkeypatch.delenv("VIP_TEST_PASSWORD", raising=False)
        _capture_cmd(_make_args(config=str(cfg), categories="package_manager"))

    def test_category_filter_still_exits_for_selected_product(self, tmp_path, monkeypatch):
        """Workbench category selected without credentials should still exit."""
        cfg = tmp_path / "vip.toml"
        cfg.write_text(
            "[general]\n"
            '[workbench]\nurl = "https://wb.example.com"\n'
            '[package_manager]\nurl = "https://pm.example.com"\n',
            encoding="utf-8",
        )
        monkeypatch.delenv("VIP_TEST_USERNAME", raising=False)
        monkeypatch.delenv("VIP_TEST_PASSWORD", raising=False)
        self._run_and_expect_exit(_make_args(config=str(cfg), categories="workbench"))

    def test_negated_category_skips_credential_check(self, tmp_path, monkeypatch):
        """'not workbench' should NOT require workbench credentials."""
        cfg = tmp_path / "vip.toml"
        cfg.write_text(
            "[general]\n"
            '[workbench]\nurl = "https://wb.example.com"\n'
            '[package_manager]\nurl = "https://pm.example.com"\n',
            encoding="utf-8",
        )
        monkeypatch.delenv("VIP_TEST_USERNAME", raising=False)
        monkeypatch.delenv("VIP_TEST_PASSWORD", raising=False)
        _capture_cmd(_make_args(config=str(cfg), categories="not workbench"))

    def test_no_auth_bypasses_credential_check(self, tmp_path, monkeypatch):
        """--no-auth should not exit even without credentials."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        monkeypatch.delenv("VIP_TEST_USERNAME", raising=False)
        monkeypatch.delenv("VIP_TEST_PASSWORD", raising=False)
        _capture_cmd(_make_args(workbench_url="https://wb.example.com", no_auth=True))

    def test_no_auth_passes_flag_to_pytest(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        cmd = _capture_cmd(_make_args(workbench_url="https://wb.example.com", no_auth=True))
        assert "--no-auth" in cmd

    def test_error_message_mentions_no_auth(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        monkeypatch.delenv("VIP_TEST_USERNAME", raising=False)
        monkeypatch.delenv("VIP_TEST_PASSWORD", raising=False)
        exc_info = self._run_and_expect_exit(_make_args(workbench_url="https://wb.example.com"))
        assert "--no-auth" in str(exc_info.value)


class TestVerifyLocalVerbose:
    """Review #87: verify -v is included by default in local runs."""

    def test_verbose_flag_present_by_default(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg)))
        assert "-v" in cmd

    def test_user_pytest_args_appended_after_verbose(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), pytest_args=["-x", "--tb=short"]))
        assert "-v" in cmd
        assert "-x" in cmd
        assert "--tb=short" in cmd


class TestVerifyLocalMissingConfig:
    """Review #88: verify exits immediately when config file is missing."""

    def test_explicit_config_missing_exits(self, tmp_path):
        from vip.cli import run_verify
        from vip.errors import ConfigError

        missing = str(tmp_path / "does_not_exist.toml")
        with pytest.raises(ConfigError) as exc_info:
            run_verify(_make_args(config=missing))
        assert exc_info.value.exit_code == 1

    def test_no_config_no_urls_missing_default_exits(self, tmp_path, monkeypatch):
        from vip.cli import run_verify
        from vip.errors import ConfigError

        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        with pytest.raises(ConfigError) as exc_info:
            run_verify(_make_args())
        assert exc_info.value.exit_code == 1

    def test_url_args_bypass_missing_default(self, tmp_path, monkeypatch):
        """When URL args are provided, a temp config is generated — no default needed."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        monkeypatch.setenv("VIP_TEST_USERNAME", "admin")
        monkeypatch.setenv("VIP_TEST_PASSWORD", "secret")
        cmd = _capture_cmd(_make_args(connect_url="https://connect.example.com"))
        assert any("--vip-config" in arg for arg in cmd)


class TestVerifyLocalConfigPath:
    """Regression: the resolved config path must be passed to pytest as an
    absolute path so downstream CWD/rootdir changes cannot cause pytest to
    load a different (or missing) vip.toml (issue #170).
    """

    def test_default_vip_toml_passed_as_absolute_path(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        monkeypatch.setenv("VIP_TEST_USERNAME", "admin")
        monkeypatch.setenv("VIP_TEST_PASSWORD", "secret")
        cfg = tmp_path / "vip.toml"
        cfg.write_text(
            '[general]\ndeployment_name = "x"\n'
            '[connect]\nurl = "https://myserver.example.com/pct"\n',
            encoding="utf-8",
        )
        cmd = _capture_cmd(_make_args())
        cfg_args = [c for c in cmd if c.startswith("--vip-config=")]
        assert cfg_args, "pytest command must include --vip-config"
        cfg_path = cfg_args[0].split("=", 1)[1]
        assert Path(cfg_path).is_absolute()
        assert Path(cfg_path).resolve() == cfg.resolve()

    def test_explicit_config_passed_as_absolute_path(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        cfg = tmp_path / "custom.toml"
        cfg.write_text('[general]\ndeployment_name = "x"\n', encoding="utf-8")
        cmd = _capture_cmd(_make_args(config="custom.toml"))
        cfg_args = [c for c in cmd if c.startswith("--vip-config=")]
        assert cfg_args
        assert Path(cfg_args[0].split("=", 1)[1]).is_absolute()


class TestVerifyLocalVerboseFlag:
    """vip verify --verbose should pass --vip-verbose to pytest."""

    def test_verbose_flag_passes_vip_verbose(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), verbose=True))
        assert "--vip-verbose" in cmd

    def test_verbose_flag_disables_capture(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), verbose=True))
        assert "-s" in cmd

    def test_no_verbose_does_not_disable_capture(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), verbose=False))
        assert "-s" not in cmd

    def test_no_verbose_flag_omits_vip_verbose(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), verbose=False))
        assert "--vip-verbose" not in cmd


class TestVerifyPropagatesVerbosity:
    """The pytest subprocess inherits the CLI verbosity through VIP_VERBOSITY."""

    @pytest.mark.parametrize(
        ("level", "expected"),
        [
            (Verbosity.QUIET, "quiet"),
            (Verbosity.NORMAL, "normal"),
            (Verbosity.VERBOSE, "verbose"),
        ],
    )
    def test_env_carries_level(self, tmp_path, level, expected):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        set_verbosity(level)
        _cmd, kwargs = _capture_call(_make_args(config=str(cfg)))
        assert kwargs["env"][VERBOSITY_ENV_VAR] == expected


class TestNormalizeCategories:
    """_normalize_categories should accept hyphenated names and reject invalid ones."""

    def test_hyphenated_category_normalized_to_underscore(self):
        from vip.cli import _normalize_categories

        assert _normalize_categories("package-manager") == "package_manager"

    def test_plain_category_passes_through(self):
        from vip.cli import _normalize_categories

        assert _normalize_categories("connect") == "connect"

    def test_compound_expression_normalized(self):
        from vip.cli import _normalize_categories

        assert _normalize_categories("package-manager and cross-product") == (
            "package_manager and cross_product"
        )

    def test_invalid_category_exits(self):
        from vip.cli import _normalize_categories
        from vip.errors import ConfigError

        with pytest.raises(ConfigError) as exc_info:
            _normalize_categories("bogus")
        assert exc_info.value.exit_code == 1

    def test_invalid_category_in_expression_exits(self):
        from vip.cli import _normalize_categories
        from vip.errors import ConfigError

        with pytest.raises(ConfigError) as exc_info:
            _normalize_categories("connect and bogus")
        assert exc_info.value.exit_code == 1

    def test_not_expression_accepted(self):
        from vip.cli import _normalize_categories

        assert _normalize_categories("not performance") == "not performance"

    def test_or_expression_accepted(self):
        from vip.cli import _normalize_categories

        assert _normalize_categories("connect or workbench") == "connect or workbench"

    def test_all_hyphenated_categories_accepted(self):
        from vip.cli import _normalize_categories

        assert _normalize_categories("package-manager") == "package_manager"
        assert _normalize_categories("cross-product") == "cross_product"

    def test_underscore_category_accepted_for_backward_compat(self):
        from vip.cli import _normalize_categories

        assert _normalize_categories("package_manager") == "package_manager"
        assert _normalize_categories("cross_product") == "cross_product"

    def test_nested_parentheses(self):
        from vip.cli import _normalize_categories

        result = _normalize_categories("(connect and (workbench or performance))")
        assert result == "(connect and (workbench or performance))"

    def test_parenthesized_expression(self):
        from vip.cli import _normalize_categories

        result = _normalize_categories("(package-manager or cross-product)")
        assert result == "(package_manager or cross_product)"

    def test_leading_underscore_rejected(self):
        from vip.cli import _normalize_categories
        from vip.errors import ConfigError

        with pytest.raises(ConfigError) as exc_info:
            _normalize_categories("_connect")
        assert exc_info.value.exit_code == 1

    def test_leading_digit_rejected(self):
        from vip.cli import _normalize_categories
        from vip.errors import ConfigError

        with pytest.raises(ConfigError) as exc_info:
            _normalize_categories("1connect")
        assert exc_info.value.exit_code == 1

    def test_config_hygiene_category_accepted(self):
        from vip.cli import _normalize_categories

        assert _normalize_categories("config-hygiene") == "config_hygiene"
        assert _normalize_categories("config_hygiene") == "config_hygiene"


class TestConfigHygieneOptIn:
    """config_hygiene tests are excluded from the default vip verify run."""

    @staticmethod
    def _marker_expr(cmd: list[str]) -> str:
        """Return the pytest marker expression, skipping ``python -m pytest``."""
        # cmd looks like [python, "-m", "pytest", ..., "-m", "<expr>", ...]
        # The first "-m" introduces the pytest module; the second is the
        # marker filter we want to inspect.
        first = cmd.index("-m")
        second = cmd.index("-m", first + 1)
        return cmd[second + 1]

    def test_default_filter_excludes_config_hygiene(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg)))
        assert "not config_hygiene" in self._marker_expr(cmd)

    def test_explicit_category_overrides_default_filter(self, tmp_path):
        """When the user passes --categories, the default exclusion is replaced."""
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), categories="package-manager"))
        # Exactly two "-m" tokens: ``python -m pytest`` and ``-m <expr>``.
        assert cmd.count("-m") == 2
        assert self._marker_expr(cmd) == "package_manager"

    def test_opt_in_runs_config_hygiene_tests(self, tmp_path):
        """Passing --categories config-hygiene runs exactly that category."""
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), categories="config-hygiene"))
        assert self._marker_expr(cmd) == "config_hygiene"

    def test_default_marker_expr_names_every_opt_in_category(self):
        """_default_marker_expr excludes each category in _OPT_IN_CATEGORIES."""
        from vip.cli import _OPT_IN_CATEGORIES, _default_marker_expr

        expr = _default_marker_expr()
        for category in _OPT_IN_CATEGORIES:
            assert f"not {category}" in expr


class TestPerformanceOptIn:
    """performance tests are excluded by default and run with --performance-tests."""

    @staticmethod
    def _marker_expr(cmd: list[str]) -> str:
        """Return the pytest marker expression from the assembled command."""
        first = cmd.index("-m")
        second = cmd.index("-m", first + 1)
        return cmd[second + 1]

    def test_default_filter_excludes_performance(self, tmp_path):
        """Without --performance-tests, the marker expression excludes performance."""
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg)))
        assert "not performance" in self._marker_expr(cmd)

    def test_performance_tests_flag_removes_exclusion(self, tmp_path):
        """With --performance-tests, performance is no longer excluded from the expr."""
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), performance_tests=True))
        assert "not performance" not in self._marker_expr(cmd)

    def test_explicit_category_overrides_performance_flag(self, tmp_path):
        """When --categories is set, --performance-tests has no effect on the expr."""
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(
            _make_args(config=str(cfg), categories="connect", performance_tests=True)
        )
        assert self._marker_expr(cmd) == "connect"


class TestBasicFlag:
    """--basic appends 'not slow' to the pytest marker expression."""

    def test_basic_adds_not_slow(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        cmd = _capture_cmd(
            _make_args(workbench_url="https://wb.example.com", no_auth=True, basic=True)
        )
        assert "not slow" in _marker_expr(cmd)

    def test_no_basic_has_no_not_slow(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        cmd = _capture_cmd(
            _make_args(workbench_url="https://wb.example.com", no_auth=True, basic=False)
        )
        assert "not slow" not in _marker_expr(cmd)

    def test_basic_composes_with_categories(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        cmd = _capture_cmd(
            _make_args(
                workbench_url="https://wb.example.com",
                no_auth=True,
                categories="workbench",
                basic=True,
            )
        )
        expr = _marker_expr(cmd)
        assert "workbench" in expr
        assert "not slow" in expr


class TestSmokeFlag:
    """--smoke selects the tests tagged with the smoke marker."""

    def test_smoke_selects_smoke_tests(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), smoke=True))
        assert _marker_expr(cmd) == "smoke"

    def test_smoke_composes_with_categories(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), categories="package-manager", smoke=True))
        assert _marker_expr(cmd) == "((package_manager or requires_package_manager)) and smoke"

    def test_smoke_composes_with_basic(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), smoke=True, basic=True))
        assert _marker_expr(cmd) == "(smoke) and not slow"

    @staticmethod
    def _without_credentials(tmp_path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        monkeypatch.delenv("VIP_TEST_USERNAME", raising=False)
        monkeypatch.delenv("VIP_TEST_PASSWORD", raising=False)
        monkeypatch.delenv("VIP_CONNECT_API_KEY", raising=False)

    @pytest.mark.parametrize("url_arg", ["connect_url", "workbench_url"])
    def test_smoke_with_only_a_url_needs_no_credentials(self, tmp_path, monkeypatch, url_arg):
        """No smoke check logs in, so a URL-only smoke run needs no credentials."""
        self._without_credentials(tmp_path, monkeypatch)
        cmd = _capture_cmd(_make_args(smoke=True, **{url_arg: "https://product.example.com"}))
        assert _marker_expr(cmd) == "smoke"

    def test_smoke_connect_version_check_needs_api_key(self, tmp_path, monkeypatch):
        """The Connect version check needs an API key, so --smoke asks for one up front."""
        from vip.errors import ConfigError

        self._without_credentials(tmp_path, monkeypatch)
        monkeypatch.setenv("VIP_TEST_USERNAME", "user")
        monkeypatch.setenv("VIP_TEST_PASSWORD", "pass")
        args = _make_args(
            smoke=True, connect_url="https://connect.example.com", connect_version="2026.10.0"
        )
        with pytest.raises(ConfigError) as exc_info:
            _capture_cmd(args)
        assert "VIP_CONNECT_API_KEY" in str(exc_info.value)
        assert "--no-auth" in str(exc_info.value)

    def test_smoke_connect_version_check_runs_with_only_an_api_key(self, tmp_path, monkeypatch):
        """An API key without a username and password is enough for the smoke set."""
        self._without_credentials(tmp_path, monkeypatch)
        monkeypatch.setenv("VIP_CONNECT_API_KEY", "key")
        args = _make_args(
            smoke=True, connect_url="https://connect.example.com", connect_version="2026.10.0"
        )
        assert _marker_expr(_capture_cmd(args)) == "smoke"

    def test_smoke_with_an_idp_and_extension_skips_the_api_key_check(self, tmp_path, monkeypatch):
        """An extension can register client auth for the IdP, which replaces the API key."""
        self._without_credentials(tmp_path, monkeypatch)
        args = _make_args(
            smoke=True,
            idp="snowflake",
            extensions=[str(tmp_path)],
            connect_url="https://connect.example.com",
            connect_version="2026.10.0",
        )
        assert _marker_expr(_capture_cmd(args)) == "smoke"

    def test_smoke_with_an_idp_and_config_extension_skips_the_api_key_check(
        self, tmp_path, monkeypatch
    ):
        """An extension listed in [general] extension_dirs counts as loaded, like --extensions."""
        self._without_credentials(tmp_path, monkeypatch)
        cfg = tmp_path / "vip.toml"
        cfg.write_text(
            f'[general]\nextension_dirs = ["{tmp_path.as_posix()}"]\n\n'
            '[auth]\nidp = "snowflake"\n\n'
            '[connect]\nurl = "https://connect.example.com"\nversion = "2026.10.0"\n',
            encoding="utf-8",
        )
        assert _marker_expr(_capture_cmd(_make_args(config=str(cfg), smoke=True))) == "smoke"

    def test_smoke_with_an_idp_and_no_extension_needs_api_key(self, tmp_path, monkeypatch):
        """A built-in IdP only drives the browser login, so it cannot replace the API key."""
        from vip.errors import ConfigError

        self._without_credentials(tmp_path, monkeypatch)
        args = _make_args(
            smoke=True,
            idp="okta",
            connect_url="https://connect.example.com",
            connect_version="2026.10.0",
        )
        with pytest.raises(ConfigError) as exc_info:
            _capture_cmd(args)
        assert "VIP_CONNECT_API_KEY" in str(exc_info.value)

    @pytest.mark.parametrize("categories", ["prerequisites", "not workbench"])
    def test_smoke_category_that_runs_the_version_check_needs_api_key(
        self, tmp_path, monkeypatch, categories
    ):
        """A category without a ``connect`` token can still select the Connect version check."""
        from vip.errors import ConfigError

        self._without_credentials(tmp_path, monkeypatch)
        args = _make_args(
            smoke=True,
            categories=categories,
            connect_url="https://connect.example.com",
            connect_version="2026.10.0",
        )
        with pytest.raises(ConfigError) as exc_info:
            _capture_cmd(args)
        assert "VIP_CONNECT_API_KEY" in str(exc_info.value)

    def test_smoke_other_category_skips_the_api_key_check(self, tmp_path, monkeypatch):
        """--smoke --categories workbench never runs the Connect version check."""
        self._without_credentials(tmp_path, monkeypatch)
        args = _make_args(
            smoke=True,
            categories="workbench",
            connect_url="https://connect.example.com",
            connect_version="2026.10.0",
            workbench_url="https://workbench.example.com",
        )
        assert "smoke" in _marker_expr(_capture_cmd(args))

    def test_smoke_no_auth_skips_the_api_key_check(self, tmp_path, monkeypatch):
        """--no-auth drops the Connect version check, so it needs no API key."""
        self._without_credentials(tmp_path, monkeypatch)
        args = _make_args(
            smoke=True,
            no_auth=True,
            connect_url="https://connect.example.com",
            connect_version="2026.10.0",
        )
        cmd = _capture_cmd(args)
        assert "--no-auth" in cmd
        assert _marker_expr(cmd) == "smoke"


class TestExtraKeepFromArgs:
    """_extra_keep_from_args mirrors --performance-tests into the marker expression."""

    def test_no_flag_returns_empty(self):
        """Without --performance-tests the extra-keep set is empty."""
        from vip.cli import _default_marker_expr, _extra_keep_from_args

        args = argparse.Namespace(performance_tests=False)
        extra = _extra_keep_from_args(args)
        assert extra == frozenset()
        assert "not performance" in _default_marker_expr(extra)

    def test_flag_includes_performance(self):
        """With --performance-tests the extra-keep set contains 'performance'."""
        from vip.cli import _default_marker_expr, _extra_keep_from_args

        args = argparse.Namespace(performance_tests=True)
        extra = _extra_keep_from_args(args)
        assert "performance" in extra
        assert "not performance" not in _default_marker_expr(extra)

    def test_missing_attr_treated_as_false(self):
        """If performance_tests attribute is absent (K8s path before flag), treat as False."""
        from vip.cli import _extra_keep_from_args

        args = argparse.Namespace()  # no performance_tests attr
        assert _extra_keep_from_args(args) == frozenset()


class TestVerifyLocalTestTimeout:
    """--test-timeout should limit how long the subprocess can run."""

    def test_argparse_default_matches_constant(self, tmp_path, monkeypatch):
        """The real CLI parser must resolve ``--test-timeout`` to the shared
        ``DEFAULT_TEST_TIMEOUT_SECONDS`` constant.

        Guards against regressing the argparse default in isolation from the
        constant (or vice versa) — the two must stay in lockstep.
        """
        import sys

        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")

        captured: dict[str, int] = {}

        def fake_run_verify(args):
            captured["test_timeout"] = args.test_timeout
            raise SystemExit(0)

        monkeypatch.setattr("vip.cli.app.run_verify", fake_run_verify)
        monkeypatch.setattr(sys, "argv", ["vip", "verify", "--config", str(cfg)])

        from vip.cli import main

        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code == 0
        assert captured["test_timeout"] == DEFAULT_TEST_TIMEOUT_SECONDS
        # Guard against a surprise change to the expected default itself.
        assert DEFAULT_TEST_TIMEOUT_SECONDS == 3600

    def test_default_timeout_passed_to_subprocess(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        _cmd, kwargs = _capture_call(_make_args(config=str(cfg)))
        assert kwargs["timeout"] == DEFAULT_TEST_TIMEOUT_SECONDS

    def test_custom_timeout_passed_through(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        _cmd, kwargs = _capture_call(_make_args(config=str(cfg), test_timeout=600))
        assert kwargs["timeout"] == 600

    def test_timeout_expired_exits_with_error(self, tmp_path):
        import subprocess as real_subprocess

        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")

        def fake_run(cmd, **kwargs):
            raise real_subprocess.TimeoutExpired(
                cmd, kwargs.get("timeout", DEFAULT_TEST_TIMEOUT_SECONDS)
            )

        from vip.cli import run_verify
        from vip.errors import VipError

        with (
            patch("vip.cli.verify.subprocess.run", side_effect=fake_run),
            pytest.raises(VipError) as exc_info,
        ):
            run_verify(_make_args(config=str(cfg)))

        assert exc_info.value.exit_code == 1
        assert "timed out" in str(exc_info.value).lower()


class TestHeadlessAuth:
    def test_headless_auth_flag_passed_to_pytest(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), headless_auth=True))
        assert "--headless-auth" in cmd

    def test_headless_auth_skips_credential_check(self, tmp_path, monkeypatch):
        """--headless-auth should skip the credential check like --interactive-auth."""
        from vip.cli import run_verify
        from vip.errors import ConfigError

        monkeypatch.delenv("VIP_TEST_USERNAME", raising=False)
        monkeypatch.delenv("VIP_TEST_PASSWORD", raising=False)
        monkeypatch.delenv("VIP_CONNECT_API_KEY", raising=False)
        cfg = tmp_path / "vip.toml"
        cfg.write_text('[general]\n[connect]\nurl = "https://c.example.com"\n', encoding="utf-8")
        # Without headless_auth, missing credentials raise ConfigError.
        with pytest.raises(ConfigError) as exc_info:
            run_verify(_make_args(config=str(cfg)))
        assert "no credentials provided" in str(exc_info.value)
        # With headless_auth, credential check is bypassed — no error.
        _capture_cmd(_make_args(config=str(cfg), headless_auth=True))


class TestAuthCliFlags:
    """--idp is written to the generated temp config and implies provider."""

    def test_idp_implies_oidc_provider(self, tmp_path, monkeypatch):
        """--idp alone infers provider = 'oidc' in the temp config."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(_make_args(workbench_url="https://wb.example.com", idp="okta"))
        try:
            cfg = load_config(path)
            assert cfg.auth.idp == "okta"
            assert cfg.auth.provider == "oidc"
        finally:
            Path(path).unlink(missing_ok=True)

    def test_no_auth_section_when_idp_omitted(self, tmp_path, monkeypatch):
        """Without --idp or an existing vip.toml, auth defaults are used."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(_make_args(connect_url="https://c.example.com"))
        try:
            cfg = load_config(path)
            assert cfg.auth.provider == "password"  # default
            assert cfg.auth.idp == ""  # default
        finally:
            Path(path).unlink(missing_ok=True)

    def test_auth_inherited_from_existing_vip_toml(self, tmp_path, monkeypatch):
        """With no --idp flag, inherit provider and idp from existing vip.toml."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        (tmp_path / "vip.toml").write_text(
            '[general]\n[auth]\nprovider = "saml"\nidp = "okta"\n', encoding="utf-8"
        )
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(_make_args(workbench_url="https://wb.example.com"))
        try:
            cfg = load_config(path)
            assert cfg.auth.provider == "saml"
            assert cfg.auth.idp == "okta"
        finally:
            Path(path).unlink(missing_ok=True)

    def test_cli_idp_overrides_existing_vip_toml(self, tmp_path, monkeypatch):
        """Explicit --idp takes precedence over vip.toml's idp."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        (tmp_path / "vip.toml").write_text(
            '[general]\n[auth]\nprovider = "saml"\nidp = "okta"\n', encoding="utf-8"
        )
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(
            _make_args(workbench_url="https://wb.example.com", idp="keycloak")
        )
        try:
            cfg = load_config(path)
            assert cfg.auth.idp == "keycloak"  # CLI override
            assert cfg.auth.provider == "saml"  # provider preserved from vip.toml
        finally:
            Path(path).unlink(missing_ok=True)

    def test_non_oidc_provider_preserved_from_vip_toml(self, tmp_path, monkeypatch):
        """A non-default provider (ldap) in vip.toml is inherited even without idp."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        (tmp_path / "vip.toml").write_text(
            '[general]\n[auth]\nprovider = "ldap"\n', encoding="utf-8"
        )
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(_make_args(workbench_url="https://wb.example.com"))
        try:
            cfg = load_config(path)
            assert cfg.auth.provider == "ldap"
            assert cfg.auth.idp == ""
        finally:
            Path(path).unlink(missing_ok=True)

    def test_cli_idp_overrides_conflicting_non_idp_provider(self, tmp_path, monkeypatch):
        """--idp must win over a non-IdP inherited provider (e.g. ldap).

        Without this, auth.py's flow selection would key off provider=ldap and
        fill the native login form, ignoring the requested IdP strategy.
        """
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        (tmp_path / "vip.toml").write_text(
            '[general]\n[auth]\nprovider = "ldap"\n', encoding="utf-8"
        )
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(
            _make_args(workbench_url="https://wb.example.com", idp="keycloak")
        )
        try:
            cfg = load_config(path)
            assert cfg.auth.provider == "oidc"  # ldap dropped because it conflicts
            assert cfg.auth.idp == "keycloak"
        finally:
            Path(path).unlink(missing_ok=True)

    def test_cli_idp_preserves_inherited_idp_class_provider(self, tmp_path, monkeypatch):
        """--idp should keep an inherited IdP-class provider (saml/oauth2)."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        (tmp_path / "vip.toml").write_text(
            '[general]\n[auth]\nprovider = "oauth2"\n', encoding="utf-8"
        )
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(
            _make_args(workbench_url="https://wb.example.com", idp="keycloak")
        )
        try:
            cfg = load_config(path)
            assert cfg.auth.provider == "oauth2"  # IdP-class — preserved
            assert cfg.auth.idp == "keycloak"
        finally:
            Path(path).unlink(missing_ok=True)

    def test_malformed_vip_toml_does_not_break_url_driven_path(self, tmp_path, monkeypatch):
        """A malformed local vip.toml should not crash a URL-driven CLI invocation."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        (tmp_path / "vip.toml").write_text("this is = not valid toml [[[", encoding="utf-8")
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(
            _make_args(workbench_url="https://wb.example.com", idp="keycloak")
        )
        try:
            cfg = load_config(path)
            assert cfg.auth.idp == "keycloak"
            assert cfg.auth.provider == "oidc"
        finally:
            Path(path).unlink(missing_ok=True)


class TestProviderCliFlag:
    """--provider always wins, overriding --idp's implied "oidc" and vip.toml."""

    def test_explicit_provider_saml(self, tmp_path, monkeypatch):
        """--provider saml is written to the temp config as-is."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(
            _make_args(workbench_url="https://wb.example.com", provider="saml")
        )
        try:
            cfg = load_config(path)
            assert cfg.auth.provider == "saml"
        finally:
            Path(path).unlink(missing_ok=True)

    def test_explicit_provider_overrides_inherited_vip_toml(self, tmp_path, monkeypatch):
        """--provider wins over a provider already declared in vip.toml."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        (tmp_path / "vip.toml").write_text(
            '[general]\n[auth]\nprovider = "oauth2"\nidp = "okta"\n', encoding="utf-8"
        )
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(
            _make_args(workbench_url="https://wb.example.com", provider="saml")
        )
        try:
            cfg = load_config(path)
            assert cfg.auth.provider == "saml"  # CLI override
            assert cfg.auth.idp == "okta"  # idp still inherited
        finally:
            Path(path).unlink(missing_ok=True)

    def test_inherited_provider_survives_with_no_provider_flag(self, tmp_path, monkeypatch):
        """Without --provider, vip.toml's declared provider is unchanged."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        (tmp_path / "vip.toml").write_text(
            '[general]\n[auth]\nprovider = "oauth2"\n', encoding="utf-8"
        )
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(_make_args(workbench_url="https://wb.example.com"))
        try:
            cfg = load_config(path)
            assert cfg.auth.provider == "oauth2"
        finally:
            Path(path).unlink(missing_ok=True)

    def test_idp_with_no_provider_still_defaults_to_oidc(self, tmp_path, monkeypatch):
        """--idp alone (no --provider, no vip.toml) still implies "oidc"."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(_make_args(workbench_url="https://wb.example.com", idp="okta"))
        try:
            cfg = load_config(path)
            assert cfg.auth.provider == "oidc"
        finally:
            Path(path).unlink(missing_ok=True)

    def test_invalid_provider_rejected(self, tmp_path, monkeypatch):
        """An unknown --provider value must raise rather than reach pytest.

        Uses run_verify directly (real raise), like
        TestFormatFlag.test_unknown_format_rejected.
        """
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import run_verify
        from vip.errors import ConfigError

        with pytest.raises(ConfigError) as exc_info:
            run_verify(_make_args(workbench_url="https://wb.example.com", provider="bogus"))
        assert exc_info.value.exit_code == 2


class TestVerifyLocalTLSFlags:
    """--insecure and --ca-bundle are encoded in the temp config."""

    def test_insecure_written_to_temp_config(self, tmp_path, monkeypatch):
        """--insecure=True is written to the generated temp TOML."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(_make_args(connect_url="https://c.example.com", insecure=True))
        try:
            cfg = load_config(path)
            assert cfg.insecure is True
        finally:
            Path(path).unlink(missing_ok=True)

    def test_ca_bundle_written_to_temp_config(self, tmp_path, monkeypatch):
        """--ca-bundle path is written to the generated temp TOML."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        bundle = tmp_path / "ca.pem"
        bundle.write_text("fake-pem", encoding="utf-8")
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(
            _make_args(connect_url="https://c.example.com", ca_bundle=bundle)
        )
        try:
            cfg = load_config(path)
            assert cfg.ca_bundle == bundle
        finally:
            Path(path).unlink(missing_ok=True)

    def test_no_tls_section_when_flags_absent(self, tmp_path, monkeypatch):
        """When neither --insecure nor --ca-bundle is passed, no [tls] section."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import _generate_temp_config

        path = _generate_temp_config(_make_args(connect_url="https://c.example.com"))
        try:
            content = Path(path).read_text(encoding="utf-8")
            assert "[tls]" not in content
        finally:
            Path(path).unlink(missing_ok=True)

    def test_both_insecure_and_ca_bundle_emits_warning(self, tmp_path, monkeypatch):
        """Passing both --insecure and --ca-bundle must emit a UserWarning."""
        import warnings

        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        bundle = tmp_path / "ca.pem"
        bundle.write_text("fake-pem", encoding="utf-8")
        from vip.cli import _generate_temp_config

        path = None
        try:
            with warnings.catch_warnings(record=True) as w:
                warnings.simplefilter("always")
                path = _generate_temp_config(
                    _make_args(connect_url="https://c.example.com", insecure=True, ca_bundle=bundle)
                )
            assert any("--insecure" in str(warning.message) for warning in w), (
                "Expected a UserWarning about --insecure and --ca-bundle"
            )
        finally:
            if path:
                Path(path).unlink(missing_ok=True)

    def test_insecure_omits_ca_bundle_from_temp_config(self, tmp_path, monkeypatch):
        """When --insecure is set, ca_bundle must NOT be written to the temp config.

        load_config() validates ca_bundle existence; writing a nonexistent path
        when the user passes --insecure --ca-bundle <missing> would fail
        validation despite the user's intent to skip TLS verification entirely.
        """
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        # Deliberately use a *missing* file to prove validation is not triggered.
        missing_bundle = tmp_path / "does_not_exist.pem"
        from vip.cli import _generate_temp_config

        path = None
        try:
            import warnings

            with warnings.catch_warnings(record=True):
                warnings.simplefilter("always")
                path = _generate_temp_config(
                    _make_args(
                        connect_url="https://c.example.com",
                        insecure=True,
                        ca_bundle=missing_bundle,
                    )
                )
            content = Path(path).read_text(encoding="utf-8")
            assert "ca_bundle" not in content, (
                "ca_bundle must not appear in the temp config when --insecure is set"
            )
            # insecure=true must still be present
            assert "insecure = true" in content
        finally:
            if path:
                Path(path).unlink(missing_ok=True)


class TestVerifyLocalVersionFlags:
    """--connect-version, --workbench-version, --package-manager-version are
    encoded in the temp config.
    """

    def test_connect_version_written_to_temp_config(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(
            _make_args(connect_url="https://c.example.com", connect_version="2026.06.0")
        )
        try:
            cfg = load_config(path)
            assert cfg.connect.version == "2026.06.0"
        finally:
            Path(path).unlink(missing_ok=True)

    def test_workbench_version_written_to_temp_config(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(
            _make_args(workbench_url="https://w.example.com", workbench_version="2026.06.0")
        )
        try:
            cfg = load_config(path)
            assert cfg.workbench.version == "2026.06.0"
        finally:
            Path(path).unlink(missing_ok=True)

    def test_package_manager_version_written_to_temp_config(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(
            _make_args(
                package_manager_url="https://pm.example.com",
                package_manager_version="2026.06.0",
            )
        )
        try:
            cfg = load_config(path)
            assert cfg.package_manager.version == "2026.06.0"
        finally:
            Path(path).unlink(missing_ok=True)

    def test_no_version_set_when_flags_absent(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        path = _generate_temp_config(
            _make_args(
                connect_url="https://c.example.com",
                workbench_url="https://w.example.com",
                package_manager_url="https://pm.example.com",
            )
        )
        try:
            cfg = load_config(path)
            assert cfg.connect.version is None
            assert cfg.workbench.version is None
            assert cfg.package_manager.version is None
        finally:
            Path(path).unlink(missing_ok=True)

    def test_version_value_with_quote_survives_round_trip(self, tmp_path, monkeypatch):
        """Values containing a quote must not break the generated TOML."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import _generate_temp_config
        from vip.config import load_config

        tricky = '2026.06.0"; malicious = true'
        path = _generate_temp_config(
            _make_args(connect_url="https://c.example.com", connect_version=tricky)
        )
        try:
            cfg = load_config(path)
            assert cfg.connect.version == tricky
        finally:
            Path(path).unlink(missing_ok=True)


class TestVerifyLocalSnowflakeApiAuthGuard:
    """--api-auth is rejected with a friendly error when the IdP is Snowflake."""

    def test_api_auth_with_snowflake_idp_flag_exits(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import run_verify
        from vip.errors import ConfigError

        args = _make_args(
            package_manager_url="https://pm.example.com",
            api_auth=True,
            idp="snowflake",
        )
        with pytest.raises(ConfigError) as exc_info:
            run_verify(args)
        assert exc_info.value.exit_code == 1
        message = str(exc_info.value)
        assert "--api-auth is not supported with the Snowflake" in message
        assert "--headless-auth" in message

    def test_api_auth_with_snowflake_idp_from_config_exits(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        cfg = tmp_path / "vip.toml"
        cfg.write_text(
            '[package_manager]\nurl = "https://pm.example.com"\n'
            '[auth]\nprovider = "oauth2"\nidp = "snowflake"\n',
            encoding="utf-8",
        )
        from vip.cli import run_verify
        from vip.errors import ConfigError

        args = _make_args(config=str(cfg), api_auth=True)
        with pytest.raises(ConfigError) as exc_info:
            run_verify(args)
        assert exc_info.value.exit_code == 1
        assert "--api-auth is not supported with the Snowflake" in str(exc_info.value)

    def test_api_auth_without_snowflake_idp_no_exit(self, tmp_path, monkeypatch):
        """--api-auth is fine for non-Snowflake deployments."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        cmd = _capture_cmd(_make_args(package_manager_url="https://pm.example.com", api_auth=True))
        assert "--api-auth" in cmd

    def test_headless_auth_with_snowflake_idp_no_exit(self, tmp_path, monkeypatch):
        """The guard only targets --api-auth; --headless-auth + snowflake is allowed."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        cmd = _capture_cmd(
            _make_args(
                package_manager_url="https://pm.example.com",
                headless_auth=True,
                idp="snowflake",
            )
        )
        assert "--headless-auth" in cmd
        assert "--api-auth" not in cmd


class TestReorderHelpArgs:
    """`vip -h <subcommand>` should surface the subcommand's help, not top-level."""

    COMMANDS: ClassVar[set[str]] = {"verify", "cleanup", "install", "auth", "report"}

    def test_help_before_subcommand_is_moved_after(self):
        from vip.cli import _reorder_help_args

        result = _reorder_help_args(["-h", "verify"], self.COMMANDS)
        assert result == ["verify", "--help"]

    def test_long_help_flag_before_subcommand(self):
        from vip.cli import _reorder_help_args

        result = _reorder_help_args(["--help", "cleanup"], self.COMMANDS)
        assert result == ["cleanup", "--help"]

    def test_help_after_subcommand_is_untouched(self):
        from vip.cli import _reorder_help_args

        argv = ["verify", "-h"]
        assert _reorder_help_args(argv, self.COMMANDS) == argv

    def test_top_level_help_without_subcommand_is_untouched(self):
        from vip.cli import _reorder_help_args

        argv = ["-h"]
        assert _reorder_help_args(argv, self.COMMANDS) == argv

    def test_no_help_flag_is_untouched(self):
        from vip.cli import _reorder_help_args

        argv = ["verify", "--connect-url", "https://example.com"]
        assert _reorder_help_args(argv, self.COMMANDS) == argv

    def test_help_before_nested_subcommand(self):
        from vip.cli import _reorder_help_args

        result = _reorder_help_args(["-h", "auth", "mint-connect-key"], self.COMMANDS)
        assert result == ["auth", "mint-connect-key", "--help"]

    def test_help_inserted_before_passthrough_separator(self):
        from vip.cli import _reorder_help_args

        # The moved help flag must land before ``--`` -- after it argparse
        # treats every token as a positional, so help would never fire.
        result = _reorder_help_args(["-h", "verify", "--", "-x"], self.COMMANDS)
        assert result == ["verify", "--help", "--", "-x"]

    def test_help_with_separator_actually_shows_help(self):
        from vip.cli import main

        with (
            patch.object(sys, "argv", ["vip", "-h", "verify", "--", "-x"]),
            pytest.raises(SystemExit) as exc,
        ):
            main()
        # argparse exits 0 after printing help; a nonzero/None code would mean
        # it fell through to running the command instead.
        assert exc.value.code == 0


class TestVerifyDefaultXdist:
    """`vip verify` injects a conservative default worker count and grouping
    dist mode so pip-installed users get parallel-by-group execution too --
    pyproject.toml's addopts only apply from this repo's own rootdir.

    2 workers is the safe default: product tests log real sessions in against
    a shared deployment and a single shared test account, and higher default
    concurrency intermittently storms the OIDC IdP and exceeds small
    deployments' concurrent-session capacity. Users raise it with
    ``-- -n N`` when their deployment can handle more.
    """

    def test_default_run_injects_n_2_and_dist_loadgroup(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg)))
        assert "-n" in cmd
        assert cmd[cmd.index("-n") + 1] == "2"
        assert "--dist" in cmd
        assert cmd[cmd.index("--dist") + 1] == "loadgroup"

    def test_user_numprocesses_split_form_not_overridden(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), pytest_args=["-n", "4"]))
        # The vip-supplied default pair must not appear...
        assert not any(cmd[i] == "-n" and cmd[i + 1] == "2" for i in range(len(cmd) - 1))
        # ...while the user's own choice survives.
        assert any(cmd[i] == "-n" and cmd[i + 1] == "4" for i in range(len(cmd) - 1))

    def test_user_numprocesses_glued_form_not_overridden(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), pytest_args=["-n4"]))
        assert "-n4" in cmd
        assert not any(cmd[i] == "-n" and cmd[i + 1] == "2" for i in range(len(cmd) - 1))

    def test_user_numprocesses_long_glued_form_not_overridden(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), pytest_args=["--numprocesses=8"]))
        assert "--numprocesses=8" in cmd
        assert not any(cmd[i] == "-n" and cmd[i + 1] == "2" for i in range(len(cmd) - 1))

    def test_p_no_xdist_disables_both_defaults(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), pytest_args=["-p", "no:xdist"]))
        assert not any(cmd[i] == "-n" and cmd[i + 1] == "2" for i in range(len(cmd) - 1))
        assert "--dist" not in cmd

    def test_user_dist_load_not_overridden(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), pytest_args=["--dist", "load"]))
        assert not any(
            cmd[i] == "--dist" and cmd[i + 1] == "loadgroup" for i in range(len(cmd) - 1)
        )
        assert any(cmd[i] == "--dist" and cmd[i + 1] == "load" for i in range(len(cmd) - 1))

    def test_defaults_come_before_user_pytest_args(self, tmp_path):
        """Injected defaults are appended before user args, so an explicit
        later -n/--dist in pytest_args still wins in edge cases.
        """
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), pytest_args=["--tb=short"]))
        assert cmd.index("-n") < cmd.index("--tb=short")
        assert cmd.index("--dist") < cmd.index("--tb=short")


class TestFormatFlag:
    """--format / --ci control the --vip-format value forwarded to pytest."""

    def test_format_forwarded(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), format="json,junit,sarif"))
        assert "--vip-format=json,junit,sarif" in cmd

    def test_default_format_is_json(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg)))
        assert "--vip-format=json" in cmd

    def test_ci_flag_bundles_formats_and_tb_short(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), ci=True))
        assert "--vip-format=json,junit,sarif" in cmd
        assert "--tb=short" in cmd

    def test_unknown_format_rejected(self, tmp_path, monkeypatch):
        """Must call run_verify directly (a real raise): _capture_cmd/_capture_call
        patch ``vip.cli.verify.sys.exit`` to a no-op so run_verify falls through to
        subprocess.run for the "happy path" tests above, but that trick only
        ever suppressed the bare ``sys.exit`` calls that remain (e.g. the
        subprocess-return-code passthrough) — a ``raise ConfigError`` cannot be
        silenced that way, so an exit-path test has to call run_verify directly,
        like every other VipError assertion in this file (see
        TestVerifyLocalCredentialCheck._run_and_expect_exit).
        """
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import run_verify
        from vip.errors import ConfigError

        with pytest.raises(ConfigError) as exc_info:
            run_verify(
                _make_args(package_manager_url="https://pm.example.com", format="json,bogus")
            )
        assert exc_info.value.exit_code == 2

    def test_ci_overrides_explicit_format(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), ci=True, format="json"))
        assert "--vip-format=json,junit,sarif" in cmd

    def test_ci_rejects_interactive_auth(self, tmp_path, monkeypatch):
        """--ci is a non-interactive preset; combining with --interactive-auth
        must raise rather than silently ignoring one of the two. Calls
        run_verify directly (real raise) per the note on
        test_unknown_format_rejected above.
        """
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import run_verify
        from vip.errors import ConfigError

        with pytest.raises(ConfigError) as exc_info:
            run_verify(
                _make_args(
                    package_manager_url="https://pm.example.com",
                    ci=True,
                    interactive_auth=True,
                )
            )
        assert exc_info.value.exit_code == 1

    def test_ci_rejects_headless_auth(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        from vip.cli import run_verify
        from vip.errors import ConfigError

        with pytest.raises(ConfigError) as exc_info:
            run_verify(
                _make_args(
                    package_manager_url="https://pm.example.com",
                    ci=True,
                    headless_auth=True,
                )
            )
        assert exc_info.value.exit_code == 1


class _Resolved:
    """What the pytest subprocess was told to load: the path, its text and the parsed config."""

    def __init__(self, cmd: list[str], kwargs: dict, text: str, cfg: Any) -> None:
        self.cmd = cmd
        self.kwargs = kwargs
        self.text = text
        self.cfg = cfg


def _resolve(args: argparse.Namespace) -> _Resolved:
    """Run run_verify and capture the config the subprocess would load.

    The temp config is deleted when run_verify returns, so it is read inside the
    mocked subprocess.run.
    """
    from vip.config import load_config

    seen: dict[str, Any] = {}

    def fake_run(cmd, **kwargs):
        path = next(c.split("=", 1)[1] for c in cmd if c.startswith("--vip-config="))
        seen["resolved"] = _Resolved(
            list(cmd), kwargs, Path(path).read_text(encoding="utf-8"), load_config(path)
        )
        result = MagicMock()
        result.returncode = 0
        return result

    with (
        patch("vip.cli.verify.subprocess.run", side_effect=fake_run),
        patch("vip.cli.verify.sys.exit"),
    ):
        from vip.cli import run_verify

        run_verify(args)
    return seen["resolved"]


class TestFlagsOverrideConfigFile:
    """With --config (or a ./vip.toml) every flag overrides the file's value."""

    @pytest.fixture(autouse=True)
    def _env(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        monkeypatch.setenv("VIP_TEST_USERNAME", "admin")
        monkeypatch.setenv("VIP_TEST_PASSWORD", "env-only-password")
        self.tmp = tmp_path

    def _config(self, body: str) -> str:
        path = self.tmp / "vip.toml"
        path.write_text(body, encoding="utf-8")
        return str(path)

    def test_proxy_flag_overrides_file_proxy(self):
        cfg = self._config(
            '[connect]\nurl = "https://c.example.com"\n'
            '[proxy]\nurl = "http://file-proxy:1"\nno_proxy = ["a.example.com"]\n'
        )
        r = _resolve(_make_args(config=cfg, proxy="http://flag-proxy:2", no_proxy="b.example.com"))
        assert r.cfg.proxy.url == "http://flag-proxy:2"
        assert r.cfg.proxy.no_proxy == ["b.example.com"]
        assert r.kwargs["env"]["HTTPS_PROXY"] == "http://flag-proxy:2"

    def test_proxy_flag_applies_to_implicit_vip_toml(self):
        self._config('[connect]\nurl = "https://c.example.com"\n')
        r = _resolve(_make_args(proxy="http://corp:8080"))
        assert r.cfg.proxy.url == "http://corp:8080"

    def test_empty_no_proxy_disables_file_proxy(self):
        cfg = self._config(
            '[connect]\nurl = "https://c.example.com"\n[proxy]\nurl = "http://file-proxy:1"\n'
        )
        r = _resolve(_make_args(config=cfg, no_proxy=""))
        assert r.cfg.proxy.enabled is False
        assert "HTTPS_PROXY" not in r.kwargs["env"]

    def test_proxy_flag_reenables_file_disabled_proxy(self):
        cfg = self._config('[connect]\nurl = "https://c.example.com"\n[proxy]\nenabled = false\n')
        r = _resolve(_make_args(config=cfg, proxy="http://corp:8080"))
        assert r.cfg.proxy.enabled is True
        assert r.cfg.proxy.url == "http://corp:8080"

    def test_empty_no_proxy_with_proxy_clears_the_file_bypass_list(self):
        cfg = self._config(
            '[connect]\nurl = "https://c.example.com"\n'
            '[proxy]\nurl = "http://file-proxy:1"\nno_proxy = ["*"]\n'
        )
        r = _resolve(_make_args(config=cfg, proxy="http://new-proxy:2", no_proxy=""))
        assert r.cfg.proxy.url == "http://new-proxy:2"
        assert r.cfg.proxy.no_proxy == []
        assert r.cfg.proxy.enabled is True

    def test_proxy_without_no_proxy_keeps_the_file_bypass_list(self):
        cfg = self._config(
            '[connect]\nurl = "https://c.example.com"\n'
            '[proxy]\nurl = "http://file-proxy:1"\nno_proxy = ["keep.example.com"]\n'
        )
        r = _resolve(_make_args(config=cfg, proxy="http://new-proxy:2"))
        assert r.cfg.proxy.no_proxy == ["keep.example.com"]

    def test_empty_no_proxy_alone_drops_the_file_url_and_bypass_list(self):
        cfg = self._config(
            '[connect]\nurl = "https://c.example.com"\n'
            '[proxy]\nurl = "http://file-proxy:1"\nno_proxy = ["a.example.com"]\n'
        )
        r = _resolve(_make_args(config=cfg, no_proxy=""))
        assert r.cfg.proxy.enabled is False
        assert r.cfg.proxy.url == ""
        assert r.cfg.proxy.no_proxy == []

    def test_insecure_flag_overrides_file(self):
        cfg = self._config('[connect]\nurl = "https://c.example.com"\n')
        r = _resolve(_make_args(config=cfg, insecure=True))
        assert r.cfg.insecure is True

    def test_ca_bundle_flag_overrides_file_ca_bundle(self):
        (self.tmp / "file.pem").write_text("x", encoding="utf-8")
        (self.tmp / "flag.pem").write_text("x", encoding="utf-8")
        cfg = self._config(
            '[connect]\nurl = "https://c.example.com"\n[tls]\nca_bundle = "file.pem"\n'
        )
        r = _resolve(_make_args(config=cfg, ca_bundle=Path("flag.pem")))
        assert r.cfg.ca_bundle == Path("flag.pem")

    def test_insecure_flag_wins_over_file_ca_bundle(self):
        (self.tmp / "file.pem").write_text("x", encoding="utf-8")
        cfg = self._config(
            '[connect]\nurl = "https://c.example.com"\n[tls]\nca_bundle = "file.pem"\n'
        )
        with pytest.warns(UserWarning, match="--insecure"):
            r = _resolve(_make_args(config=cfg, insecure=True))
        assert r.cfg.verify is False
        assert r.cfg.ca_bundle is None

    def test_idp_flag_overrides_file_idp_and_keeps_idp_provider(self):
        cfg = self._config(
            '[connect]\nurl = "https://c.example.com"\n[auth]\nprovider = "saml"\nidp = "okta"\n'
        )
        r = _resolve(_make_args(config=cfg, idp="keycloak", headless_auth=True))
        assert r.cfg.auth.idp == "keycloak"
        assert r.cfg.auth.provider == "saml"

    def test_idp_flag_replaces_file_password_provider_with_oidc(self):
        cfg = self._config(
            '[connect]\nurl = "https://c.example.com"\n[auth]\nprovider = "password"\n'
        )
        r = _resolve(_make_args(config=cfg, idp="okta", headless_auth=True))
        assert r.cfg.auth.provider == "oidc"
        assert r.cfg.auth.idp == "okta"

    def test_provider_flag_overrides_file_provider(self):
        cfg = self._config(
            '[connect]\nurl = "https://c.example.com"\n[auth]\nprovider = "ldap"\nidp = "okta"\n'
        )
        r = _resolve(_make_args(config=cfg, provider="saml", headless_auth=True))
        assert r.cfg.auth.provider == "saml"
        assert r.cfg.auth.idp == "okta"

    def test_version_flags_override_file_versions(self):
        cfg = self._config(
            '[connect]\nurl = "https://c.example.com"\nversion = "2024.01.0"\n'
            '[workbench]\nurl = "https://w.example.com"\n'
            '[package_manager]\nurl = "https://p.example.com"\n'
        )
        r = _resolve(
            _make_args(
                config=cfg,
                connect_version="2026.06.0",
                workbench_version="2026.07.0",
                package_manager_version="2026.08.0",
            )
        )
        assert r.cfg.connect.version == "2026.06.0"
        assert r.cfg.workbench.version == "2026.07.0"
        assert r.cfg.package_manager.version == "2026.08.0"

    def test_product_url_flag_overrides_only_that_product(self):
        cfg = self._config(
            '[connect]\nurl = "https://file-connect.example.com"\n'
            '[workbench]\nurl = "https://file-wb.example.com"\n'
        )
        r = _resolve(_make_args(config=cfg, connect_url="https://flag-connect.example.com"))
        assert r.cfg.connect.url == "https://flag-connect.example.com"
        assert r.cfg.workbench.url == "https://file-wb.example.com"
        assert r.cfg.workbench.enabled is True

    def test_product_url_flag_enables_a_disabled_product(self):
        cfg = self._config('[connect]\nenabled = false\nurl = "https://old.example.com"\n')
        r = _resolve(_make_args(config=cfg, connect_url="https://new.example.com"))
        assert r.cfg.connect.is_configured
        assert r.cfg.connect.url == "https://new.example.com"

    def test_untouched_sections_pass_through_and_env_secrets_stay_out_of_the_file(
        self, monkeypatch
    ):
        monkeypatch.setenv("DS_CONN", "postgres://user:db-secret@db/x")
        monkeypatch.setenv("VIP_CONNECT_API_KEY", "env-only-api-key")
        cfg = self._config(
            '[general]\ndeployment_name = "Acme"\nextension_dirs = ["ext"]\n'
            '[connect]\nurl = "https://c.example.com"\n'
            '[workbench]\nurl = "https://w.example.com"\n'
            "[workbench.kubernetes]\nenabled = true\n"
            '[workbench.kubernetes.node_pool_profiles]\n"cpu-pool" = "Small"\n'
            '[runtimes]\nr_versions = ["4.4"]\n'
            '[data_sources.warehouse]\ntype = "postgres"\nconnection_string_env = "DS_CONN"\n'
        )
        r = _resolve(_make_args(config=cfg, insecure=True))
        assert r.cfg.deployment_name == "Acme"
        assert r.cfg.extension_dirs == ["ext"]
        assert r.cfg.workbench.kubernetes.node_pool_profiles == {"cpu-pool": "Small"}
        assert r.cfg.runtimes.r_versions == ["4.4"]
        assert r.cfg.data_sources[0].connection_string == "postgres://user:db-secret@db/x"
        assert 'connection_string_env = "DS_CONN"' in r.text
        for secret in ("db-secret", "env-only-api-key", "env-only-password"):
            assert secret not in r.text

    def test_relative_paths_resolve_against_cwd_not_the_config_location(self):
        (self.tmp / "certs").mkdir()
        (self.tmp / "certs" / "ca.pem").write_text("x", encoding="utf-8")
        (self.tmp / "conf").mkdir()
        cfg_path = self.tmp / "conf" / "vip.toml"
        cfg_path.write_text(
            '[general]\nextension_dirs = ["my-tests"]\n'
            '[connect]\nurl = "https://c.example.com"\n[tls]\nca_bundle = "certs/ca.pem"\n',
            encoding="utf-8",
        )
        r = _resolve(_make_args(config=str(cfg_path), connect_version="2026.06.0"))
        assert r.cfg.extension_dirs == ["my-tests"]
        assert r.cfg.ca_bundle == Path("certs/ca.pem")
        assert r.cfg.ca_bundle.resolve() == (self.tmp / "certs" / "ca.pem").resolve()

    def test_base_identity_is_handed_to_pytest_without_secrets(self):
        cfg = self._config(
            '[general]\ndeployment_name = "Acme"\n'
            '[connect]\nurl = "https://user:url-secret@a.example.com/x"\n'
            '[proxy]\nurl = "http://puser:proxy-secret@p:1"\n'
        )
        r = _resolve(_make_args(config=cfg, connect_url="https://flag.example.com", insecure=True))
        (arg,) = [c for c in r.cmd if c.startswith("--vip-base=")]
        assert json.loads(arg.split("=", 1)[1]) == {
            "deployment_name": "Acme",
            "products": {
                "connect": {"url": "https://a.example.com"},
                "workbench": {"url": ""},
                "package_manager": {"url": ""},
            },
        }
        assert "url-secret" not in arg
        assert "proxy-secret" not in arg

    def test_base_identity_redacts_a_scheme_less_token_url(self):
        cfg = self._config('[connect]\nurl = "TOKEN-ABC-0123@connect.example.com"\n')
        r = _resolve(_make_args(config=cfg, connect_url="https://flag.example.com"))
        (arg,) = [c for c in r.cmd if c.startswith("--vip-base=")]
        assert "TOKEN-ABC-0123" not in arg
        assert json.loads(arg.split("=", 1)[1])["products"]["connect"] == {
            "url": "https://connect.example.com"
        }

    def test_base_identity_marks_an_ambiguous_url_instead_of_recording_it(self):
        cfg = self._config('[connect]\nurl = "https://prod.example.com/@team"\n')
        r = _resolve(_make_args(config=cfg, connect_url="https://flag.example.com"))
        (arg,) = [c for c in r.cmd if c.startswith("--vip-base=")]
        assert json.loads(arg.split("=", 1)[1])["products"]["connect"] == {
            "url": "",
            "ambiguous": True,
        }

    def test_an_override_that_leaves_product_urls_alone_sends_no_base(self):
        cfg = self._config('[connect]\nurl = "https://prod.example.com/@team"\n')
        for flags in ({"insecure": True}, {"proxy": "http://corp:8080"}, {"connect_version": "1"}):
            r = _resolve(_make_args(config=cfg, **flags))
            assert not [c for c in r.cmd if "--vip-base" in c]

    def test_url_mode_and_no_override_runs_send_no_base(self):
        cfg = self._config('[connect]\nurl = "https://c.example.com"\n')
        assert not [c for c in _capture_cmd(_make_args(config=cfg)) if "--vip-base" in c]
        r = _resolve(_make_args(connect_url="https://flag.example.com"))
        assert not [c for c in r.cmd if "--vip-base" in c]

    def test_no_override_flags_pass_the_original_file_to_pytest(self):
        cfg = self._config('[connect]\nurl = "https://c.example.com"\n')
        cmd = _capture_cmd(_make_args(config=cfg))
        assert f"--vip-config={Path(cfg).resolve()}" in cmd

    def test_config_is_loaded_once_per_run(self):
        from vip.config import load_config

        cfg = self._config('[connect]\nurl = "https://c.example.com"\n')
        with patch("vip.cli.verify.load_config", wraps=load_config) as spy:
            _resolve(_make_args(config=cfg, proxy="http://corp:8080", idp="okta"))
        assert spy.call_count == 1

    def test_url_flag_with_config_overrides_instead_of_being_ignored(self):
        cfg = self._config('[connect]\nurl = "https://file.example.com"\n')
        r = _resolve(_make_args(config=cfg, workbench_url="https://w.example.com"))
        assert r.cfg.connect.url == "https://file.example.com"
        assert r.cfg.workbench.url == "https://w.example.com"

    def test_url_mode_still_disables_products_without_a_url_flag(self):
        self._config(
            '[connect]\nurl = "https://file.example.com"\n[tls]\ninsecure = true\n'
            '[auth]\nprovider = "saml"\n'
        )
        r = _resolve(_make_args(workbench_url="https://w.example.com"))
        assert r.cfg.connect.enabled is False
        assert r.cfg.workbench.url == "https://w.example.com"
        assert r.cfg.auth.provider == "saml"
        assert r.cfg.insecure is False


class TestMalformedConfigShapes:
    """A table of the wrong type is a ConfigError, not a traceback."""

    @pytest.fixture(autouse=True)
    def _env(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)
        self.tmp = tmp_path

    @pytest.mark.parametrize(
        ("body", "flags", "table"),
        [
            ('connect = "x"\n', {"connect_url": "https://c.example.com"}, "[connect]"),
            ('connect = "x"\n', {"connect_version": "2026.06.0"}, "[connect]"),
            ("proxy = 1\n", {"proxy": "http://corp:8080"}, "[proxy]"),
            ("proxy = 1\n", {"no_proxy": ""}, "[proxy]"),
            ("tls = []\n", {"insecure": True}, "[tls]"),
            ("auth = true\n", {"idp": "okta"}, "[auth]"),
        ],
    )
    def test_override_of_a_non_table_raises_config_error(self, body, flags, table):
        from vip.cli import run_verify
        from vip.errors import ConfigError

        (self.tmp / "vip.toml").write_text(body, encoding="utf-8")
        with pytest.raises(ConfigError, match=re.escape(f"{table} must be a table")):
            run_verify(_make_args(config=str(self.tmp / "vip.toml"), **flags))

    @pytest.mark.parametrize("body", ['connect = "x"\n', "proxy = 1\n", "tls = []\n"])
    def test_non_table_with_no_override_flags_raises_config_error(self, body):
        from vip.cli import run_verify
        from vip.errors import ConfigError

        (self.tmp / "vip.toml").write_text(body, encoding="utf-8")
        with pytest.raises(ConfigError):
            run_verify(_make_args(config=str(self.tmp / "vip.toml")))

    def test_non_table_auth_in_the_default_file_does_not_break_url_mode(self):
        (self.tmp / "vip.toml").write_text("auth = true\n", encoding="utf-8")
        r = _resolve(_make_args(connect_url="https://c.example.com", idp="okta", no_auth=True))
        assert r.cfg.auth.idp == "okta"
        assert r.cfg.auth.provider == "oidc"


class TestTomlWriter:
    """The temp-config writer round-trips what load_config reads."""

    def test_round_trip(self):
        import tomllib

        from vip.cli.verify import _dump_toml

        raw = {
            "general": {"deployment_name": 'Q"uote\nline', "extension_dirs": ["a", "b c"]},
            "performance": {"p95_response_time": 2.5, "load_user_counts": [10, 100]},
            "workbench": {
                "enabled": True,
                "kubernetes": {"node_pool_profiles": {"gpu pool": "Large", "cpu-pool": "S"}},
            },
            "data_sources": {"my.db": {"type": "postgres", "connection_string_env": "X"}},
            "tls": {"cert_expiry_warning_days": 0},
        }
        assert tomllib.loads(_dump_toml(raw)) == raw

    def test_round_trip_tricky_strings_and_shapes(self):
        import datetime
        import tomllib

        from vip.cli.verify import _dump_toml

        raw = {
            "general": {
                "deployment_name": "emoji \U0001f600 caf\u00e9 \u00f1",
                "quoted": 'say "hi"',
                "backslash": "C:\\certs\\ca.pem",
                "tab": "a\tb",
                "newline": "line1\nline2",
                "del": "x\x7fy",
                "empty": [],
                "since": datetime.date(2026, 11, 17),
            },
            "performance": {"p95_response_time": 2.5, "flag": True, "count": 3},
            "a": {"b": {"c": {"d": "deep"}}},
            "data_sources": {"my db.v2": {"type": "postgres"}},
            "things": {"rows": [{"k": 1}, {"k": 2, "nested": {"x": "y"}}]},
        }
        assert tomllib.loads(_dump_toml(raw)) == raw

    def test_vip_toml_example_round_trips(self):
        import tomllib

        from vip.cli.verify import _dump_toml

        example = Path(__file__).resolve().parent.parent / "vip.toml.example"
        raw = tomllib.loads(example.read_text(encoding="utf-8"))
        assert raw, "vip.toml.example parsed to nothing"
        assert tomllib.loads(_dump_toml(raw)) == raw


class TestAllowUnprovenFlag:
    """`vip verify --allow-unproven` opts out of the unproven exit code."""

    def test_flag_forwarded_to_pytest_when_set(self, tmp_path):
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), allow_unproven=True))
        assert "--vip-allow-unproven" in cmd

    def test_flag_absent_by_default(self, tmp_path):
        # Default is strict: an unverified check fails the run.
        cfg = tmp_path / "vip.toml"
        cfg.write_text("[general]\n", encoding="utf-8")
        cmd = _capture_cmd(_make_args(config=str(cfg), allow_unproven=False))
        assert "--vip-allow-unproven" not in cmd

    def _parse_verify(self, *argv: str) -> argparse.Namespace:
        """Parse a `vip verify` command line and return the namespace.

        The parser is built inside main(), so reach it the way the other CLI
        selftests do: run main() with run_verify stubbed out and capture the
        namespace it would have been handed.
        """
        seen: list[argparse.Namespace] = []
        with (
            patch("vip.cli.app.run_verify", side_effect=seen.append),
            patch.object(sys, "argv", ["vip", "verify", *argv]),
        ):
            from vip.cli import main

            main()
        assert seen, "run_verify was never reached"
        return seen[0]

    def test_parser_defaults_to_false(self):
        args = self._parse_verify("--connect-url", "https://example.com")
        assert args.allow_unproven is False

    def test_parser_accepts_the_flag(self):
        args = self._parse_verify("--connect-url", "https://example.com", "--allow-unproven")
        assert args.allow_unproven is True
