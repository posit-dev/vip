"""Helpers for the Connect OAuth integration scenarios.

Kept apart from the step files so a selftest can import them.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx

from vip.config import OAuthTokenExchangeConfig
from vip.proxy import ProxyConfig, build_proxy_map, proxy_for_url, verify_with_env_ca

# Integrations VIP registers carry this prefix so a sweep never touches one an operator owns.
INTEGRATION_NAME_PREFIX = "vip-test-oauth-"
# An integration this old was left by a run that died; a younger one may belong to a live run.
STALE_INTEGRATION_SECONDS = 6 * 3600


def run_integration_name(kind: str = "viewer-exchange") -> str:
    """A name for one of this run's integrations, so two runs on one server never share one."""
    return f"{INTEGRATION_NAME_PREFIX}{kind}-{uuid.uuid4().hex[:8]}"


def connect_api_integration_config() -> dict[str, Any]:
    """Config of the Connect API integration that lets the content call the exchange.

    Publisher is the lowest role that holds the credential-exchange permission.
    """
    return {"max_role": "Publisher"}


# Config keys on an integration that hold an endpoint worth probing.
_ENDPOINT_KEYS = ("authorization_uri", "token_uri")

SERVICE_ACCOUNT = "Service Account"

# The content item that asks Connect for the viewer's access token. It reads only the
# standard library, so the deploy needs no package beyond the web framework. It reports
# whether a token came back, never the token itself.
_EXCHANGE_APP = """\
import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_CA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ca.pem")


def _ssl_context():
    if os.environ.get("VIP_INSECURE") == "1":
        return ssl._create_unverified_context()
    context = ssl.create_default_context()
    if os.path.exists(_CA_FILE):
        context.load_verify_locations(cafile=_CA_FILE)
        # Python 3.13 rejects a CA certificate without a keyUsage extension, which private
        # test CAs often lack. Trust the CA VIP was given rather than its extensions.
        context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


def _exchange(server, token_type, session_token, audience, key=None):
    body = urllib.parse.urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
            "subject_token_type": "urn:posit:connect:user-session-token",
            "subject_token": session_token,
            "requested_token_type": token_type,
            "audience": audience,
        }
    ).encode()
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if key:
        headers["Authorization"] = "Key " + key
    request = urllib.request.Request(
        server.rstrip("/") + "/__api__/v1/oauth/integrations/credentials",
        data=body,
        method="POST",
        headers=headers,
    )
    opener = urllib.request.build_opener(
        _NoRedirect, urllib.request.HTTPSHandler(context=_ssl_context())
    )
    with opener.open(request, timeout=30) as resp:
        return json.load(resp)


@app.get("/")
def exchange(request: Request):
    session_token = request.headers.get("posit-connect-user-session-token")
    if not session_token:
        return JSONResponse({"error": "no user session token header"}, status_code=400)
    server = os.environ.get("CONNECT_SERVER") or os.environ["VIP_CONNECT_SERVER"]
    try:
        # The exchange must be made by the content owner. Connect's own API integration
        # hands the content a short-lived key that acts as the viewer, bound to this process.
        owner = _exchange(
            server,
            "urn:posit:connect:api-key",
            session_token,
            os.environ["VIP_CONNECT_API_INTEGRATION_GUID"],
        )
        payload = _exchange(
            server,
            "urn:ietf:params:oauth:token-type:access_token",
            session_token,
            os.environ["VIP_OAUTH_INTEGRATION_GUID"],
            key=owner["access_token"],
        )
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        return JSONResponse(
            {"error": f"credential exchange returned HTTP {exc.code}", "detail": detail},
            status_code=502,
        )
    except Exception as exc:
        return JSONResponse({"error": f"credential exchange failed: {exc}"}, status_code=502)
    return {
        "has_access_token": bool(payload.get("access_token")),
        "token_type": payload.get("token_type"),
        "issued_token_type": payload.get("issued_token_type"),
    }
"""


def viewer_integration_config(exchange: OAuthTokenExchangeConfig) -> dict[str, Any]:
    """The ``config`` of the custom Viewer integration VIP registers for the exchange."""
    config: dict[str, Any] = {
        "auth_type": "Viewer",
        "auth_mode": "Confidential" if exchange.client_secret else "Public",
        "client_id": exchange.client_id,
        "authorization_uri": exchange.authorization_uri,
        "token_uri": exchange.token_uri,
        "scopes": exchange.scopes,
    }
    if exchange.client_secret:
        config["client_secret"] = exchange.client_secret
    return config


