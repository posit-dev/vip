"""Selftests for ConnectClient.fetch_content redirect handling.

These tests verify that relative Location headers are resolved against the
current response URL before the same-origin check and the follow-up GET,
preventing ``httpcore.UnsupportedProtocol`` when Connect returns paths like
``/content/{guid}/notebook.html``.

No real network connections are made: ``httpx.get`` is monkeypatched to
return pre-baked ``httpx.Response`` objects.
"""

from __future__ import annotations

import subprocess

import httpx
import pytest

from vip.clients.connect import ConnectClient

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_real_cert(path) -> None:
    """Write a real (but self-signed) PEM certificate to *path*.

    BaseClient now passes ``verify=ca_bundle`` to ``HTTPTransport``, which
    validates the file at construction time.  A fake text file is rejected
    with NO_CERTIFICATE_OR_CRL_FOUND; we need a real cert in the bundle.
    """
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(path.with_suffix(".key")),
            "-out",
            str(path),
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=test-ca",
        ],
        check=True,
        capture_output=True,
    )


def _make_response(
    status_code: int,
    *,
    url: str,
    location: str | None = None,
    body: bytes = b"",
) -> httpx.Response:
    """Build a minimal httpx.Response suitable for testing."""
    headers: dict[str, str] = {}
    if location is not None:
        headers["location"] = location
    return httpx.Response(
        status_code=status_code,
        headers=headers,
        content=body,
        request=httpx.Request("GET", url),
    )


def test_fetch_content_follows_relative_redirect(monkeypatch):
    """A relative Location like /content/abc/notebook.html is resolved and
    followed without raising UnsupportedProtocol.
    """
    base_url = "https://connect.example.com"
    initial_url = f"{base_url}/content/abc/"
    resolved_url = f"{base_url}/content/abc/notebook.html"
    expected_body = b"<html>notebook</html>"

    responses = {
        initial_url: _make_response(
            302,
            url=initial_url,
            location="/content/abc/notebook.html",
        ),
        resolved_url: _make_response(
            200,
            url=resolved_url,
            body=expected_body,
        ),
    }

    def fake_get(url, **kwargs):
        return responses[url]

    monkeypatch.setattr(httpx, "get", fake_get)

    client = ConnectClient(base_url=base_url, api_key="dummy-key")
    resp = client.fetch_content(initial_url)

    assert resp.status_code == 200
    assert resp.content == expected_body


def test_fetch_content_blocks_cross_origin_redirect(monkeypatch):
    """A redirect to a different hostname must not be followed (API key leak
    prevention).  The function should return the redirect response itself.
    """
    base_url = "https://connect.example.com"
    initial_url = f"{base_url}/content/abc/"

    redirect_resp = _make_response(
        302,
        url=initial_url,
        location="https://cdn.external.com/content/abc/notebook.html",
    )

    call_count = {"n": 0}

    def fake_get(url, **kwargs):
        call_count["n"] += 1
        # Only the first call (for initial_url) should ever happen.
        return redirect_resp

    monkeypatch.setattr(httpx, "get", fake_get)

    client = ConnectClient(base_url=base_url, api_key="dummy-key")
    resp = client.fetch_content(initial_url)

    # The redirect was not followed — the 302 is returned as-is.
    assert resp.status_code == 302
    # Only one GET was made (no follow-up to the external host).
    assert call_count["n"] == 1


def test_fetch_content_blocks_scheme_downgrade(monkeypatch):
    """A redirect from https to http on the same host must not be followed."""
    base_url = "https://connect.example.com"
    initial_url = f"{base_url}/content/abc/"

    redirect_resp = _make_response(
        302,
        url=initial_url,
        location="http://connect.example.com/content/abc/notebook.html",
    )

    call_count = {"n": 0}

    def fake_get(url, **kwargs):
        call_count["n"] += 1
        return redirect_resp

    monkeypatch.setattr(httpx, "get", fake_get)

    client = ConnectClient(base_url=base_url, api_key="dummy-key")
    resp = client.fetch_content(initial_url)

    assert resp.status_code == 302
    assert call_count["n"] == 1


def test_fetch_content_blocks_port_change(monkeypatch):
    """A redirect to a different port on the same host must not be followed."""
    base_url = "https://connect.example.com"
    initial_url = f"{base_url}/content/abc/"

    redirect_resp = _make_response(
        302,
        url=initial_url,
        location="https://connect.example.com:8443/content/abc/notebook.html",
    )

    call_count = {"n": 0}

    def fake_get(url, **kwargs):
        call_count["n"] += 1
        return redirect_resp

    monkeypatch.setattr(httpx, "get", fake_get)

    client = ConnectClient(base_url=base_url, api_key="dummy-key")
    resp = client.fetch_content(initial_url)

    assert resp.status_code == 302
    assert call_count["n"] == 1


