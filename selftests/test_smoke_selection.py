"""Which product scenarios ``vip verify --smoke`` selects, with and without credentials."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_PRODUCT_TESTS = _REPO_ROOT / "src" / "vip_tests"

_UNAUTHENTICATED = {
    "test_components.py::test_product_server_is_reachable[Connect]",
    "test_components.py::test_product_server_is_reachable[Workbench]",
    "test_components.py::test_product_server_is_reachable[Package Manager]",
    "test_versions.py::test_package_manager_version",
    "test_ui.py::test_homepage_renders_its_core_surfaces",
}


def _collect_smoke(tmp_path: Path, *extra: str) -> set[str]:
    """Collect ``-m smoke`` over the product suite and return ``file::test`` ids."""
    config_path = tmp_path / "vip.toml"
    config_path.write_text(
        '[connect]\nurl = "https://connect.example.com"\nversion = "2026.10.0"\n\n'
        '[workbench]\nurl = "https://workbench.example.com"\n\n'
        '[package_manager]\nurl = "https://pm.example.com"\nversion = "2026.10.0"\n',
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(_PRODUCT_TESTS),
            "--collect-only",
            "-q",
            "-p",
            "no:randomly",
            "-m",
            "smoke",
            f"--vip-config={config_path}",
            *extra,
        ],
        cwd=_REPO_ROOT,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert result.returncode == 0, (
        f"collection failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    return {line.strip().rsplit("/", 1)[-1] for line in result.stdout.splitlines() if "::" in line}


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ((), _UNAUTHENTICATED | {"test_versions.py::test_connect_version"}),
        (("--no-auth",), _UNAUTHENTICATED),
    ],
    ids=["credentials", "no-auth"],
)
def test_smoke_selection(tmp_path, extra, expected):
    """The Connect version check needs an API key, so ``--no-auth`` drops it."""
    assert _collect_smoke(tmp_path, *extra) == expected
