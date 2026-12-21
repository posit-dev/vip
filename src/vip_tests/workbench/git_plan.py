"""The Git push sequence as one shell command, and the parser for what it prints.

VS Code and Positron can lose a second or later ``terminal_run`` in a session, so the push
scenarios run every stage (identity, branch, file, commit, push, remote check, remote delete) in a
single terminal command. Each stage prints one line, ``@@VIP:<stage>:<exit code>:<output tail>``,
with no spaces in the marker because the VS Code readback turns spaces into non-breaking ones.
A stage runs only if the stages before it succeeded; the remote delete runs whenever the push did.
"""

from __future__ import annotations

import shlex

MARKER = "@@VIP:"

# The stages in the order they run, and the ones whose failure fails the scenario. The remote
# delete is cleanup: its failure is reported but does not fail a scenario that already passed.
STAGES = ("config", "branch", "file", "commit", "push", "ls-remote", "delete")
REQUIRED_STAGES = STAGES[:-1]

_TAIL_LINES = 3

# The last lines of a stage's output on one line: newlines become '|' and tabs '_'.
_TAIL_PIPELINE = f"$(printf %s \"$o\" | tail -n {_TAIL_LINES} | tr '\\n\\t' '|_')"


def _stage(name: str, command: str, guard: str, after: str = "") -> str:
    """One stage: run *command* if *guard* holds, print its marker line, record success."""
    return (
        f"if {guard}; then "
        f"o=$( ( {command} ) 2>&1 ); rc=$?; "
        f'echo "{MARKER}{name}:$rc:{_TAIL_PIPELINE}"; '
        f'if [ "$rc" -ne 0 ]; then ok=0; fi; {after}'
        "fi"
    )


def build_push_plan(
    clone_dir: str, branch: str, auth_url: str, stamp: int, email: str = "vip@posit.co"
) -> str:
    """Return the single-line shell command that runs every stage in *clone_dir*."""
    d = shlex.quote(clone_dir)
    b = shlex.quote(branch)
    u = shlex.quote(auth_url)
    ok = '[ "$ok" = 1 ]'
    pushed = '[ "$pushed" = 1 ]'
    stages = [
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
        _stage("ls-remote", f"GIT_TERMINAL_PROMPT=0 git ls-remote {u} refs/heads/{b}", ok),
        _stage("delete", f"cd {d} && GIT_TERMINAL_PROMPT=0 git push -q {u} --delete {b}", pushed),
    ]
    return "ok=1; pushed=0; " + "; ".join(stages) + "; :"


def parse_stages(output: str) -> dict[str, tuple[int, str]]:
    """Map each stage that printed a marker line to (exit code, output tail).

    Non-breaking spaces from the editor readback become spaces. A marker line whose exit code is
    not a number is still being written and is skipped.
    """
    results: dict[str, tuple[int, str]] = {}
    for raw in output.replace("\xa0", " ").splitlines():
        line = raw.strip()
        pos = line.find(MARKER)
        if pos == -1:
            continue
        parts = line[pos + len(MARKER) :].split(":", 2)
        if len(parts) < 3 or not parts[1].isdigit():
            continue
        results[parts[0]] = (int(parts[1]), parts[2])
    return results


def first_failure(results: dict[str, tuple[int, str]]) -> str | None:
    """Describe the first required stage that failed or never reported, else None."""
    for name in REQUIRED_STAGES:
        if name not in results:
            return (
                f"stage {name!r} did not report; an earlier stage may have failed "
                "or the output was cut off"
            )
        code, tail = results[name]
        if code != 0:
            return f"stage {name!r} exited with status {code}: {tail}"
    return None
