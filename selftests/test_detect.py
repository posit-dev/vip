"""Selftests for vip.detect and the min_version gate's use of detected versions.

A declared version always wins, detection only probes what is needed, and a
failed probe leaves the version unknown so the gate falls back to skip + N/A + warn.
"""

from __future__ import annotations

import httpx
import pytest

from vip import detect
from vip.config import ConnectConfig, PackageManagerConfig, VIPConfig


def _cfg(connect_version=None, pm_version=None, api_key="key"):
    return VIPConfig(
        connect=ConnectConfig(url="https://connect.test", version=connect_version, api_key=api_key),
        package_manager=PackageManagerConfig(url="https://pm.test", version=pm_version),
    )


def test_declared_version_wins_over_detected():
    pc = ConnectConfig(url="https://c.test", version="2026.01.0")
    pc.detected_version = "2026.11.0"
    assert pc.effective_version == "2026.01.0"


def test_detected_version_fills_in_when_none_declared():
    pc = ConnectConfig(url="https://c.test")
    pc.detected_version = "2026.11.0"
    assert pc.version is None
    assert pc.effective_version == "2026.11.0"


def test_detects_both_products(monkeypatch):
    monkeypatch.setattr(detect, "_connect_version", lambda cfg, cookies: "2026.10.1")
    monkeypatch.setattr(detect, "_package_manager_version", lambda cfg: "2026.11.0")
    cfg = _cfg()

    found = detect.detect_versions(cfg)
    detect.apply_versions(cfg, found)

    assert found == {"connect": "2026.10.1", "package_manager": "2026.11.0"}
    assert cfg.connect.version is None, "detection must not overwrite the declared field"
    assert cfg.connect.effective_version == "2026.10.1"


def test_declared_product_is_not_probed(monkeypatch):
    def boom(*_args):
        raise AssertionError("a declared version must not be probed")

    monkeypatch.setattr(detect, "_connect_version", boom)
    monkeypatch.setattr(detect, "_package_manager_version", lambda cfg: "2026.11.0")

    found = detect.detect_versions(_cfg(connect_version="2026.01.0"))

    assert found == {"package_manager": "2026.11.0"}


def test_products_filter_limits_probes(monkeypatch):
    probed = []
    monkeypatch.setattr(
        detect, "_connect_version", lambda cfg, cookies: probed.append("connect") or "1"
    )
    monkeypatch.setattr(detect, "_package_manager_version", lambda cfg: probed.append("pm") or "2")

    detect.detect_versions(_cfg(), products={"package_manager"})

    assert probed == ["pm"]


def test_failed_probe_warns_and_leaves_version_unknown(monkeypatch):
    def unreachable(cfg):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(detect, "_connect_version", lambda cfg, cookies: None)
    monkeypatch.setattr(detect, "_package_manager_version", unreachable)

    with pytest.warns(UserWarning, match="could not detect the package_manager version"):
        found = detect.detect_versions(_cfg())

    assert found == {}


def test_connect_without_credentials_is_not_probed(monkeypatch):
    def no_client(*_args, **_kwargs):
        raise AssertionError("anonymous server_settings has no version; do not call it")

    monkeypatch.setattr(detect, "resolve_url_scheme", no_client)
    monkeypatch.setattr(detect, "ConnectClient", no_client)

    assert detect._connect_version(_cfg(api_key=""), None) is None


@pytest.mark.parametrize(
    "payload",
    [[], None, "2026.11.0", {"version": 2026}, {"version": ["2026.11.0"]}],
    ids=["list", "null", "string", "int-version", "list-version"],
)
def test_malformed_payload_raises_value_error(payload):
    """ValueError is what detect_versions turns into a warning; anything else
    (AttributeError on a list) would abort collection.
    """
    with pytest.raises(ValueError, match=r"expected a JSON object|not a string"):
        detect._version_field(payload)


@pytest.mark.parametrize("payload", [{}, {"version": None}, {"version": ""}])
def test_missing_version_is_unknown(payload):
    assert detect._version_field(payload) is None


def test_malformed_response_warns_instead_of_crashing(monkeypatch):
    class FakePM:
        def __init__(self, *_args, **_kwargs):
            pass

        def status(self):
            return ["not", "an", "object"]

        def close(self):
            pass

    monkeypatch.setattr(detect, "resolve_url_scheme", lambda pc, **_kw: pc.url)
    monkeypatch.setattr(detect, "PackageManagerClient", FakePM)
    monkeypatch.setattr(detect, "_connect_version", lambda cfg, cookies: None)

    with pytest.warns(UserWarning, match="could not detect the package_manager version"):
        assert detect.detect_versions(_cfg()) == {}


def test_controller_records_versions_a_worker_detected():
    """results.json is written from the controller config; without this hook a
    version detected on a worker is reported as null.
    """
    from types import SimpleNamespace

    from vip.plugin import pytest_testnodedown
    from vip.stash import _vip_config_key

    cfg = _cfg()
    node = SimpleNamespace(
        config=SimpleNamespace(stash={_vip_config_key: cfg}),
        workeroutput={"vip_detected_versions": {"connect": "2026.10.1"}},
    )

    pytest_testnodedown(node)

    assert cfg.connect.effective_version == "2026.10.1"
    assert cfg.connect.version is None


def test_worker_hands_detected_versions_back(monkeypatch):
    from types import SimpleNamespace

    from vip.plugin import selection

    monkeypatch.setattr(selection, "detect_versions", lambda cfg, **_kw: {"connect": "2026.10.1"})
    cfg = _cfg()
    marker = SimpleNamespace(kwargs={"product": "connect", "version": "2026.06.0"}, args=())
    item = SimpleNamespace(
        get_closest_marker=lambda name: marker if name == "min_version" else None
    )
    config = SimpleNamespace(stash={}, option=SimpleNamespace(collectonly=False), workeroutput={})

    selection._detect_gated_versions(config, [item], cfg)

    assert config.workeroutput["vip_detected_versions"] == {"connect": "2026.10.1"}


def test_tls_setup_error_warns_instead_of_crashing(monkeypatch):
    import ssl

    def bad_bundle(cfg):
        raise ssl.SSLError("malformed CA bundle")

    monkeypatch.setattr(detect, "_connect_version", lambda cfg, cookies: None)
    monkeypatch.setattr(detect, "_package_manager_version", bad_bundle)

    with pytest.warns(UserWarning, match="could not detect the package_manager version"):
        assert detect.detect_versions(_cfg()) == {}
