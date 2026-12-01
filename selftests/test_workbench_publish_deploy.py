"""Selftests for the Workbench-to-Connect deploy command and GUID parsing.

The VS Code readback only sees the lines Monaco renders, so a long rsconnect
transcript came back cut off before its URL lines and the GUID was never found.
``deploy_command`` must put the GUID on the first output line and keep the
output short, whatever rsconnect prints.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from vip_tests.workbench.publish import cleanup_trap, deploy_command, parse_deployed_guid

_posix_shell = pytest.mark.skipif(
    sys.platform == "win32", reason="runs the deploy command in a POSIX shell"
)

_GUID = "3a683b3e-6a3b-4aec-ba18-32f3d48883e0"

# Mirrors run1: the build log names the GUID mid-stream (no URL), the direct URL comes last.
_FAKE_RSCONNECT = """#!/bin/sh
echo "Validating server..."
i=0
while [ $i -lt 200 ]; do echo "build log line $i"; i=$((i+1)); done
echo "[connect-session] Content GUID: {guid}"
i=0
while [ $i -lt 200 ]; do echo "more build log $i"; i=$((i+1)); done
{tail}
exit {rc}
"""


def _run(tmp_path: Path, *, tail: str, rc: int) -> subprocess.CompletedProcess[str]:
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    fake = venv / "bin" / "rsconnect"
    fake.write_text(_FAKE_RSCONNECT.format(guid=_GUID, tail=tail, rc=rc), encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    cmd = deploy_command(
        venv_dir=str(venv),
        manifest_path=str(tmp_path / "manifest.json"),
        server="https://connect.example.com",
        api_key="k",
        title="vip_test_shiny_VIP test_x.py - main-1",
    )
    return subprocess.run(
        ["bash", "-c", f"set -e; {cmd}"],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=os.environ,
    )


@_posix_shell
def test_guid_is_first_line_and_output_is_short(tmp_path):
    out = _run(tmp_path, tail=f'echo "Direct content URL: https://c/content/{_GUID}/"', rc=0)
    assert out.returncode == 0
    lines = out.stdout.splitlines()
    assert lines[0] == f"VIP_GUID={_GUID}"
    assert len(lines) <= 22
    assert parse_deployed_guid(out.stdout) == _GUID


@_posix_shell
def test_guid_found_from_build_log_when_no_url_is_printed(tmp_path):
    out = _run(tmp_path, tail="true", rc=0)
    assert out.stdout.splitlines()[0] == f"VIP_GUID={_GUID}"


@_posix_shell
def test_rsconnect_failure_keeps_exit_status_and_tail(tmp_path):
    out = _run(tmp_path, tail='echo "Error: build failed"', rc=3)
    assert out.returncode == 3
    assert "Error: build failed" in out.stdout


def test_parse_falls_back_to_urls_and_build_log():
    assert parse_deployed_guid(f"x /connect/#/apps/{_GUID}/ y") == _GUID
    assert parse_deployed_guid(f"[connect-session] Content GUID: {_GUID}") == _GUID


@pytest.mark.parametrize("text", ["", "VIP_GUID=", "Job Key: yFWBS3DNX53cNCVp"])
def test_parse_returns_none_without_a_guid(text):
    assert parse_deployed_guid(text) is None


@_posix_shell
@pytest.mark.parametrize("body", ["true", "exit 25", "false", "rsconnect_missing_cmd"])
def test_cleanup_trap_removes_paths_however_the_command_ends(tmp_path, body):
    venv = tmp_path / "venv with space"
    bundle = tmp_path / "bundle"
    for d in (venv, bundle):
        d.mkdir()
        (d / "f").write_text("x", encoding="utf-8")
    script = f"set -e; {cleanup_trap(str(bundle), str(venv))}{body}"
    subprocess.run(  # the same subshell wrapping terminal_run uses
        ["bash", "-c", f"( {script} ) > /dev/null 2>&1"],
        check=False,
        encoding="utf-8",
    )
    assert not venv.exists()
    assert not bundle.exists()
