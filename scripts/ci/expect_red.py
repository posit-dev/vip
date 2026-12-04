"""Fail unless every named check went red in a JUnit report.

USAGE:
    uv run python scripts/ci/expect_red.py [--message TEXT] REPORT.xml NAME [NAME ...]

The smoke workflows run a few checks a second time against a deliberately broken
deployment (a wrong credential, an unreachable server) and pass the resulting
JUnit report here. Each NAME must match at least one test case by name, and every
match must have failed or errored. A check that passes or skips against a broken
deployment cannot tell a working one from a broken one (#625). With --message,
each failure's message attribute (the exception pytest reports) must also contain
TEXT, so a check that broke for an unrelated reason (a missing credential, a setup
error) does not count as noticing the breakage. The traceback body is not searched:
its source excerpt can quote the expected text even when another exception fired.
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def outcomes(report: Path, message: str | None = None) -> dict[str, str]:
    """Map each test case in *report*, as ``classname::name``, to passed, skipped or red.

    A failure or error whose message attribute lacks *message* maps to "red for
    another reason".
    Keyed on the class too, so two cases that share a name cannot overwrite each
    other and hide a pass behind a later failure.
    """
    result: dict[str, str] = {}
    for case in ET.parse(report).getroot().iter("testcase"):
        tags = {child.tag for child in case}
        if tags & {"failure", "error"}:
            text = " ".join(
                child.get("message", "") for child in case if child.tag in ("failure", "error")
            )
            outcome = "red" if message is None or message in text else "red for another reason"
        elif "skipped" in tags:
            outcome = "skipped"
        else:
            outcome = "passed"
        result[f"{case.get('classname', '')}::{case.get('name', '')}"] = outcome
    return result


def problems(found: dict[str, str], expected: list[str]) -> list[str]:
    """Every expected check that matched nothing or did not go red."""
    errors = []
    for name in expected:
        matches = {case: outcome for case, outcome in found.items() if name in case}
        if not matches:
            errors.append(f"{name}: no test case matched, so nothing was checked")
        for case, outcome in matches.items():
            if outcome != "red":
                errors.append(f"{case}: {outcome} against a broken deployment, expected a failure")
    return errors


def main(argv: list[str]) -> int:
    """Check the report in *argv[0]* against the names after it; 0 when all went red.

    A leading ``--message TEXT`` also requires each failure's message to contain TEXT.
    """
    message = None
    if argv[:1] == ["--message"]:
        if len(argv) < 2:
            sys.stderr.write(__doc__ or "")
            return 2
        message, argv = argv[1], argv[2:]
    if len(argv) < 2:
        sys.stderr.write(__doc__ or "")
        return 2
    errors = problems(outcomes(Path(argv[0]), message), argv[1:])
    for error in errors:
        sys.stdout.write(f"::error title=Check cannot fail::{error}\n")
    if not errors:
        sys.stdout.write(
            f"All {len(argv) - 1} checks failed against the broken deployment, as they should.\n"
        )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
