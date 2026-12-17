"""Collection: product deselection, auth-mode filtering, xdist grouping, and
``min_version`` skips.
"""

from __future__ import annotations

import warnings
from pathlib import Path

import pytest

from vip.capabilities import capability_for_marker
from vip.config import VIPConfig
from vip.detect import apply_versions, detect_versions
from vip.plugin.results import (
    _PRODUCT_MARKERS,
    _REQUIRES_MARKERS,
    _scenario_given_steps,
    _stash_scenario_metadata,
)
from vip.stash import (
    _auth_session_key,
    _selected_capabilities_key,
    _version_na_key,
    _vip_config_key,
)
from vip.version import ProductVersion


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(
    config: pytest.Config,
    items: list[pytest.Item],
) -> None:
    """Deselect tests whose product is not configured, skip tests whose
    version requirement is not met, and ensure prerequisites run first.

    ``tryfirst`` so the ``xdist_group`` markers exist before pytest-xdist's own collection
    hook reads them on each worker; after it, ``--dist loadgroup`` never sees a group.
    """
    vip_cfg: VIPConfig = config.stash[_vip_config_key]
    no_auth = config.getoption("--no-auth", default=False)
    api_auth = config.getoption("--api-auth", default=False)

    # Sort so prerequisites run before everything else, and assign xdist
    # groups so that each product's tests land on a dedicated worker.
    # Tests for unconfigured products are deselected (excluded entirely)
    # rather than skipped, so they don't appear in the report.
    prerequisites: list[pytest.Item] = []
    rest: list[pytest.Item] = []
    deselected: list[pytest.Item] = []
    warn_guards = _warns_on_this_process(config)
    warned: set[tuple[str, str]] = set()
    for item in items:
        if warn_guards:
            _warn_untagged_product_guard(item, warned)
        if _should_deselect_for_product(item, vip_cfg):
            deselected.append(item)
            continue
        if no_auth and _requires_auth(item):
            deselected.append(item)
            continue
        if api_auth and _requires_auth(item) and not _is_api_auth_only(item):
            deselected.append(item)
            continue
        _assign_xdist_group(item)
        _stash_scenario_metadata(item)
        if item.get_closest_marker("prerequisites"):
            prerequisites.append(item)
        else:
            rest.append(item)
    items[:] = prerequisites + rest
    if deselected:
        config.hook.pytest_deselected(items=deselected)


# Directories whose tests get a dedicated xdist worker.
_PRODUCT_DIRS = {"connect", "workbench", "package_manager"}


def _assign_xdist_group(item: pytest.Item) -> None:
    """Assign an ``xdist_group`` marker so each product runs on its own worker.

    Respects any existing ``xdist_group`` marker (set via conftest.py
    ``pytestmark`` or per-test decorators).  Otherwise, tests under a
    ``connect/``, ``workbench/``, or ``package_manager/`` directory are grouped
    by directory name.  Everything else (prerequisites, cross_product,
    security, extensions) stays ungrouped, so ``--dist loadgroup`` spreads it
    across workers.
    """
    if item.get_closest_marker("xdist_group") is not None:
        return
    fspath = getattr(item, "path", None) or Path()
    dir_name = fspath.parent.name
    if dir_name in _PRODUCT_DIRS:
        item.add_marker(pytest.mark.xdist_group(dir_name))


# Every marker that names a product *item* needs: ``@connect`` and ``@requires_connect`` alike.
_ALL_PRODUCT_MARKERS = {**_PRODUCT_MARKERS, **_REQUIRES_MARKERS}


def _required_products(item: pytest.Item) -> set[str]:
    """Return the config keys of every product *item* needs, from its product
    markers (``@connect``) and its ``@requires_*`` tags.
    """
    return {
        key
        for name, key in _ALL_PRODUCT_MARKERS.items()
        if item.get_closest_marker(name) is not None
    }


def _should_deselect_for_product(item: pytest.Item, cfg: VIPConfig) -> bool:
    """Return True if *item* should be deselected because its product is not configured."""
    return any(not cfg.product_config(key).is_configured for key in _required_products(item))


# Given-step prefix → product config key.
_GIVEN_PRODUCT_PREFIXES = {
    "Connect is configured": "connect",
    "Workbench is configured": "workbench",
    "Package Manager is configured": "package_manager",
}


def _given_products(item: pytest.Item) -> set[str]:
    """Return the config keys named by *item*'s product Given steps, Background steps included."""
    return {
        key
        for text in _scenario_given_steps(item)
        for prefix, key in _GIVEN_PRODUCT_PREFIXES.items()
        if text.startswith(prefix)
    }


def _warns_on_this_process(config: pytest.Config) -> bool:
    """Return False on every xdist worker but ``gw0``, since each worker collects every item."""
    workerinput = getattr(config, "workerinput", None)
    return workerinput is None or workerinput.get("workerid") == "gw0"


def _warn_untagged_product_guard(item: pytest.Item, warned: set[tuple[str, str]]) -> None:
    """Warn once per scenario when a product Given step has no matching product marker or
    ``@requires_*`` tag.

    Only tags deselect, so such a scenario runs even when the product isn't configured, and a
    custom guard step that doesn't skip then fails against a ``None`` client. *warned* holds the
    (scenario, tags) pairs already reported, so an outline's rows share one warning.
    """
    missing = _given_products(item) - _required_products(item)
    if not missing:
        return
    scenario_id = item.nodeid.split("[", 1)[0]
    tags = ", ".join(f"@requires_{key}" for key in sorted(missing))
    if (scenario_id, tags) in warned:
        return
    warned.add((scenario_id, tags))
    where = (
        "the scenario, or to the Examples block holding those rows"
        if getattr(item, "callspec", None) is not None
        else "the scenario"
    )
    warnings.warn(
        f"VIP: {scenario_id} has a product Given step but no {tags} tag, so it is not "
        f"deselected when that product is not configured. Add the tag to {where}.",
        stacklevel=1,
    )


