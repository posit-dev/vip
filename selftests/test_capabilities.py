"""Selftests for capability attestation (#626): vip.capabilities and its report output."""

from __future__ import annotations

from pathlib import Path

from gherkin.parser import Parser

from vip import report_html, report_typst
from vip.capabilities import CATALOG, MARKER_PREFIX, declared, evaluate, marker_name
from vip.config import (
    DEFAULT_PUBLIC_CLONE_URL,
    ConnectConfig,
    DataSourceEntry,
    GitTestConfig,
    PackageManagerConfig,
    VIPConfig,
    WorkbenchConfig,
    load_config,
)
from vip.reporting import CapabilityResult, ReportData, TestResult

_VIP_TESTS = Path(__file__).resolve().parent.parent / "src" / "vip_tests"


def _cfg(**kw):
    return VIPConfig(
        connect=ConnectConfig(url="https://c.test" if kw.get("connect") else ""),
        workbench=WorkbenchConfig(url="https://w.test" if kw.get("workbench") else ""),
        package_manager=PackageManagerConfig(url="https://p.test" if kw.get("pm") else ""),
        email_enabled=kw.get("email", False),
        chronicle_enabled=kw.get("chronicle", False),
    )


def _ids(cfg):
    return [c.id for c in declared(cfg)]


class TestDeclared:
    def test_nothing_configured_declares_nothing(self):
        assert _ids(_cfg()) == []

    def test_connect_alone(self):
        assert _ids(_cfg(connect=True)) == ["connect.reachable", "connect.login", "connect.api_key"]

    def test_email_and_chronicle_follow_their_flags(self):
        ids = _ids(_cfg(connect=True, workbench=True, email=True, chronicle=True))
        assert {"connect.email", "connect.chronicle", "workbench.chronicle"} <= set(ids)

    def test_flags_without_their_product_declare_nothing(self):
        assert _ids(_cfg(pm=True, email=True, chronicle=True)) == [
            "package_manager.reachable",
            "package_manager.serves_packages",
        ]

    def test_runtimes_and_data_sources_declare_for_each_product(self):
        cfg = _cfg(connect=True, workbench=True)
        cfg.runtimes.r_versions = ["4.5.2"]
        cfg.runtimes.python_versions = ["3.12.11"]
        cfg.data_sources = [DataSourceEntry(name="db", type="postgres")]
        ids = set(_ids(cfg))
        assert {
            "connect.r_versions",
            "connect.python_versions",
            "workbench.r_versions",
            "workbench.python_versions",
            "workbench.data_sources",
        } <= ids
        # The Connect data-source scenario runs from the VIP runner, so it cannot
        # prove that Connect reaches the sources; no capability claims it.
        assert "connect.data_sources" not in ids

    def test_workbench_options_declare_their_capabilities(self):
        cfg = _cfg(workbench=True)
        cfg.workbench.extensions.vscode = ["ms-python.python"]
        cfg.workbench.session_profiles = ["Small"]
        cfg.workbench.git_test = GitTestConfig(
            clone_url="https://example.com/r.git", auth_method="none"
        )
        cfg.workbench.idle_timeout_minutes = 5
        ids = set(_ids(cfg))
        assert {
            "workbench.extensions_vscode",
            "workbench.session_profiles",
            "workbench.git_clone",
            "workbench.idle_timeout",
        } <= ids
        assert "workbench.extensions_positron" not in ids
        assert "workbench.git_push" not in ids, "an anonymous clone has no token to push with"

    def test_kubernetes_declares_no_capacity_capability(self):
        # No scenario checks that sessions run as Kubernetes pods, so enabling
        # Kubernetes in vip.toml claims nothing.
        cfg = _cfg(workbench=True)
        cfg.workbench.kubernetes.enabled = True
        assert not any("kubernetes" in cap_id for cap_id in _ids(cfg))

    def test_the_default_git_clone_target_declares_nothing(self, tmp_path):
        """With no [workbench.git_test], VIP clones its own default repo; nothing is claimed."""
        toml = tmp_path / "vip.toml"
        toml.write_text('[workbench]\nurl = "https://wb.example.com"\n', encoding="utf-8")
        cfg = load_config(toml)
        assert cfg.workbench.git_test is not None
        assert "workbench.git_clone" not in _ids(cfg)

    def test_an_explicit_block_for_the_default_repo_still_declares(self, tmp_path, monkeypatch):
        """Writing [workbench.git_test] is a claim, even when it names the default repo."""
        monkeypatch.setenv("VIP_GIT_TOKEN", "t")
        toml = tmp_path / "vip.toml"
        toml.write_text(
            '[workbench]\nurl = "https://wb.example.com"\n\n[workbench.git_test]\n'
            f'clone_url = "{DEFAULT_PUBLIC_CLONE_URL}"\nauth_method = "https-token"\n',
            encoding="utf-8",
        )
        assert {"workbench.git_clone", "workbench.git_push"} <= set(_ids(load_config(toml)))

    def test_a_package_manager_token_declares_authenticated_repos(self):
        cfg = _cfg(pm=True)
        cfg.package_manager.token = "t"
        assert "package_manager.authenticated_repos" in _ids(cfg)


