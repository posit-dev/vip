"""Selftests for the OAuth integration config, client methods and helpers."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest

from vip.capabilities import declared
from vip.clients.connect import ConnectClient
from vip.config import ConnectConfig, OAuthTokenExchangeConfig, VIPConfig, config_from_raw
from vip_tests.connect.oauth import (
    build_exchange_bundle,
    content_environment,
    content_name,
    endpoints_to_probe,
    integration_auth_type,
    matching_integrations,
    missing_integrations,
    probe_endpoint,
    run_integration_name,
    viewer_integration_config,
)

URL = "https://connect.example.com"


@pytest.fixture(autouse=True)
def _no_secret_env(monkeypatch):
    monkeypatch.delenv("VIP_OAUTH_CLIENT_SECRET", raising=False)


def _client(handler) -> tuple[ConnectClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = ConnectClient(URL, api_key="k")
    headers = dict(client._client.headers)
    client._client.close()
    client._client = httpx.Client(
        base_url=f"{URL}/__api__", headers=headers, transport=httpx.MockTransport(recording)
    )
    return client, seen


class TestConfig:
    def test_defaults_declare_nothing(self):
        cfg = ConnectConfig.from_dict({})
        assert cfg.oauth_integrations == []
        assert cfg.oauth_token_exchange is None

    def test_integration_names_and_exchange_table_load(self, monkeypatch):
        monkeypatch.setenv("VIP_OAUTH_CLIENT_SECRET", "s3cret")
        cfg = config_from_raw(
            {
                "connect": {
                    "url": URL,
                    "oauth_integrations": ["Databricks", "Snowflake"],
                    "oauth_token_exchange": {
                        "client_id": "vip",
                        "authorization_uri": "https://idp.example.com/auth",
                        "token_uri": "https://idp.example.com/token",
                    },
                },
                "workbench": {"url": "https://wb.example.com", "oauth_integrations": "snowflake"},
            }
        )
        assert cfg.connect.oauth_integrations == ["Databricks", "Snowflake"]
        exchange = cfg.connect.oauth_token_exchange
        assert exchange.client_secret == "s3cret"
        assert exchange.scopes == "openid"
        assert cfg.workbench.oauth_integrations == ["snowflake"]

    def test_secret_is_never_read_from_the_toml(self):
        exchange = OAuthTokenExchangeConfig.from_dict(
            {
                "client_id": "vip",
                "client_secret": "inline",
                "authorization_uri": "https://idp.example.com/auth",
                "token_uri": "https://idp.example.com/token",
            }
        )
        assert exchange.client_secret == ""

    def test_missing_required_field_is_rejected(self):
        with pytest.raises(ValueError, match="token_uri"):
            OAuthTokenExchangeConfig.from_dict(
                {"client_id": "vip", "authorization_uri": "https://idp.example.com/auth"}
            )

    def test_repr_hides_the_secret(self):
        exchange = OAuthTokenExchangeConfig(client_id="vip", client_secret="s3cret")
        assert "s3cret" not in repr(exchange)
        assert "s3cret" not in repr(ConnectConfig(oauth_token_exchange=exchange))


class TestCapabilities:
    def _ids(self, **connect) -> list[str]:
        cfg = VIPConfig(connect=ConnectConfig(url=URL, **connect))
        return [c.id for c in declared(cfg)]

    def test_neither_declared_by_default(self):
        ids = self._ids()
        assert "connect.oauth_integrations" not in ids
        assert "connect.oauth_token_exchange" not in ids

    def test_both_declared_when_configured(self):
        ids = self._ids(
            oauth_integrations=["a"],
            oauth_token_exchange=OAuthTokenExchangeConfig(client_id="vip"),
        )
        assert {"connect.oauth_integrations", "connect.oauth_token_exchange"} <= set(ids)


class TestClient:
    def test_list_returns_the_array(self):
        client, seen = _client(lambda r: httpx.Response(200, json=[{"name": "a", "guid": "g"}]))
        assert client.list_oauth_integrations() == [{"name": "a", "guid": "g"}]
        assert seen[0].url.path == "/__api__/v1/oauth/integrations"

    @pytest.mark.parametrize("status", [402, 404])
    def test_list_raises_when_the_feature_is_unavailable(self, status):
        client, _ = _client(lambda r: httpx.Response(status, json={"error": "no"}))
        with pytest.raises(httpx.HTTPStatusError) as exc:
            client.list_oauth_integrations()
        assert exc.value.response.status_code == status

    def test_create_posts_the_custom_template(self):
        client, seen = _client(lambda r: httpx.Response(200, json={"guid": "g1"}))
        created = client.create_oauth_integration("n", {"client_id": "c"}, description="d")
        assert created == {"guid": "g1"}
        assert json.loads(seen[0].content) == {
            "name": "n",
            "description": "d",
            "template": "custom",
            "config": {"client_id": "c"},
        }

    def test_errors_carry_connects_message(self):
        client, _ = _client(lambda r: httpx.Response(400, json={"error": "bad association"}))
        with pytest.raises(httpx.HTTPStatusError, match="bad association"):
            client.set_content_oauth_integrations("c1", ["i1"])

    def test_delete_tolerates_a_missing_integration(self):
        client, _ = _client(lambda r: httpx.Response(404, json={"error": "gone"}))
        client.delete_oauth_integration("g")

    def test_delete_raises_on_a_server_error(self):
        client, _ = _client(lambda r: httpx.Response(500, json={"error": "boom"}))
        with pytest.raises(httpx.HTTPStatusError):
            client.delete_oauth_integration("g")

    def test_verify_reports_status_and_error(self):
        client, seen = _client(lambda r: httpx.Response(400, json={"error": "unsupported"}))
        assert client.verify_oauth_integration("g") == {"status": 400, "error": "unsupported"}
        assert seen[0].method == "POST"
        assert seen[0].url.path.endswith("/oauth/integrations/g/verify")

    def test_verify_success_has_no_error(self):
        client, _ = _client(lambda r: httpx.Response(200, json={}))
        assert client.verify_oauth_integration("g") == {"status": 200, "error": ""}

    def test_associations_are_replaced(self):
        client, seen = _client(lambda r: httpx.Response(204))
        client.set_content_oauth_integrations("c1", ["i1", "i2"])
        assert seen[0].method == "PUT"
        assert seen[0].url.path.endswith("/content/c1/oauth/integrations/associations")
        assert json.loads(seen[0].content) == [
            {"oauth_integration_guid": "i1"},
            {"oauth_integration_guid": "i2"},
        ]

    def test_environment_is_patched_as_name_value_pairs(self):
        client, seen = _client(lambda r: httpx.Response(200, json=["A"]))
        client.set_content_environment("c1", {"A": "1"})
        assert seen[0].method == "PATCH"
        assert json.loads(seen[0].content) == [{"name": "A", "value": "1"}]

    def test_sweep_deletes_only_stale_prefixed_integrations(self):
        deleted: list[str] = []
        old = "2020-01-01T00:00:00Z"
        fresh = datetime.now(UTC).isoformat()

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(
                    200,
                    json=[
                        {"name": "vip-test-oauth-old", "guid": "g1", "created_time": old},
                        {"name": "vip-test-oauth-live", "guid": "g2", "created_time": fresh},
                        {"name": "Databricks", "guid": "g3", "created_time": old},
                        {"name": "vip-test-oauth-nodate", "guid": "g4"},
                        {"name": None, "guid": "g5", "created_time": old},
                    ],
                )
            deleted.append(request.url.path.rsplit("/", 1)[-1])
            return httpx.Response(204)

        client, _ = _client(handler)
        assert client.cleanup_oauth_integrations("vip-test-oauth-", older_than_seconds=3600) == 1
        assert deleted == ["g1"]

    def test_sweep_never_raises(self):
        client, _ = _client(lambda r: httpx.Response(402, json={"error": "tier"}))
        assert client.cleanup_oauth_integrations("vip-test-oauth-", older_than_seconds=0) == 0


class TestHelpers:
    def test_missing_integrations(self):
        assert missing_integrations(["a", "b"], [{"name": "a"}, {"name": None}]) == ["b"]

    def test_endpoints_come_from_the_config_only_when_they_are_urls(self):
        item = {"config": {"authorization_uri": "https://i/auth", "token_uri": "not-a-url"}}
        assert endpoints_to_probe(item) == {"authorization_uri": "https://i/auth"}
        assert endpoints_to_probe({"config": None}) == {}

    def test_viewer_config_is_confidential_with_a_secret(self):
        exchange = OAuthTokenExchangeConfig(
            client_id="c", client_secret="s", authorization_uri="https://a", token_uri="https://t"
        )
        config = viewer_integration_config(exchange)
        assert config["auth_type"] == "Viewer"
        assert config["auth_mode"] == "Confidential"
        assert config["client_secret"] == "s"

    def test_viewer_config_is_public_without_a_secret(self):
        config = viewer_integration_config(OAuthTokenExchangeConfig(client_id="c"))
        assert config["auth_mode"] == "Public"
        assert "client_secret" not in config

    def test_bundle_carries_the_ca_only_when_verifying(self):
        assert "ca.pem" in build_exchange_bundle("3.12.0", ca_pem="PEM")
        assert "ca.pem" not in build_exchange_bundle("3.12.0")
        assert "ca.pem" not in build_exchange_bundle("3.12.0", ca_pem="PEM", insecure=True)

    def test_bundle_is_a_fastapi_manifest_that_compiles(self):
        files = build_exchange_bundle("3.12.0")
        manifest = json.loads(files["manifest.json"])
        assert manifest["metadata"]["appmode"] == "python-fastapi"
        assert manifest["python"]["version"] == "3.12.0"
        compile(files["app.py"], "app.py", "exec")

    def test_exchange_app_posts_a_form(self):
        app = build_exchange_bundle("3.12.0")["app.py"]
        assert "application/x-www-form-urlencoded" in app
        assert "urllib.parse.urlencode" in app

    def test_content_environment_carries_no_api_key(self):
        env = content_environment(server="https://c", integration_guid="g", insecure=True)
        assert env["VIP_INSECURE"] == "1"
        assert not any("KEY" in name for name in env)
        assert "VIP_INSECURE" not in content_environment(
            server="https://c", integration_guid="g", insecure=False
        )

    def test_exchange_app_uses_the_key_connect_provides(self):
        app = build_exchange_bundle("3.12.0")["app.py"]
        assert 'os.environ["CONNECT_API_KEY"]' in app

    def test_exchange_app_refuses_redirects(self):
        app = build_exchange_bundle("3.12.0")["app.py"]
        assert "_NoRedirect" in app
        assert "return None" in app

    def test_content_name_follows_the_integration(self):
        assert content_name("vip-x", "abcdef12-3456") == "vip-x-abcdef12"
        assert content_name("vip-x", "11111111-1") != content_name("vip-x", "22222222-2")

    def test_auth_type_is_read_from_the_record_or_its_config(self):
        assert integration_auth_type({"auth_type": "Service Account"}) == "Service Account"
        assert integration_auth_type({"config": {"auth_type": "Viewer"}}) == "Viewer"
        assert (
            integration_auth_type({"auth_type": "Viewer", "config": {"auth_type": "x"}}) == "Viewer"
        )
        assert integration_auth_type({"config": None}) is None

    def test_run_names_are_unique_and_prefixed(self):
        a, b = run_integration_name(), run_integration_name()
        assert a != b
        assert a.startswith("vip-test-oauth-viewer-exchange-")

    def test_vip_prefixed_names_match_run_specific_ones_only(self):
        items = [{"name": "vip-test-oauth-viewer-exchange-ab12"}, {"name": "Databricks-2"}]
        assert missing_integrations(["vip-test-oauth-viewer-exchange"], items) == []
        assert missing_integrations(["Databricks"], items) == ["Databricks"]
        assert matching_integrations(["vip-test-oauth-viewer-exchange"], items) == items[:1]

    @pytest.mark.parametrize(
        ("status", "ok"),
        [(200, True), (302, True), (400, True), (401, True), (404, False), (503, False)],
    )
    def test_probe_judges_the_status(self, monkeypatch, status, ok):
        monkeypatch.setattr(
            httpx,
            "request",
            lambda *a, **kw: httpx.Response(status, request=httpx.Request("GET", a[1])),
        )
        assert probe_endpoint("token_uri", "https://idp/token", verify=True)["ok"] is ok

    def test_probe_uses_post_for_the_token_endpoint(self, monkeypatch):
        methods: list[str] = []

        def fake(method, url, **kw):
            methods.append(method)
            return httpx.Response(400, request=httpx.Request(method, url))

        monkeypatch.setattr(httpx, "request", fake)
        probe_endpoint("token_uri", "https://idp/token", verify=True)
        probe_endpoint("authorization_uri", "https://idp/auth", verify=True)
        assert methods == ["POST", "GET"]

    def test_probe_reports_a_transport_error(self, monkeypatch):
        def boom(*a, **kw):
            raise httpx.ConnectError("refused")

        monkeypatch.setattr(httpx, "request", boom)
        result = probe_endpoint("token_uri", "https://idp/token", verify=True)
        assert result["ok"] is False
        assert "refused" in result["error"]
