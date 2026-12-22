"""The Git push sequence as one shell command, and the parser for what it prints.

VS Code and Positron can lose a second or later ``terminal_run`` in a session, so the push
scenarios run every stage (clone, identity, branch, file, commit, push, remote check, remote
delete) in a single terminal command. The command prints ONE result line,
``@@VIP:<stage>:<exit code>:<output tail>;;...@@END``, after the last stage: a Positron readback
was seen dropping lines from the middle of multi-line output, and one line is read whole or not at
all. Each stage's output tail is base64-encoded, so Git output can never contain the marker or
separator, and the marker has no spaces because the VS Code readback turns spaces into non-breaking
ones. A stage runs only if the stages before it succeeded; the remote delete runs whenever the
push did.

The token travels in the ``VIP_GIT_TOKEN`` environment variable and a credential helper reads it,
so it is never part of a Git command line, where ``ps`` would show it to other users. The helper
is registered for the Git server's own origin only (``credential.<origin>.helper``), so a request
to any other host (Git LFS, a redirect) gets no token, and it is appended to whatever
``GIT_CONFIG_*`` settings the session already has.
"""

from __future__ import annotations

import base64
import os
import shlex
from collections.abc import Mapping
from urllib.parse import urlparse

MARKER = "@@VIP:"
END_MARKER = "@@END"
_SEPARATOR = ";;"

# The stages in the order they run, and the ones whose failure fails the scenario. The remote
# delete is cleanup: its failure is reported but does not fail a scenario that already passed.
STAGES = ("clone", "config", "branch", "file", "commit", "push", "ls-remote", "delete")
REQUIRED_STAGES = STAGES[:-1]

_TAIL_LINES = 3
# Bytes kept of each line. Eight full tails stay under the 10,000 characters of one line that the
# VS Code editor renders, so a long Git message cannot hide the stages after it.
_TAIL_LINE_BYTES = 240

# Shell function that turns a stage's output into one base64 word: its last lines, with the token
# masked before the encoding (nothing that looks for the token later could see it) and then cut.
_TAIL_FUNCTION = (
    f"vip_tail() {{ tail -n {_TAIL_LINES} | LC_ALL=C awk '"
    'BEGIN { t = ENVIRON["VIP_GIT_TOKEN"] } '
    '{ s = ""; while (length(t) && (i = index($0, t))) '
    '{ s = s substr($0, 1, i - 1) "***"; $0 = substr($0, i + length(t)) } '
    f"print substr(s $0, 1, {_TAIL_LINE_BYTES}) }}"
    "' | base64 | tr -d '\\n'; }"
)
_TAIL_PIPELINE = '$(printf %s "$o" | vip_tail)'

# Git reads its credentials from a helper that prints the token from the environment. Config set
# through GIT_CONFIG_* variables stays out of the command line and out of ~/.gitconfig.
_HELPER = '!f() { echo username=x-token-auth; echo "password=$VIP_GIT_TOKEN"; }; f'


def _helper_key(url: str) -> str:
    """The config key that scopes a credential helper to *url*'s scheme, host and port."""
    parsed = urlparse(url)
    port = f":{parsed.port}" if parsed.port else ""
    host = parsed.hostname or ""
    if ":" in host:  # urlparse drops the brackets of an IPv6 address
        host = f"[{host}]"
    return f"credential.{parsed.scheme}://{host}{port}.helper"