def _result(nodeid, outcome, *caps):
    return {"nodeid": nodeid, "outcome": outcome, "markers": [marker_name(c) for c in caps]}


class TestEvaluate:
    def _status(self, results, cap_id="connect.login"):
        (row,) = evaluate([CATALOG[cap_id]], results)
        return row["status"]

    def test_a_passing_tagged_check_verifies(self):
        results = [_result("a", "failed", "connect.login"), _result("b", "passed", "connect.login")]
        assert self._status(results) == "verified"

    def test_a_selected_check_that_did_not_pass_is_unproven(self):
        assert self._status([_result("a", "skipped", "connect.login")]) == "unproven"
        assert self._status([_result("a", "failed", "connect.login")]) == "unproven"

    def test_no_selected_check_is_not_checked(self):
        assert self._status([_result("a", "passed", "connect.api_key")]) == "not_checked"

    def test_selected_but_never_run_is_unproven(self):
        (row,) = evaluate([CATALOG["connect.login"]], [], selected={"connect.login"})
        assert row["status"] == "unproven"

    def test_lists_the_checks_that_ran(self):
        (row,) = evaluate([CATALOG["connect.login"]], [_result("x::t", "passed", "connect.login")])
        assert row["checks"] == ["x::t"]


# ---------------------------------------------------------------------------
# Feature-file guards
# ---------------------------------------------------------------------------


def _all_tags() -> set[str]:
    tags: set[str] = set()

    def walk(node):
        if isinstance(node, dict):
            for tag in node.get("tags", []):
                tags.add(tag["name"].lstrip("@"))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for path in _VIP_TESTS.rglob("*.feature"):
        walk(Parser().parse(path.read_text(encoding="utf-8")))
    return tags


def test_every_capability_has_a_scenario_that_proves_it():
    tags = _all_tags()
    missing = [cap_id for cap_id in CATALOG if marker_name(cap_id) not in tags]
    assert not missing, f"no @proves tag in src/vip_tests for: {missing}"


def test_every_proves_tag_names_a_known_capability():
    known = {marker_name(cap_id) for cap_id in CATALOG}
    unknown = sorted(t for t in _all_tags() if t.startswith(MARKER_PREFIX) and t not in known)
    assert not unknown, f"@proves tags with no capability in vip.capabilities.CATALOG: {unknown}"


# ---------------------------------------------------------------------------
# Report rendering
# ---------------------------------------------------------------------------


def _data():
    return ReportData(
        results=[TestResult(nodeid="t", outcome="passed")],
        capabilities=[
            CapabilityResult("connect.login", "Users can log in to Connect", "connect", "verified"),
            CapabilityResult(
                "workbench.login", "Users can log in to Workbench", "workbench", "unproven"
            ),
            CapabilityResult("connect.email", "Connect sends email", "connect", "not_checked"),
        ],
    )


def test_html_section_lists_every_capability():
    html = report_html.render_capabilities_table(_data())
    assert "1 of 3 declared capabilities verified (1 not checked in this run)." in html
    for label in ("VERIFIED", "UNPROVEN", "NOT CHECKED", "workbench.login"):
        assert label in html


def test_typst_section_lists_every_capability():
    typst = report_typst.render_capabilities_table(_data())
    for label in ("VERIFIED", "UNPROVEN", "NOT CHECKED", "workbench.login"):
        assert label in typst
    assert "Declared Capabilities" in report_typst.render_document(_data(), {})


def test_an_unproven_capability_makes_the_headline_unproven():
    from vip.report_content import summary_status

    assert summary_status(_data()) == "UNPROVEN"


def test_an_old_results_json_renders_without_capabilities():
    assert "No declared capabilities" in report_html.render_capabilities_table(ReportData())
