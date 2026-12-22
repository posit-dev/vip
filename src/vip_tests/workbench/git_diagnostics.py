"""Snapshot of the IDE page, saved when a Git terminal command fails or times out.

A terminal_run timeout says only that the done marker never appeared. The snapshot
records what the page looked like at that moment (a screenshot, the visible terminal,
console and editor text, the open tabs and any quick-input widget) so the cause can be
read from the uploaded artifact instead of guessed. Every step is best effort: a snapshot
must never replace the failure it is documenting.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from vip_tests.workbench.naming import current_worker_id

# Locators whose rendered text says what the IDE was showing. A selector that is absent
# in a given IDE simply yields nothing.
_TEXT_PROBES = {
    "xterm_rows": ".xterm-rows",
    "terminal_accessibility": ".xterm-accessibility-tree",
    "positron_console": ".positron-console",
    "editor_lines": ".editor-instance .view-lines",
    "open_tabs": ".tabs-container .tab .label-name",
    "quick_input": ".quick-input-widget",
    "notifications": ".notifications-toasts",
    "dialog": ".monaco-dialog-modal-block",
}

# Probes whose text cannot hold a typed command: file names on the editor tabs. The others are
# reduced to a count of visible elements when a credential is in use, because rendered text can
# wrap the token across rows, where neither redact() nor the workflow's scrubber finds it.
_CREDENTIAL_FREE_PROBES = frozenset({"open_tabs"})

# Regions that can show the typed command, and so the token, in a screenshot; they are painted
# over because an image cannot be scrubbed the way the text is.
_MASKED_SELECTORS = (
    ".xterm",
    ".terminal-wrapper",
    ".positron-console",
    ".console-instance",
    ".quick-input-widget",
    ".editor-instance",
)

_TOKEN_URL = re.compile(r"(x-token-auth:)[^@\s'\"]+(@)")
_TOKEN_ENV = re.compile(r"(VIP_GIT_TOKEN=)('[^']*'|\S+)")


# The base64 output tails in a push plan's result line, which can encode the token. The
# lookbehind keeps the search linear on a long base64 run, such as an image embedded in HTML.
_RESULT_TAIL = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/=]+(?=;;)")


def redact(text: str, token: str = "") -> str:
    """Hide the Git token wherever it appears in *text*.

    That is the literal value of *token* and of ``VIP_GIT_TOKEN``, an ``x-token-auth:<token>@``
    URL, a ``VIP_GIT_TOKEN=`` assignment, and the encoded tails of a push plan's result line.
    """
    text = _TOKEN_ENV.sub(r"\1***", _TOKEN_URL.sub(r"\1***\2", text))
    for value in (token, os.environ.get("VIP_GIT_TOKEN", "")):
        if value:
            text = text.replace(value, "***")
    return _RESULT_TAIL.sub("***", text)


@contextmanager
def hidden_locals(config, *, active: bool = True) -> Iterator[None]:
    """Turn pytest's ``--showlocals`` off inside the block when *active*.

    A traceback with local variables would print the token and the commands that hold it.
    """
    before = config.option.showlocals
    if active:
        config.option.showlocals = False
    try:
        yield
    finally:
        config.option.showlocals = before


def diagnostics_root() -> Path:
    """The directory snapshots go in; the smoke workflow uploads ``git-ops-diagnostics``."""
    return Path(os.environ.get("VIP_DIAGNOSTICS_DIR", "git-ops-diagnostics"))


def save_terminal_diagnostics(
    page,
    label: str,
    command: str,
    error: str = "",
    *,
    authenticated: bool = True,
    token: str = "",
) -> Path | None:
    """Write a snapshot for the failed step *label* and return its directory, or None.

    A screenshot and the rendered terminal, console and editor text are saved only when the
    caller says the step used no credential (``authenticated=False``) and no ``VIP_GIT_TOKEN``
    is set. Otherwise the report says how many elements each region shows.
    *token* is masked in everything written.
    """
    credential_in_use = authenticated or bool(os.environ.get("VIP_GIT_TOKEN"))
    try:
        directory = diagnostics_root() / f"{current_worker_id()}-{label}-{time.time_ns()}"
        directory.mkdir(parents=True, exist_ok=True)
    except Exception:  # noqa: BLE001 - diagnostics must not mask the failure being reported
        return None

    report: dict[str, object] = {
        "label": label,
        "command": redact(command, token),
        "error": redact(error, token),
    }
    try:
        report["url"] = page.url
    except Exception as exc:  # noqa: BLE001 - best effort, recorded below
        report["url_error"] = f"{type(exc).__name__}: {exc}"
    for key, selector in _TEXT_PROBES.items():
        try:
            if credential_in_use and key not in _CREDENTIAL_FREE_PROBES:
                report[key] = f"{page.locator(selector).count()} element(s), text not saved"
                continue
            texts = page.locator(selector).all_inner_texts()
            report[key] = [redact(t, token)[-4000:] for t in texts][-6:]
        except Exception as exc:  # noqa: BLE001 - one missing probe must not stop the others
            report[key] = f"{type(exc).__name__}: {exc}"
    if credential_in_use:
        # An image cannot be scrubbed, and any editor, terminal or console region can show a
        # credential.
        report["screenshot"] = "skipped: the run is authenticated"
    else:
        _save_screenshot(page, directory, report)
    try:
        (directory / "snapshot.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001 - nothing more can be done if the disk write fails
        return None
    return directory


def _save_screenshot(page, directory: Path, report: dict) -> None:
    """Save a masked full-page screenshot, noting a failure in *report*."""
    try:
        page.screenshot(
            path=str(directory / "page.png"),
            full_page=True,
            mask=[page.locator(selector) for selector in _MASKED_SELECTORS],
        )
    except Exception as exc:  # noqa: BLE001 - the text report is still worth writing
        report["screenshot_error"] = f"{type(exc).__name__}: {exc}"