def credential_env(
    url: str, token: str, environ: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Environment variables that give Git *token* for *url*'s origin only.

    The two config entries (a reset, then the helper) are numbered after any ``GIT_CONFIG_*``
    entries already in *environ* (default: this process's), which stay in effect.
    """
    env = os.environ if environ is None else environ
    n = int(env.get("GIT_CONFIG_COUNT") or 0)
    key = _helper_key(url)
    return {
        "VIP_GIT_TOKEN": token,
        f"GIT_CONFIG_KEY_{n}": key,
        f"GIT_CONFIG_VALUE_{n}": "",
        f"GIT_CONFIG_KEY_{n + 1}": key,
        f"GIT_CONFIG_VALUE_{n + 1}": _HELPER,
        "GIT_CONFIG_COUNT": str(n + 2),
    }


def credential_setup(url: str, token: str) -> str:
    """Shell text that does what ``credential_env`` does in the shell it runs in."""
    key = shlex.quote(_helper_key(url))
    return (
        f"export VIP_GIT_TOKEN={shlex.quote(token)}; n=${{GIT_CONFIG_COUNT:-0}}; m=$((n+1)); "
        f'export "GIT_CONFIG_KEY_$n"={key} "GIT_CONFIG_VALUE_$n"= '
        f'"GIT_CONFIG_KEY_$m"={key} "GIT_CONFIG_VALUE_$m"={shlex.quote(_HELPER)} '
        "GIT_CONFIG_COUNT=$((n+2))"
    )


def _stage(name: str, command: str, guard: str, after: str = "") -> str:
    """One stage: run *command* if *guard* holds and append its result to ``$res``.

    The status is taken in an ``||`` clause, so a failing stage does not end a shell that has
    ``set -e`` on before the result line and the remote delete.
    """
    return (
        f"if {guard}; then "
        f"rc=0; o=$( ( {command} ) 2>&1 ) || rc=$?; "
        f'res="${{res}}{name}:$rc:{_TAIL_PIPELINE}{_SEPARATOR}"; '
        f'if [ "$rc" -ne 0 ]; then ok=0; fi; {after}'
        "fi"
    )


def build_push_plan(
    clone_dir: str,
    branch: str,
    url: str,
    stamp: int,
    token: str = "",
    email: str = "vip@posit.co",
    clone_command: str | None = None,
) -> str:
    """Return the single-line shell command that runs every stage in *clone_dir*.

    *url* is the remote without credentials; *token* is handed to Git through the environment.
    With *clone_command* the plan starts with a ``clone`` stage that runs it.
    """
    d = shlex.quote(clone_dir)
    b = shlex.quote(branch)
    u = shlex.quote(url)
    ok = '[ "$ok" = 1 ]'
    pushed = '[ "$pushed" = 1 ]'
    stages = [_stage("clone", clone_command, ok)] if clone_command else []
    stages += [
        _stage(
            "config",
            f"cd {d} && git config user.email {shlex.quote(email)} && git config user.name VIP",
            ok,
        ),
        _stage("branch", f"cd {d} && git checkout -q -b {b}", ok),
        _stage("file", f'cd {d} && echo "vip test {stamp}" > vip_test_{stamp}.txt', ok),
        _stage(
            "commit",
            f"cd {d} && git add . && git commit -q -m {shlex.quote(f'vip test commit {stamp}')}",
            ok,
        ),
        _stage(
            "push",
            f"cd {d} && GIT_TERMINAL_PROMPT=0 git push -q {u} {b}",
            ok,
            after='if [ "$rc" -eq 0 ]; then pushed=1; fi; ',
        ),
        _stage(
            "ls-remote", f"GIT_TERMINAL_PROMPT=0 git ls-remote --exit-code {u} refs/heads/{b}", ok
        ),
        _stage("delete", f"cd {d} && GIT_TERMINAL_PROMPT=0 git push -q {u} --delete {b}", pushed),
    ]
    setup = f"{credential_setup(url, token)}; " if token else ""
    return (
        setup
        + f'{_TAIL_FUNCTION}; ok=1; pushed=0; res=""; '
        + "; ".join(stages)
        + f'; echo "{MARKER}$res{END_MARKER}"'
    )


def _decode_tail(encoded: str) -> str:
    """The stage's output tail, its lines joined with ` | `; the text as given if not base64."""
    try:
        text = base64.b64decode(encoded, validate=True).decode("utf-8", errors="replace")
    except ValueError:
        return encoded
    return " | ".join(line for line in text.splitlines() if line)


def parse_stages(output: str) -> dict[str, tuple[int, str]]:
    """Map each stage in the result line to (exit code, output tail).

    Non-breaking spaces become spaces and line breaks a console may have inserted into the one
    line are removed. A missing or unterminated result line gives an empty map.
    """
    text = output.replace("\xa0", " ").replace("\r", "").replace("\n", "")
    start = text.rfind(MARKER)
    end = text.find(END_MARKER, start)
    if start == -1 or end == -1:
        return {}
    results: dict[str, tuple[int, str]] = {}
    for entry in text[start + len(MARKER) : end].split(_SEPARATOR):
        parts = entry.split(":", 2)
        if len(parts) == 3 and parts[1].isdigit():
            results[parts[0]] = (int(parts[1]), _decode_tail(parts[2]))
    return results


def delete_problem(results: dict[str, tuple[int, str]]) -> str | None:
    """Describe a remote delete that failed or never reported, else None."""
    if "delete" not in results:
        return "the delete stage did not report"
    code, tail = results["delete"]
    return f"git exited with status {code}: {tail}" if code != 0 else None


def first_failure(results: dict[str, tuple[int, str]], with_clone: bool = False) -> str | None:
    """Describe the first required stage that failed or never reported, else None."""
    if not results:
        return "the result line was missing from the terminal output"
    for name in REQUIRED_STAGES:
        if name == "clone" and not with_clone:
            continue
        if name not in results:
            return (
                f"stage {name!r} did not report; an earlier stage may have failed "
                "or the output was cut off"
            )
        code, tail = results[name]
        if code != 0:
            return f"stage {name!r} exited with status {code}: {tail}"
    return None
