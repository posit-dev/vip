"""Config hygiene test fixtures and guards shared with selftests."""

from __future__ import annotations

from pathlib import Path

import pytest

from vip import attest

pytestmark = pytest.mark.config_hygiene


def require_config_file(config_option: str | None) -> Path:
    """Return the VIP config path, reporting the check as unproven if it is missing."""
    p = Path(config_option) if config_option else Path("vip.toml")
    if not p.exists():
        attest.unproven("No VIP configuration file found")
    return p