def build_exchange_bundle(
    python_version: str, *, ca_pem: str | None = None, insecure: bool = False
) -> dict[str, str]:
    """Return the exchange content item as ``{filename: content}``.

    *ca_pem* is added as ``ca.pem`` so the content can trust a private CA when it calls
    back to Connect; the Python that Connect runs may not read the system trust store.
    *insecure* is carried to the content as ``VIP_INSECURE`` through its environment,
    not through the bundle, see :func:`content_environment`.
    """
    files = {
        "app.py": _EXCHANGE_APP,
        # opentelemetry-api 1.46.0 breaks fastapi's telemetry middleware; same cap as
        # the FastAPI deploy scenario.
        "requirements.txt": "fastapi\nuvicorn\nopentelemetry-api<1.46\n",
        "manifest.json": json.dumps(
            {
                "version": 1,
                "metadata": {"appmode": "python-fastapi", "entrypoint": "app"},
                "python": {
                    "version": python_version,
                    "package_manager": {
                        "name": "pip",
                        "version": "24.0",
                        "package_file": "requirements.txt",
                    },
                },
            }
        ),
    }
    if ca_pem is not None and not insecure:
        files["ca.pem"] = ca_pem
    return files


def content_environment(
    *, server: str, integration_guid: str, connect_api_integration_guid: str, insecure: bool
) -> dict[str, str]:
    """Environment variables the exchange content needs.

    ``VIP_CONNECT_SERVER`` is used only when Connect does not set ``CONNECT_SERVER``
    itself.
    """
    env = {
        "VIP_CONNECT_SERVER": server,
        "VIP_OAUTH_INTEGRATION_GUID": integration_guid,
        "VIP_CONNECT_API_INTEGRATION_GUID": connect_api_integration_guid,
    }
    if insecure:
        env["VIP_INSECURE"] = "1"
    return env


def missing_integrations(expected: list[str], integrations: list[dict[str, Any]]) -> list[str]:
    """Names in *expected* that no integration on the server carries.

    A name under VIP's own prefix also matches the run-specific names VIP registers
    (``<name>-<suffix>``); any other name must match exactly.
    """
    present = [str(item["name"]) for item in integrations if item.get("name")]
    return [name for name in expected if not any(_satisfies(p, [name]) for p in present)]


def matching_integrations(
    expected: list[str], integrations: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The integrations that satisfy a name in *expected* (same rule as missing_integrations)."""
    return [item for item in integrations if _satisfies(item.get("name"), expected)]


def _satisfies(name: Any, expected: list[str]) -> bool:
    if not name:
        return False
    return any(
        name == want or (want.startswith(INTEGRATION_NAME_PREFIX) and name.startswith(want + "-"))
        for want in expected
    )


def endpoints_to_probe(integration: dict[str, Any]) -> dict[str, str]:
    """The authorization and token endpoints an integration's config names, if any."""
    config = integration.get("config") or {}
    return {
        key: config[key]
        for key in _ENDPOINT_KEYS
        if isinstance(config.get(key), str) and config[key].startswith(("http://", "https://"))
    }


def probe_endpoint(
    key: str, url: str, *, verify: bool | str, proxy: ProxyConfig | None = None
) -> dict[str, Any]:
    """Check that an OAuth endpoint answers.

    The authorization endpoint is fetched with GET and the token endpoint is sent an empty
    POST, which a working server rejects with a 4xx. A transport error, a 404 or a 5xx
    means the endpoint is not serving OAuth.
    """
    method = "POST" if key == "token_uri" else "GET"
    result: dict[str, Any] = {"endpoint": key, "url": url, "ok": False, "status": None}
    try:
        resp = httpx.request(
            method,
            url,
            timeout=15,
            follow_redirects=False,
            verify=verify_with_env_ca(verify),
            proxy=proxy_for_url(url, build_proxy_map(proxy)),
            trust_env=False,
        )
    except httpx.HTTPError as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result
    result["status"] = resp.status_code
    result["ok"] = resp.status_code < 500 and resp.status_code != 404
    if not result["ok"]:
        result["error"] = f"HTTP {resp.status_code}"
    return result