def test_fetch_content_blocks_non_http_scheme(monkeypatch):
    """A redirect to a non-http(s) scheme must not be followed and must not raise."""
    base_url = "https://connect.example.com"
    initial_url = f"{base_url}/content/abc/"

    redirect_resp = _make_response(
        302,
        url=initial_url,
        location="file:///etc/passwd",
    )

    call_count = {"n": 0}

    def fake_get(url, **kwargs):
        call_count["n"] += 1
        return redirect_resp

    monkeypatch.setattr(httpx, "get", fake_get)

    client = ConnectClient(base_url=base_url, api_key="dummy-key")
    resp = client.fetch_content(initial_url)

    assert resp.status_code == 302
    assert call_count["n"] == 1


def test_fetch_content_allows_explicit_default_port(monkeypatch):
    """A redirect to the same origin with an explicit default port (443) is followed."""
    base_url = "https://connect.example.com"
    initial_url = f"{base_url}/content/abc/"
    resolved_url = "https://connect.example.com:443/content/abc/notebook.html"
    expected_body = b"<html>notebook</html>"

    responses = {
        initial_url: _make_response(
            302,
            url=initial_url,
            location="https://connect.example.com:443/content/abc/notebook.html",
        ),
        resolved_url: _make_response(
            200,
            url=resolved_url,
            body=expected_body,
        ),
    }

    def fake_get(url, **kwargs):
        return responses[url]

    monkeypatch.setattr(httpx, "get", fake_get)

    client = ConnectClient(base_url=base_url, api_key="dummy-key")
    resp = client.fetch_content(initial_url)

    assert resp.status_code == 200
    assert resp.content == expected_body


# ---------------------------------------------------------------------------
# TLS configuration round-trip tests
# ---------------------------------------------------------------------------


def test_connect_client_verify_false_when_insecure(monkeypatch):
    """ConnectClient with insecure=True passes verify=False to httpx.get."""
    base_url = "https://connect.example.com"
    initial_url = f"{base_url}/content/abc/"
    captured: list[dict] = []

    def fake_get(url, **kwargs):
        captured.append(kwargs)
        return _make_response(200, url=url, body=b"ok")

    monkeypatch.setattr(httpx, "get", fake_get)

    client = ConnectClient(base_url=base_url, api_key="key", insecure=True)
    client.fetch_content(initial_url)

    assert captured, "httpx.get was not called"
    assert captured[0].get("verify") is False
    assert captured[0].get("trust_env") is False


def test_connect_client_verify_ca_bundle(monkeypatch, tmp_path):
    """ConnectClient with ca_bundle set passes verify=<path> to httpx.get."""
    base_url = "https://connect.example.com"
    initial_url = f"{base_url}/content/abc/"
    bundle = tmp_path / "ca.pem"
    # Use a real self-signed cert: BaseClient now passes verify to HTTPTransport,
    # which validates the file at construction time.
    _make_real_cert(bundle)
    captured: list[dict] = []

    def fake_get(url, **kwargs):
        captured.append(kwargs)
        return _make_response(200, url=url, body=b"ok")

    monkeypatch.setattr(httpx, "get", fake_get)

    client = ConnectClient(base_url=base_url, api_key="key", ca_bundle=bundle)
    client.fetch_content(initial_url)

    assert captured, "httpx.get was not called"
    assert captured[0].get("verify") == str(bundle)
    assert captured[0].get("trust_env") is False


def test_connect_client_verify_true_by_default(monkeypatch):
    """ConnectClient without TLS flags: fetch_content pins trust_env=False (so the
    resolved proxy is authoritative) but passes an env-CA-aware SSLContext as
    verify, so SSL_CERT_FILE/SSL_CERT_DIR are still honored rather than dropped.
    """
    import ssl

    base_url = "https://connect.example.com"
    initial_url = f"{base_url}/content/abc/"
    captured: list[dict] = []

    def fake_get(url, **kwargs):
        captured.append(kwargs)
        return _make_response(200, url=url, body=b"ok")

    monkeypatch.setattr(httpx, "get", fake_get)

    client = ConnectClient(base_url=base_url, api_key="key")
    client.fetch_content(initial_url)

    assert captured, "httpx.get was not called"
    # verify is no longer the bare True — it is an SSLContext that folds in the
    # environment's CA overrides (so trust_env=False does not lose them).
    assert isinstance(captured[0].get("verify"), ssl.SSLContext)
    assert captured[0].get("trust_env") is False


# ---------------------------------------------------------------------------
# send_test_email
# ---------------------------------------------------------------------------


