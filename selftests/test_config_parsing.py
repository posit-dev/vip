"""Tests for vip.config parsing: URL normalisation, validation errors, env overrides."""

from __future__ import annotations

import tomllib

import pytest

from vip.config import (
    DEFAULT_PUBLIC_CLONE_URL,
    AuthConfig,
    GitTestConfig,
    PackageManagerConfig,
    VIPConfig,
    WorkbenchConfig,
    WorkbenchKubernetesConfig,
    _normalize_url,
    config_from_raw,
    load_config,
)

_SECRET_ENV_VARS = (
    "VIP_CONNECT_API_KEY",
    "VIP_WORKBENCH_API_KEY",
    "VIP_PACKAGE_MANAGER_TOKEN",
    "VIP_PM_TOKEN",
    "VIP_GIT_TOKEN",
    "VIP_TEST_USERNAME",
    "VIP_TEST_PASSWORD",
    "VIP_CONFIG",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in _SECRET_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


class TestNormalizeUrl:
    def test_empty_url_is_untouched_and_not_inferred(self):
        assert _normalize_url("") == ("", False)

    def test_bare_host_gets_https_and_is_marked_inferred(self):
        assert _normalize_url("connect.example.com") == ("https://connect.example.com", True)

    def test_explicit_http_is_kept_and_not_inferred(self):
        assert _normalize_url("http://connect.example.com") == ("http://connect.example.com", False)

    def test_root_slash_is_stripped(self):
        assert _normalize_url("https://connect.example.com/") == (
            "https://connect.example.com",
            False,
        )

    def test_subpath_gets_trailing_slash(self):
        assert _normalize_url("https://host.example.com/pwb") == (
            "https://host.example.com/pwb/",
            False,
        )

    def test_subpath_with_trailing_slash_is_unchanged(self):
        assert _normalize_url("https://host.example.com/pwb/") == (
            "https://host.example.com/pwb/",
            False,
        )

    def test_bare_host_with_subpath_is_inferred_and_slashed(self):
        assert _normalize_url("host.example.com/connect") == (
            "https://host.example.com/connect/",
            True,
        )


class TestWorkbenchKubernetesConfig:
    def test_defaults(self):
        k8s = WorkbenchKubernetesConfig()
        assert k8s.enabled is False
        assert k8s.namespace == "posit-team"
        assert k8s.node_pool_profiles == {}
        assert k8s.max_sessions is None
        assert k8s.profile_cpu_limit == {}
        assert k8s.profile_memory_limit_gib == {}
        assert k8s.is_configured is False

    def test_from_dict_empty_uses_defaults(self):
        assert WorkbenchKubernetesConfig.from_dict({}) == WorkbenchKubernetesConfig()

    def test_from_dict_full(self):
        k8s = WorkbenchKubernetesConfig.from_dict(
            {
                "enabled": True,
                "namespace": "wb",
                "node_pool_profiles": {"cpu-pool": "Small"},
                "max_sessions": 12,
                "profile_cpu_limit": {"Small": 1.0},
                "profile_memory_limit_gib": {"Small": 2.5},
            }
        )
        assert k8s.is_configured is True
        assert k8s.namespace == "wb"
        assert k8s.node_pool_profiles == {"cpu-pool": "Small"}
        assert k8s.max_sessions == 12
        assert k8s.profile_cpu_limit == {"Small": 1.0}
        assert k8s.profile_memory_limit_gib == {"Small": 2.5}

    def test_default_dicts_are_not_shared_between_instances(self):
        first = WorkbenchKubernetesConfig()
        first.node_pool_profiles["a"] = "b"
        assert WorkbenchKubernetesConfig().node_pool_profiles == {}

    def test_parsed_from_workbench_kubernetes_table(self, tmp_toml):
        cfg = load_config(
            tmp_toml(
                """
[workbench]
url = "https://wb.example.com"

[workbench.kubernetes]
enabled = true
namespace = "custom"
"""
            )
        )
        assert cfg.workbench.kubernetes.enabled is True
        assert cfg.workbench.kubernetes.namespace == "custom"


class TestGitTestConfig:
    def test_default_auth_method_is_https_token(self):
        assert GitTestConfig().auth_method == "https-token"

    def test_token_from_env_when_https_token(self, monkeypatch):
        monkeypatch.setenv("VIP_GIT_TOKEN", "ghp_env")
        assert GitTestConfig(clone_url="https://x/y.git").token == "ghp_env"

    def test_explicit_token_beats_env(self, monkeypatch):
        monkeypatch.setenv("VIP_GIT_TOKEN", "ghp_env")
        assert GitTestConfig(token="ghp_explicit").token == "ghp_explicit"

    def test_none_auth_discards_env_token(self, monkeypatch):
        monkeypatch.setenv("VIP_GIT_TOKEN", "ghp_env")
        assert GitTestConfig(auth_method="none").token == ""

    def test_none_auth_discards_explicit_token(self):
        assert GitTestConfig(auth_method="none", token="ghp_explicit").token == ""

    def test_unsupported_auth_method_raises_with_supported_values(self):
        with pytest.raises(ValueError, match=r"auth_method='ssh' is not supported.*https-token"):
            GitTestConfig(auth_method="ssh")

    def test_repr_masks_token(self):
        text = repr(GitTestConfig(clone_url="https://x/y.git", token="ghp_secret"))
        assert "ghp_secret" not in text
        assert "token='***'" in text

    def test_from_dict(self):
        cfg = GitTestConfig.from_dict(
            {"clone_url": "https://x/y.git", "auth_method": "https-token", "token": "t"}
        )
        assert (cfg.clone_url, cfg.auth_method, cfg.token) == (
            "https://x/y.git",
            "https-token",
            "t",
        )


class TestWorkbenchFromDict:
    def test_absent_git_test_synthesizes_anonymous_public_clone(self):
        git = WorkbenchConfig.from_dict({}).git_test
        assert git is not None
        assert git.clone_url == "https://github.com/posit-dev/posit-cli.git"
        assert git.clone_url == DEFAULT_PUBLIC_CLONE_URL
        assert git.auth_method == "none"
        assert git.token == ""

    def test_present_git_test_is_used_verbatim(self):
        git = WorkbenchConfig.from_dict(
            {"git_test": {"clone_url": "https://git.example.com/r.git", "token": "tok"}}
        ).git_test
        assert git is not None
        assert git.clone_url == "https://git.example.com/r.git"
        assert git.auth_method == "https-token"
        assert git.token == "tok"

    def test_invalid_git_auth_method_propagates(self):
        with pytest.raises(ValueError, match="auth_method"):
            WorkbenchConfig.from_dict({"git_test": {"auth_method": "oauth"}})

    def test_defaults(self):
        wb = WorkbenchConfig.from_dict({})
        assert wb.enabled is True
        assert wb.session_profiles is None
        assert wb.session_count == 3
        assert wb.job_timeout == 120
        assert wb.idle_timeout_minutes is None
        assert wb.idle_grace_seconds == 60
        assert wb.kubernetes == WorkbenchKubernetesConfig()

    def test_session_profiles_and_count(self):
        wb = WorkbenchConfig.from_dict({"session_profiles": ["Small", "Large"], "session_count": 7})
        assert wb.session_profiles == ["Small", "Large"]
        assert wb.session_count == 7

    def test_api_key_from_env(self, monkeypatch):
        monkeypatch.setenv("VIP_WORKBENCH_API_KEY", "wb-env-key")
        assert WorkbenchConfig.from_dict({"url": "wb.example.com"}).api_key == "wb-env-key"

    def test_toml_api_key_beats_env(self, monkeypatch):
        monkeypatch.setenv("VIP_WORKBENCH_API_KEY", "wb-env-key")
        assert WorkbenchConfig.from_dict({"api_key": "wb-toml-key"}).api_key == "wb-toml-key"

    def test_unknown_keys_are_ignored(self):
        assert WorkbenchConfig.from_dict({"no_such_key": 1}).job_timeout == 120


class TestPackageManagerConfig:
    def test_from_dict(self):
        pm = PackageManagerConfig.from_dict(
            {"url": "ppm.example.com", "version": "2026.11", "token": "pm-token"}
        )
        assert pm.url == "https://ppm.example.com"
        assert pm.url_scheme_inferred is True
        assert pm.version == "2026.11"
        assert pm.token == "pm-token"
        assert pm.is_configured is True

    def test_token_from_primary_env_var(self, monkeypatch):
        monkeypatch.setenv("VIP_PACKAGE_MANAGER_TOKEN", "primary")
        assert PackageManagerConfig().token == "primary"

    def test_token_falls_back_to_legacy_env_var(self, monkeypatch):
        monkeypatch.setenv("VIP_PM_TOKEN", "legacy")
        assert PackageManagerConfig().token == "legacy"

    def test_primary_env_var_beats_legacy(self, monkeypatch):
        monkeypatch.setenv("VIP_PACKAGE_MANAGER_TOKEN", "primary")
        monkeypatch.setenv("VIP_PM_TOKEN", "legacy")
        assert PackageManagerConfig().token == "primary"

    def test_toml_token_beats_env(self, monkeypatch):
        monkeypatch.setenv("VIP_PACKAGE_MANAGER_TOKEN", "primary")
        assert PackageManagerConfig.from_dict({"token": "toml"}).token == "toml"

    def test_repr_masks_token(self):
        text = repr(PackageManagerConfig(url="https://ppm.example.com", token="pm-secret"))
        assert "pm-secret" not in text
        assert "token='***'" in text


class TestAuthConfigEnv:
    def test_defaults(self):
        auth = AuthConfig()
        assert (auth.provider, auth.username, auth.password, auth.idp) == ("password", "", "", "")

    def test_credentials_from_env(self, monkeypatch):
        monkeypatch.setenv("VIP_TEST_USERNAME", "env-user")
        monkeypatch.setenv("VIP_TEST_PASSWORD", "env-pass")
        auth = AuthConfig.from_dict({})
        assert (auth.username, auth.password) == ("env-user", "env-pass")

    def test_toml_credentials_beat_env(self, monkeypatch):
        monkeypatch.setenv("VIP_TEST_USERNAME", "env-user")
        monkeypatch.setenv("VIP_TEST_PASSWORD", "env-pass")
        auth = AuthConfig.from_dict({"username": "toml-user", "password": "toml-pass"})
        assert (auth.username, auth.password) == ("toml-user", "toml-pass")

    def test_repr_masks_password(self):
        text = repr(AuthConfig(username="alice", password="hunter2"))
        assert "hunter2" not in text
        assert "username='alice'" in text
        assert "password='***'" in text


class TestVIPConfigVerify:
    def test_insecure_wins_over_ca_bundle(self, tmp_path):
        bundle = tmp_path / "ca.pem"
        bundle.write_text("x", encoding="utf-8")
        assert VIPConfig(insecure=True, ca_bundle=bundle).verify is False

    def test_ca_bundle_returns_path_string(self, tmp_path):
        bundle = tmp_path / "ca.pem"
        bundle.write_text("x", encoding="utf-8")
        assert VIPConfig(ca_bundle=bundle).verify == str(bundle)

    def test_default_verifies_with_system_store(self):
        assert VIPConfig().verify is True


class TestLoadConfigValidation:
    def test_missing_file_warns_with_path(self, tmp_path):
        missing = tmp_path / "nope.toml"
        with pytest.warns(UserWarning, match="Config file not found: .*nope.toml"):
            cfg = load_config(missing)
        assert cfg.deployment_name == "Posit Team"

    def test_missing_default_file_warns(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        with pytest.warns(UserWarning, match="Config file not found: vip.toml"):
            load_config()

    def test_malformed_toml_raises_decode_error(self, tmp_toml):
        with pytest.raises(tomllib.TOMLDecodeError):
            load_config(tmp_toml("[connect\nurl = 1"))

    def test_ca_bundle_missing_file_raises(self, tmp_toml, tmp_path):
        missing = tmp_path / "missing.pem"
        path = tmp_toml(f'[tls]\nca_bundle = "{missing}"\n')
        with pytest.raises(ValueError, match=r"\[tls\] ca_bundle path does not exist"):
            load_config(path)

    def test_ca_bundle_directory_raises(self, tmp_toml, tmp_path):
        path = tmp_toml(f'[tls]\nca_bundle = "{tmp_path}"\n')
        with pytest.raises(ValueError, match="not a file"):
            load_config(path)

    def test_ca_bundle_existing_file_accepted(self, tmp_toml, tmp_path):
        bundle = tmp_path / "ca.pem"
        bundle.write_text("x", encoding="utf-8")
        cfg = load_config(tmp_toml(f'[tls]\nca_bundle = "{bundle}"\n'))
        assert cfg.ca_bundle == bundle

    def test_negative_cert_expiry_warning_days_raises(self, tmp_toml):
        with pytest.raises(ValueError, match=r"cert_expiry_warning_days must be >= 0, got -1"):
            load_config(tmp_toml("[tls]\ncert_expiry_warning_days = -1\n"))

    def test_zero_cert_expiry_warning_days_allowed(self, tmp_toml):
        assert (
            load_config(tmp_toml("[tls]\ncert_expiry_warning_days = 0\n")).cert_expiry_warning_days
            == 0
        )

    def test_workbench_extensions_invalid_type_raises(self, tmp_toml):
        path = tmp_toml("[workbench.extensions]\nvscode = 5\n")
        with pytest.raises(ValueError, match=r"workbench.extensions.vscode must be a list"):
            load_config(path)

    def test_invalid_git_auth_method_in_toml_raises(self, tmp_toml):
        path = tmp_toml('[workbench.git_test]\nauth_method = "ssh"\n')
        with pytest.raises(ValueError, match="auth_method"):
            load_config(path)

    def test_vip_config_env_pointing_at_missing_file_warns(self, tmp_path, monkeypatch):
        monkeypatch.setenv("VIP_CONFIG", str(tmp_path / "absent.toml"))
        with pytest.warns(UserWarning, match="absent.toml"):
            load_config()


class TestConfigFromRaw:
    def test_empty_dict_yields_defaults(self):
        cfg = config_from_raw({})
        assert cfg.deployment_name == "Posit Team"
        assert cfg.extension_dirs == []
        assert cfg.data_sources == []
        assert cfg.insecure is False
        assert cfg.ca_bundle is None
        assert cfg.cert_expiry_warning_days == 30
        assert cfg.connect.is_configured is False
        assert cfg.workbench.is_configured is False
        assert cfg.package_manager.is_configured is False

    def test_all_products_and_secrets_from_env(self, monkeypatch):
        monkeypatch.setenv("VIP_CONNECT_API_KEY", "c-key")
        monkeypatch.setenv("VIP_PACKAGE_MANAGER_TOKEN", "p-token")
        cfg = config_from_raw(
            {
                "connect": {"url": "connect.example.com"},
                "workbench": {"url": "https://wb.example.com/pwb"},
                "package_manager": {"url": "http://ppm.example.com/"},
            }
        )
        assert cfg.connect.url == "https://connect.example.com"
        assert cfg.connect.api_key == "c-key"
        assert cfg.workbench.url == "https://wb.example.com/pwb/"
        assert cfg.package_manager.url == "http://ppm.example.com"
        assert cfg.package_manager.token == "p-token"
        assert cfg.product_config("package_manager") is cfg.package_manager

    def test_runtime_exclusions(self):
        cfg = config_from_raw(
            {
                "runtimes": {
                    "r_versions": ["4.4.0"],
                    "python_versions": ["3.12.1"],
                    "r_excluded_versions": ["3.6.3"],
                    "python_excluded_versions": ["2.7.18"],
                }
            }
        )
        assert cfg.runtimes.r_versions == ["4.4.0"]
        assert cfg.runtimes.python_versions == ["3.12.1"]
        assert cfg.runtimes.r_excluded_versions == ["3.6.3"]
        assert cfg.runtimes.python_excluded_versions == ["2.7.18"]

    def test_data_source_env_var_unset_keeps_literal_connection_string(self, monkeypatch):
        monkeypatch.delenv("UNSET_DB_CONN", raising=False)
        cfg = config_from_raw(
            {
                "data_sources": {
                    "db": {
                        "type": "postgres",
                        "connection_string": "postgresql://literal/db",
                        "connection_string_env": "UNSET_DB_CONN",
                    }
                }
            }
        )
        assert cfg.data_sources[0].connection_string == "postgresql://literal/db"

    def test_data_source_repr_masks_connection_string(self):
        cfg = config_from_raw(
            {
                "data_sources": {
                    "db": {"type": "postgres", "connection_string": "postgresql://u:p@h/d"}
                }
            }
        )
        text = repr(cfg.data_sources[0])
        assert "u:p@h" not in text
        assert "connection_string='***'" in text

    def test_proxy_table_is_parsed(self):
        cfg = config_from_raw(
            {"proxy": {"url": "http://proxy.example.com:3128", "no_proxy": "a.example.com, b"}}
        )
        assert cfg.proxy.url == "http://proxy.example.com:3128"
        assert cfg.proxy.no_proxy == ["a.example.com", "b"]
        assert cfg.proxy.enabled is True
