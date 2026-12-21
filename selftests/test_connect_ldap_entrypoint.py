"""docker/connect/entrypoint-ldap.sh hands PEM licenses to startup.sh as a file, keys untouched."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the entrypoint is a bash script run inside a Linux container"
)

SCRIPT = Path(__file__).resolve().parent.parent / "docker" / "connect" / "entrypoint-ldap.sh"


def _run(tmp_path: Path, license_value: str) -> dict[str, str]:
    """Run the script with its license directory redirected, and return the env it execs with."""
    script = tmp_path / "entrypoint.sh"
    script.write_text(
        SCRIPT.read_text(encoding="utf-8").replace("/etc/rstudio-connect", str(tmp_path)),
        encoding="utf-8",
    )
    result = subprocess.run(
        ["bash", str(script), "env"],
        env={"PATH": "/usr/bin:/bin", "PCT_LICENSE": license_value},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


def test_a_pem_license_is_written_to_a_file(tmp_path):
    pem = "-----BEGIN LICENSE-----\nabc\n-----END LICENSE-----"

    env = _run(tmp_path, pem)

    assert (tmp_path / "license.lic").read_text(encoding="utf-8") == pem
    assert env["PCT_LICENSE_FILE_PATH"] == str(tmp_path / "license.lic")
    assert "PCT_LICENSE" not in env


@pytest.mark.parametrize("value", ["ABCD-1234-EFGH", ""])
def test_an_activation_key_or_no_license_is_left_alone(tmp_path, value):
    env = _run(tmp_path, value)

    assert not (tmp_path / "license.lic").exists()
    assert "PCT_LICENSE_FILE_PATH" not in env
    assert env.get("PCT_LICENSE", "") == value