# Products that require username/password credentials.
_AUTH_PRODUCTS = {"connect", "workbench"}


def _requires_auth(item: pytest.Item) -> bool:
    """Return True if *item* requires credentials: a login or an API key.

    Product markers and ``@api_auth`` count. ``@requires_*`` tags do not: they
    mean "this product is configured", which credential-free checks such as TLS
    probes also need. ``@api_auth`` counts because an API key is a credential
    too, so ``--no-auth`` drops a ``@requires_connect @api_auth`` scenario.
    """
    if item.get_closest_marker("api_auth") is not None:
        return True
    return any(item.get_closest_marker(name) is not None for name in _AUTH_PRODUCTS)


def _is_api_auth_only(item: pytest.Item) -> bool:
    """Return True if *item* is marked as requiring only API-key authentication."""
    return item.get_closest_marker("api_auth") is not None


def pytest_collection_finish(session: pytest.Session) -> None:
    """Apply ``min_version`` skips to the final selection.

    This runs after every deselection (product, auth mode, ``-k``, ``-m`` and
    ``--categories``), so version detection only asks about tests that will
    actually run.
    """
    vip_cfg: VIPConfig = session.config.stash[_vip_config_key]
    _record_selected_capabilities(session.config, session.items)
    _detect_gated_versions(session.config, session.items, vip_cfg)
    for item in session.items:
        _maybe_skip_for_version(item, vip_cfg)


def _record_selected_capabilities(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Stash the capability ids the final selection has a tagged scenario for."""
    selected = {
        cap_id
        for item in items
        for marker in item.iter_markers()
        if (cap_id := capability_for_marker(marker.name)) is not None
    }
    config.stash[_selected_capabilities_key] = selected
    workeroutput = getattr(config, "workeroutput", None)
    if workeroutput is not None:
        workeroutput["vip_selected_capabilities"] = sorted(selected)


def _min_version_product(item: pytest.Item) -> tuple[str | None, str | None]:
    """Return the ``(product, version)`` of *item*'s ``min_version`` marker, if any."""
    marker = item.get_closest_marker("min_version")
    if marker is None:
        return None, None
    product = marker.kwargs.get("product") or (marker.args[0] if marker.args else None)
    version = marker.kwargs.get("version") or (marker.args[1] if len(marker.args) > 1 else None)
    return product, version


def _detect_gated_versions(config: pytest.Config, items: list[pytest.Item], cfg: VIPConfig) -> None:
    """Ask the server for each product version a collected ``min_version`` gate needs.

    Only products that some item gates on, that are configured, and that have no
    declared version are probed, so a run without version-gated tests makes no
    extra requests. Under xdist this runs once per worker, which is where
    collection happens.
    """
    needed = {
        product
        for product, _ in map(_min_version_product, items)
        if product in ("connect", "package_manager")
        and cfg.product_config(product).is_configured
        and not cfg.product_config(product).effective_version
    }
    # A --collect-only dry run (CI collects against vip.toml.example) must never dial out.
    if not needed or config.option.collectonly:
        return
    session = config.stash.get(_auth_session_key, None)
    cookies = session.load_cookies() if session is not None else None
    found = detect_versions(cfg, cookies=cookies, products=needed)
    apply_versions(cfg, found)
    # Under xdist the controller writes results.json from its own config, so a
    # worker hands its detected versions back through workeroutput.
    workeroutput = getattr(config, "workeroutput", None)
    if workeroutput is not None:
        workeroutput["vip_detected_versions"] = found


def _maybe_skip_for_version(item: pytest.Item, cfg: VIPConfig) -> None:
    """Skip *item* when its ``min_version`` marker requirement is not met.

    When the deployed or required version cannot be parsed as a
    ``ProductVersion`` (including the "version unknown" case, ``pc.version
    is None``), the test is skipped and flagged as N/A-by-version rather
    than run optimistically or skipped indistinguishably from an ordinary
    skip. This surfaces version-detection gaps in the report instead of
    hiding them behind a possibly-spurious pass or a generic "skipped".
    """
    product, version = _min_version_product(item)
    if not product or not version:
        return

    try:
        pc = cfg.product_config(product)
    except ValueError:
        return

    deployed_raw = pc.effective_version
    if deployed_raw is None:
        _skip_version_unknown(item, product, version, reason="version unknown")
        return

    try:
        deployed = ProductVersion(deployed_raw)
    except ValueError:
        _skip_version_unknown(
            item, product, version, reason=f"deployed version {deployed_raw!r} is unparseable"
        )
        return

    try:
        required = ProductVersion(version)
    except ValueError:
        _skip_version_unknown(
            item, product, version, reason=f"required version {version!r} is unparseable"
        )
        return

    if deployed < required:
        item.add_marker(
            pytest.mark.skip(reason=f"{product} version {deployed_raw} < required {version}")
        )


def _skip_version_unknown(item: pytest.Item, product: str, version: str, *, reason: str) -> None:
    """Skip *item* and flag it as N/A-by-version, warning about the gap."""
    item.stash[_version_na_key] = True
    item.add_marker(
        pytest.mark.skip(
            reason=f"VIP: version unknown for {product} — cannot evaluate "
            f"min_version(product={product!r}, version={version!r}) ({reason})"
        )
    )
    warnings.warn(
        f"VIP: cannot evaluate min_version(product={product!r}, version={version!r}) "
        f"for {item.nodeid} — {reason}. Skipping and marking N/A instead of running "
        "optimistically.",
        stacklevel=1,
    )
