"""What vip.toml declares a deployment can do, and whether a run proved it.

A pass/fail count only covers the tests that ran. This module starts from the
other end: every capability the config declares should have a scenario that
passed, and the report says which ones did not. A scenario names what it proves
with a Gherkin tag built by ``marker_name``, for example ``@proves_connect_login``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from vip.config import VIPConfig

VERIFIED = "verified"
NOT_CHECKED = "not_checked"
UNPROVEN = "unproven"

MARKER_PREFIX = "proves_"


@dataclass(frozen=True)
class Capability:
    """One thing a deployment declares it can do."""

    id: str
    label: str
    product: str


CATALOG: dict[str, Capability] = {
    c.id: c
    for c in (
        Capability("connect.reachable", "Connect server is reachable", "connect"),
        Capability("workbench.reachable", "Workbench server is reachable", "workbench"),
        Capability(
            "package_manager.reachable", "Package Manager server is reachable", "package_manager"
        ),
        Capability("connect.login", "Users can log in to Connect", "connect"),
        Capability("connect.api_key", "Connect accepts API key authentication", "connect"),
        Capability("workbench.login", "Users can log in to Workbench", "workbench"),
        Capability("connect.email", "Connect sends email", "connect"),
        Capability("connect.chronicle", "Chronicle runs inside Connect", "connect"),
        Capability("workbench.chronicle", "Chronicle collects Workbench telemetry", "workbench"),
    )
}


def marker_name(capability_id: str) -> str:
    """The pytest marker (and Gherkin tag) that says a scenario proves *capability_id*."""
    return MARKER_PREFIX + capability_id.replace(".", "_")


_BY_MARKER = {marker_name(cap_id): cap_id for cap_id in CATALOG}


def capability_for_marker(name: str) -> str | None:
    """The capability id a ``proves_*`` marker names, or None for any other marker."""
    return _BY_MARKER.get(name)


def declared(cfg: VIPConfig) -> list[Capability]:
    """Every capability *cfg* declares, in report order."""
    ids = [
        f"{product}.reachable"
        for product in ("connect", "workbench", "package_manager")
        if cfg.product_config(product).is_configured
    ]
    if cfg.connect.is_configured:
        ids += ["connect.login", "connect.api_key"]
        if cfg.email_enabled:
            ids.append("connect.email")
        if cfg.chronicle_enabled:
            ids.append("connect.chronicle")
    if cfg.workbench.is_configured:
        ids.append("workbench.login")
        if cfg.chronicle_enabled:
            ids.append("workbench.chronicle")
    return [CATALOG[cap_id] for cap_id in ids]


def evaluate(
    capabilities: Iterable[Capability],
    results: Iterable[dict[str, Any]],
    selected: Iterable[str] = (),
) -> list[dict]:
    """Give each capability a status from the run's *results*.

    Verified when a scenario tagged with it passed; unproven when the run selected
    one but none passed (failed, skipped, or never reached because the run stopped
    early); not checked when the run selected none, as with ``--categories`` or ``-k``.
    *selected* holds the capability ids the final selection had a tagged scenario for.
    """
    selected_ids = set(selected)
    checks: dict[str, list[dict[str, Any]]] = {}
    for result in results:
        for marker in result.get("markers", []):
            cap_id = capability_for_marker(marker)
            if cap_id is not None:
                checks.setdefault(cap_id, []).append(result)
    evaluated = []
    for cap in capabilities:
        ran = checks.get(cap.id, [])
        if any(r.get("outcome") == "passed" for r in ran):
            status = VERIFIED
        elif ran or cap.id in selected_ids:
            status = UNPROVEN
        else:
            status = NOT_CHECKED
        evaluated.append(
            {
                "id": cap.id,
                "label": cap.label,
                "product": cap.product,
                "status": status,
                "checks": [r["nodeid"] for r in ran],
            }
        )
    return evaluated
