"""Deploy-command and GUID parsing helpers for the Workbench-to-Connect publish flow.

Kept out of ``test_publish_to_connect.py`` so a selftest can import them: that
module is a pytest-bdd step file and cannot be imported from inside a test.
"""

from __future__ import annotations

import re
import shlex

_GUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"

# How many trailing rsconnect log lines the deploy command echoes back.
_LOG_TAIL_LINES = 20


def deploy_command(
    *, venv_dir: str, manifest_path: str, server: str, api_key: str, title: str
) -> str:
    """Return the shell snippet that runs ``rsconnect deploy manifest`` and reports a GUID.

    The VS Code readback reads the output file through Monaco, which only renders
    the lines in its viewport, so a long rsconnect transcript comes back cut off
    and its trailing URL lines (and the done marker) are lost. The snippet logs
    rsconnect's output to a file, echoes ``VIP_GUID=<guid>`` as the first line,
    then only the last few log lines, and exits with rsconnect's own status.
    """
    q_log = shlex.quote(f"{venv_dir}.log")
    guid_re = "[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"
    return (
        f"RC=0; "
        f"{shlex.quote(venv_dir)}/bin/rsconnect deploy manifest {shlex.quote(manifest_path)} "
        f"--server {shlex.quote(server)} --api-key {shlex.quote(api_key)} "
        f"--title {shlex.quote(title)} --no-verify > {q_log} 2>&1 || RC=$?; "
        f"echo \"VIP_GUID=$(grep -aEo '(/apps/|/content/|Content GUID: ){guid_re}' {q_log} "
        f"| grep -aEo '{guid_re}' | head -n 1)\"; "
        f"tail -n {_LOG_TAIL_LINES} {q_log}; rm -f {q_log}; exit $RC"
    )


def cleanup_trap(*paths: str) -> str:
    """Return a shell snippet that removes *paths* when the command exits, success or not.

    Cleanup runs inside the same terminal command as the deploy, so it needs no
    second VS Code terminal round trip (and readback) that can fail on its own.
    """
    rm = "rm -rf " + " ".join(shlex.quote(p) for p in paths)
    return f"trap {shlex.quote(rm)} EXIT; "


def parse_deployed_guid(output: str) -> str | None:
    """Return the deployed content GUID from ``deploy_command`` output, or ``None``."""
    for pattern in (
        rf"VIP_GUID=({_GUID})",
        rf"(?:/apps/|/content/|Content GUID: )({_GUID})",
    ):
        m = re.search(pattern, output)
        if m:
            return m.group(1)
    return None
