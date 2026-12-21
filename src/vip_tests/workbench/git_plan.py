"""The Git push sequence as one shell command, and the parser for what it prints.

VS Code and Positron can lose a second or later ``terminal_run`` in a session, so the push
scenarios run every stage (clone, identity, branch, file, commit, push, remote check, remote
delete) in a single terminal command. The command prints ONE result line,
``@@VIP:<stage>:<exit code>:<output tail>;;...@@END``, after the last stage: a Positron readback
was seen dropping lines from the middle of multi-line output, and one line is read whole or not at
all. The marker has no spaces because the VS Code readback turns spaces into non-breaking ones.
A stage runs only if the stages before it succeeded; the remote delete runs whenever the push did.
"""

from __future__ import annotations

import shlex

MARKER = "@@VIP:"
END_MARKER = "@@END"
_SEPARATOR = ";;"

# The stages in the order they run, and the ones whose failure fails the scenario. The remote
# delete is cleanup: its failure is reported but does not fail a scenario that already passed.
STAGES = ("clone", "config", "branch", "file", "commit", "push", "ls-remote", "delete")
REQUIRED_STAGES = STAGES[:-1]

_TAIL_LINES = 3

# The last lines of a stage's output on one line: newlines become '|' and tabs '_'.
_TAIL_PIPELINE = f"$(printf %s \"$o\" | tail -n {_TAIL_LINES} | tr '\\n\\t' '|_')"


def _stage(name: str, command: str, guard: str, after: str = "") -> str:
    """One stage: run *command* if *guard* holds and append its result to ``$res``."""
    return (
        f"if {guard}; then "
        f"o=$( ( {command} ) 2>&1 ); rc=$?; "
        f'res="${{res}}{name}:$rc:{_TAIL_PIPELINE}{_SEPARATOR}"; '
        f'if [ "$rc" -ne 0 ]; then ok=0; fi; {after}'
        "fi"
    )


def build_push_plan(
    clone_dir: str,
    branch: str,
    auth_url: str,
    stamp: int,
    email: str = "vip@posit.co",
    clone_command: str | None = None,
) -> str:
    """Return the single-line shell command that runs every stage in *clone_dir*.

    With *clone_command* the plan starts with a ``clone`` stage that runs it.
    """
    d = shlex.quote(clone_dir)
    b = shlex.quote(branch)
    u = shlex.quote(auth_url)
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
        _stage("ls-remote", f"GIT_TERMINAL_PROMPT=0 git ls-remote {u} refs/heads/{b}", ok),
        _stage("delete", f"cd {d} && GIT_TERMINAL_PROMPT=0 git push -q {u} --delete {b}", pushed),
    ]
    return 'ok=1; pushed=0; res=""; ' + "; ".join(stages) + f'; echo "{MARKER}$res{END_MARKER}"'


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
            results[parts[0]] = (int(parts[1]), parts[2])
    return results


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
