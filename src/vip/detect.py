"""Detect the running Connect and Package Manager versions at session start.

``min_version`` gating needs each product's version. A version declared in
vip.toml (or via ``--connect-version``) always wins; when none is declared,
VIP asks the server, so version-gated tests run instead of skipping as
"version unknown". Detection is best-effort: any failure leaves the version
unknown, and gating falls back to its skip-and-warn path.

Workbench is not detected here: it has no version API, and its version is only
readable from the authenticated homepage footer (see ``workbench/test_version.py``).
"""

from __future__ import annotations

import warnings
from collections.abc import Callable, Iterable
from typing import Any

import httpx

from vip.auth import resolve_url_scheme
from vip.client_auth import build_client_auth
from vip.clients.connect import ConnectClient
from vip.clients.packagemanager import PackageManagerClient
from vip.config import VIPConfig
from vip.errors import VipError


def _version_field(payload: Any) -> str | None:
    """Return the ``version`` string from a server payload, or None when absent.

    Raises ValueError for a payload that is not an object or a version that is
    not a string, so a malformed response takes the same warn-and-fall-back
    path as an unreachable server.
    """
    if not isinstance(payload, dict):
        raise ValueError(f"expected a JSON object, got {type(payload).__name__}")
    version = payload.get("version")
    if version is None or version == "":
        return None
    if not isinstance(version, str):
        raise ValueError(f"version is {type(version).__name__}, not a string")
    return version


def _connect_version(cfg: VIPConfig, cookies: Any) -> str | None:
    if not cfg.connect.api_key and not (cfg.auth.idp or "").strip():
        # server_settings omits the version for anonymous callers.
        return None
    url = resolve_url_scheme(
        cfg.connect, insecure=cfg.insecure, ca_bundle=cfg.ca_bundle, proxy=cfg.proxy
    )
    auth = build_client_auth(cfg, "connect", url)
    if auth is None and not cfg.connect.api_key:
        return None
    client = ConnectClient(
        url,
        api_key=cfg.connect.api_key,
        insecure=cfg.insecure,
        ca_bundle=cfg.ca_bundle,
        auth=auth,
        cookies=cookies,
        proxy=cfg.proxy,
    )
    try:
        return _version_field(client.server_settings())
    finally:
        client.close()


def _package_manager_version(cfg: VIPConfig) -> str | None:
    pm = cfg.package_manager
    url = resolve_url_scheme(pm, insecure=cfg.insecure, ca_bundle=cfg.ca_bundle, proxy=cfg.proxy)
    client = PackageManagerClient(
        url,
        token=pm.token,
        insecure=cfg.insecure,
        ca_bundle=cfg.ca_bundle,
        auth=build_client_auth(cfg, "package_manager", url),
        proxy=cfg.proxy,
    )
    try:
        return _version_field(client.status())
    finally:
        client.close()


def detect_versions(
    cfg: VIPConfig, *, cookies: Any = None, products: Iterable[str] | None = None
) -> dict[str, str]:
    """Return ``{product: version}`` for each configured product with no declared version.

    *cookies* are the interactive-auth gateway cookies, for a Connect behind an
    OIDC forward-auth proxy. *products* limits the probes to those names. A
    product whose detection fails is left out and a warning names the cause.
    """
    probes: dict[str, Callable[[], str | None]] = {
        "connect": lambda: _connect_version(cfg, cookies),
        "package_manager": lambda: _package_manager_version(cfg),
    }
    found: dict[str, str] = {}
    for product, probe in probes.items():
        if products is not None and product not in products:
            continue
        pc = cfg.product_config(product)
        if not pc.is_configured or pc.version:
            continue
        try:
            version = probe()
        except (VipError, httpx.HTTPError, ValueError, OSError) as exc:
            # OSError covers TLS setup, e.g. ssl.SSLError from a malformed CA bundle.
            warnings.warn(
                f"VIP: could not detect the {product} version ({exc}); "
                f"set {product}.version in vip.toml to gate version-specific tests.",
                stacklevel=1,
            )
            continue
        if version:
            found[product] = version
    return found


def apply_versions(cfg: VIPConfig, versions: dict[str, str]) -> None:
    """Record detected *versions* on *cfg* without touching declared ones."""
    for product, version in versions.items():
        cfg.product_config(product).detected_version = version
