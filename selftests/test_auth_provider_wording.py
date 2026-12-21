"""provider = "oauth2" versus "oidc": config handling and error wording.

For sign-in the two run the same IdP round-trip, so there is no separate OAuth2
CI lane (see #808). They differ only in what VIP reads from the config and what
its errors call the protocol, which these tests pin.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from unittest.mock import MagicMock, PropertyMock

import pytest

from vip import auth as auth_mod
from vip.auth import AuthConfigError, start_headless_auth
from vip.auth.sso import _protocol_label
from vip.config import load_config


def _make_args(**overrides) -> argparse.Namespace:
    """The `vip verify` flags that decide provider and idp, everything else unset."""
    flags = {
        "config": None,
        "connect_url": None,
        "connect_version": None,
        "workbench_url": None,
        "workbench_version": None,
        "package_manager_url": None,
        "package_manager_version": None,
        "idp": None,
        "provider": None,
        "insecure": False,
        "ca_bundle": None,
        "proxy": None,
        "no_proxy": None,
    }
    return argparse.Namespace(**{**flags, **overrides})


@pytest.mark.parametrize(
    ("provider", "label"),
    [
        ("oidc", "OIDC"),
        ("oauth2", "OAuth2"),
        (" OAuth2 ", "OAuth2"),
        ("saml", "SAML"),
        ("ldap", ""),
        ("password", ""),
        ("", ""),
    ],
)
def test_protocol_label(provider, label):
    assert _protocol_label(provider) == label


def _timed_out_page(monkeypatch, url: str) -> MagicMock:
    """A page stuck at *url* with the deadline already expired, so nothing really waits."""
    page = MagicMock()
    type(page).url = PropertyMock(return_value=url)
    page.title.return_value = "Sign In"
    times = iter([0.0, 1000.0])
    monkeypatch.setattr(auth_mod.workbench.time, "monotonic", lambda: next(times))
    return page


@pytest.mark.parametrize(
    ("provider", "label", "other"), [("oauth2", "OAuth2", "OIDC"), ("oidc", "OIDC", "OAuth2")]
)
class TestTimeoutNamesTheConfiguredProtocol:
    def test_product_redirect_timeout(self, monkeypatch, provider, label, other):
        page = _timed_out_page(monkeypatch, "https://idp.example.com/login")

        with pytest.raises(auth_mod.AuthTimeoutError) as exc_info:
            auth_mod._wait_for_product_redirect(page, "https://wb.example.com", provider=provider)

        message = str(exc_info.value)
        assert message.startswith(f"{label} login did not complete")
        assert other not in message

    def test_workbench_timeout_reason(self, monkeypatch, provider, label, other):
        page = _timed_out_page(monkeypatch, "https://wb.example.com/auth-sign-in")
        page.goto.return_value = None
        page.wait_for_load_state.return_value = None

        reason = auth_mod._authenticate_workbench(page, "https://wb.example.com", provider=provider)

        assert reason is not None
        assert f"{label} session may not be shared" in reason
        assert other not in reason


@pytest.mark.parametrize("provider", ["oauth2", "oidc"])
def test_headless_auth_without_an_idp_names_the_provider(provider):
    with pytest.raises(AuthConfigError) as exc_info:
        start_headless_auth(
            connect_url="https://c.example.com",
            provider=provider,
            username="user",
            password="pass",
        )

    message = str(exc_info.value)
    assert f"provider={provider!r}" in message
    assert "requires [auth] idp" in message
    assert '"keycloak"' in message


class TestConfigHandling:
    @pytest.fixture(autouse=True)
    def _isolate(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("VIP_CONFIG", raising=False)

    @staticmethod
    def _loaded(args, base: Path | None):
        from vip.cli.verify import _generate_temp_config

        path = _generate_temp_config(args, base)
        try:
            return load_config(path)
        finally:
            Path(path).unlink(missing_ok=True)

    @pytest.mark.parametrize("provider", ["oauth2", "oidc"])
    def test_provider_flag_is_kept_with_an_idp(self, provider):
        args = _make_args(workbench_url="https://wb.example.com", provider=provider, idp="keycloak")

        cfg = self._loaded(args, None)

        assert (cfg.auth.provider, cfg.auth.idp) == (provider, "keycloak")

    def test_idp_alone_implies_oidc_not_oauth2(self):
        args = _make_args(workbench_url="https://wb.example.com", idp="keycloak")

        assert self._loaded(args, None).auth.provider == "oidc"

    def test_idp_keeps_an_oauth2_provider_from_the_file(self, tmp_path):
        base = tmp_path / "vip.toml"
        base.write_text('[auth]\nprovider = "oauth2"\n', encoding="utf-8")
        args = _make_args(config=str(base), idp="keycloak")

        assert self._loaded(args, base).auth.provider == "oauth2"

    def test_explicit_provider_overrides_the_files_oauth2(self, tmp_path):
        base = tmp_path / "vip.toml"
        base.write_text('[auth]\nprovider = "oauth2"\nidp = "keycloak"\n', encoding="utf-8")
        args = _make_args(config=str(base), provider="oidc")

        assert self._loaded(args, base).auth.provider == "oidc"

    def test_unknown_provider_lists_both_protocols(self):
        from vip.cli import run_verify
        from vip.errors import ConfigError

        with pytest.raises(ConfigError) as exc_info:
            run_verify(_make_args(workbench_url="https://wb.example.com", provider="bogus"))

        assert exc_info.value.exit_code == 2
        assert "unknown --provider value: bogus" in str(exc_info.value)
        assert "oidc" in str(exc_info.value)
        assert "oauth2" in str(exc_info.value)
