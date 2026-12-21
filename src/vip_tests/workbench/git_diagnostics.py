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

# Regions that can show the typed command, and so the token, in a screenshot; they are painted
# over because an image cannot be scrubbed the way the text is.
_MASKED_SELECTORS = (
    ".xterm",
    ".terminal-wrapper",
    ".positron-console",
    ".console-instance",
    ".quick-input-widget",
)

_TOKEN_URL = re.compile(r"(x-token-auth:)[^@\s'\"]+(@)")


def redact(text: str) -> str:
    """Replace the token in any ``x-token-auth:<token>@`` URL in *text*."""
    return _TOKEN_URL.sub(r"\1***\2", text)


def diagnostics_root() -> Path:
    """The directory snapshots go in; the smoke workflow uploads ``git-ops-diagnostics``."""
    return Path(os.environ.get("VIP_DIAGNOSTICS_DIR", "git-ops-diagnostics"))


def save_terminal_diagnostics(page, label: str, command: str, error: str = "") -> Path | None:
    """Write a snapshot for the failed step *label* and return its directory, or None."""
    try:
        directory = diagnostics_root() / f"{current_worker_id()}-{label}-{time.time_ns()}"
        directory.mkdir(parents=True, exist_ok=True)
    except Exception:  # noqa: BLE001 - diagnostics must not mask the failure being reported
        return None

    report: dict[str, object] = {"label": label, "command": redact(command), "error": redact(error)}
    try:
        report["url"] = page.url
    except Exception as exc:  # noqa: BLE001 - best effort, recorded below
        report["url_error"] = f"{type(exc).__name__}: {exc}"
    for key, selector in _TEXT_PROBES.items():
        try:
            texts = page.locator(selector).all_inner_texts()
            report[key] = [redact(t)[-4000:] for t in texts][-6:]
        except Exception as exc:  # noqa: BLE001 - one missing probe must not stop the others
            report[key] = f"{type(exc).__name__}: {exc}"
    try:
        page.screenshot(
            path=str(directory / "page.png"),
            full_page=True,
            mask=[page.locator(selector) for selector in _MASKED_SELECTORS],
        )
    except Exception as exc:  # noqa: BLE001 - the text report is still worth writing
        report["screenshot_error"] = f"{type(exc).__name__}: {exc}"
    try:
        (directory / "snapshot.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001 - nothing more can be done if the disk write fails
        return None
    return directory