def _client_with_mock_transport(handler) -> ConnectClient:
    cc = ConnectClient("https://connect.example.com", api_key="k")
    cc._client.close()
    cc._client = httpx.Client(
        base_url="https://connect.example.com/__api__",
        transport=httpx.MockTransport(handler),
    )
    return cc


def test_send_test_email_gets_server_settings_mail_test():
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        # Connect answers an empty 200 (text/plain) on success.
        return httpx.Response(200, headers={"Content-Type": "text/plain; charset=utf-8"})

    _client_with_mock_transport(handler).send_test_email()

    assert seen == [("GET", "/__api__/server_settings/mail/test")]


def test_send_test_email_raises_on_connect_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400, json={"code": 0, "error": "Unable to test send email", "payload": None}
        )

    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        _client_with_mock_transport(handler).send_test_email()
    assert excinfo.value.response.status_code == 400


# ---------------------------------------------------------------------------
# variants and schedules
# ---------------------------------------------------------------------------


def test_list_variants_and_renderings_return_the_json_lists():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json=[{"id": 7, "is_default": True}])

    cc = _client_with_mock_transport(handler)

    assert cc.list_variants("guid-1") == [{"id": 7, "is_default": True}]
    assert cc.list_renderings(7) == [{"id": 7, "is_default": True}]
    assert seen == ["/__api__/applications/guid-1/variants", "/__api__/variants/7/renderings"]


def test_create_schedule_posts_a_utc_minute_schedule():
    import json
    from datetime import datetime, timedelta, timezone

    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert (request.method, request.url.path) == ("POST", "/__api__/schedules")
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"id": 3})

    start = datetime(2026, 12, 21, 9, 30, 15, tzinfo=timezone(timedelta(hours=2)))
    result = _client_with_mock_transport(handler).create_schedule(
        "12", "34", every_minutes=1, start_time=start
    )

    assert result == {"id": 3}
    assert bodies == [
        {
            "app_id": 12,
            "variant_id": 34,
            "type": "minute",
            "schedule": '{"N": 1}',
            "timezone": "UTC",
            "start_time": "2026-12-21T07:30:15Z",
            "activate": True,
            "email": False,
        }
    ]


def test_create_schedule_raises_on_forbidden():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"code": 0, "error": "no", "payload": None})

    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        _client_with_mock_transport(handler).create_schedule(1, 2)
    assert excinfo.value.response.status_code == 403


def test_delete_schedule_sends_delete():
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(204)

    _client_with_mock_transport(handler).delete_schedule(3)

    assert seen == [("DELETE", "/__api__/schedules/3")]


def _conflict_handler(tags_response: httpx.Response, seen: list[tuple[str, str]]):
    state = {"posts": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        path = request.url.path
        if request.method == "POST" and path == "/__api__/v1/content":
            state["posts"] += 1
            if state["posts"] == 1:
                return httpx.Response(409, json={"code": 0, "error": "name taken"})
            return httpx.Response(200, json={"guid": "new-guid", "name": "vip-x"})
        if request.method == "GET" and path == "/__api__/v1/content":
            return httpx.Response(200, json=[{"guid": "old-guid", "name": "vip-x"}])
        if request.method == "GET" and path == "/__api__/v1/content/old-guid/tags":
            return tags_response
        if request.method == "DELETE":
            return httpx.Response(204)
        if path == "/__api__/v1/tags":
            return httpx.Response(200, json=[{"id": "7", "name": "_vip_test"}])
        return httpx.Response(200, json={})

    return handler


def test_create_content_replaces_a_conflicting_item_that_vip_tagged():
    seen: list[tuple[str, str]] = []
    tags = httpx.Response(200, json=[{"id": "7", "name": "_vip_test"}])
    content = _client_with_mock_transport(_conflict_handler(tags, seen)).create_content("vip-x")

    assert content["guid"] == "new-guid"
    assert ("DELETE", "/__api__/v1/content/old-guid") in seen


@pytest.mark.parametrize(
    "tags",
    [
        httpx.Response(200, json=[{"id": "9", "name": "finance"}]),
        httpx.Response(200, json=[]),
        httpx.Response(500, json={"error": "boom"}),
    ],
    ids=["other-tag", "no-tags", "tag-lookup-fails"],
)
def test_create_content_never_deletes_a_conflicting_item_without_the_vip_tag(tags):
    from vip.clients.connect import ContentNameConflictError

    seen: list[tuple[str, str]] = []
    client = _client_with_mock_transport(_conflict_handler(tags, seen))

    with pytest.raises(ContentNameConflictError, match="not tagged"):
        client.create_content("vip-x")
    assert not [call for call in seen if call[0] == "DELETE"]
