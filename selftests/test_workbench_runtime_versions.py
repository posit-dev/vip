"""Tests for Workbench runtime version verification feature."""

from __future__ import annotations

import textwrap

import pytest

from vip.config import RuntimesConfig, VIPConfig, load_config


class TestRuntimesConfigExcluded:
    def test_defaults_to_empty_excluded_lists(self):
        rc = RuntimesConfig()
        assert rc.r_excluded_versions == []
        assert rc.python_excluded_versions == []

    def test_accepts_excluded_versions(self):
        rc = RuntimesConfig(
            r_versions=["4.3.1", "4.4.0"],
            python_versions=["3.11.0"],
            r_excluded_versions=["3.6.3"],
            python_excluded_versions=["2.7.18"],
        )
        assert rc.r_excluded_versions == ["3.6.3"]
        assert rc.python_excluded_versions == ["2.7.18"]

    def test_load_config_reads_excluded_versions(self, tmp_path):
        cfg_file = tmp_path / "vip.toml"
        cfg_file.write_text(
            textwrap.dedent("""\
                [runtimes]
                r_versions = ["4.3.1", "4.4.0"]
                python_versions = ["3.11.0"]
                r_excluded_versions = ["3.6.3", "3.5.0"]
                python_excluded_versions = ["2.7.18"]
            """),
            encoding="utf-8",
        )
        config = load_config(cfg_file)
        assert config.runtimes.r_versions == ["4.3.1", "4.4.0"]
        assert config.runtimes.python_versions == ["3.11.0"]
        assert config.runtimes.r_excluded_versions == ["3.6.3", "3.5.0"]
        assert config.runtimes.python_excluded_versions == ["2.7.18"]

    def test_load_config_excluded_default_empty(self, tmp_path):
        cfg_file = tmp_path / "vip.toml"
        cfg_file.write_text(
            textwrap.dedent("""\
                [runtimes]
                r_versions = ["4.3.1"]
            """),
            encoding="utf-8",
        )
        config = load_config(cfg_file)
        assert config.runtimes.r_excluded_versions == []
        assert config.runtimes.python_excluded_versions == []

    def test_vip_config_default_runtimes_excluded_empty(self):
        config = VIPConfig()
        assert config.runtimes.r_excluded_versions == []
        assert config.runtimes.python_excluded_versions == []


class TestRuntimeVersionsFeatureFile:
    @pytest.fixture
    def feature_path(self):
        from pathlib import Path

        return (
            Path(__file__).parent.parent
            / "src"
            / "vip_tests"
            / "workbench"
            / "test_runtime_versions.feature"
        )

    def test_feature_file_exists(self, feature_path):
        assert feature_path.exists(), f"Feature file not found: {feature_path}"

    def test_feature_has_workbench_tag(self, feature_path):
        content = feature_path.read_text(encoding="utf-8")
        assert "@workbench" in content

    def test_feature_has_the_r_and_python_scenarios(self, feature_path):
        from vip.gherkin import parse_feature_file

        result = parse_feature_file(feature_path)
        assert [s["title"] for s in result["scenarios"]] == [
            "Launched RStudio session can run each expected R version",
            "Launched RStudio session can run each expected Python version",
        ]

    def test_feature_scenario_covers_r_version_in_session(self, feature_path):
        from vip.gherkin import parse_feature_file

        result = parse_feature_file(feature_path)
        titles = [s["title"] for s in result["scenarios"]]
        assert any("RStudio" in t or "session" in t.lower() for t in titles)
