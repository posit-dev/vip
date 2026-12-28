"""Fail unless every named check passed in a JUnit report.

USAGE:
    uv run python scripts/ci/expect_passed.py REPORT.xml NAME [NAME ...]

A job whose scenarios all skip is green, so a suite that must really run (the Git
push scenarios, which skip when no writable repository is configured) is checked
here. A NAME matches a test case whose name is NAME followed by the end, a ``[`` (the
parametrize id) or a ``@`` (the xdist group pytest-xdist appends under --dist loadgroup),
so ``test_push_rstudio`` matches ``test_push_rstudio[chromium]@workbench_git_ops`` but not
``test_push_rstudio_extra``. Each NAME must match exactly one test case, and that case must
have passed; no match, several matches, or a failed, errored or skipped match fails the run.
"""

from __future__ import annotations

import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def outcomes(report: Path) -> list[tuple[str, str]]:
    """List every test case in *report* as (``classname::name``, passed|skipped|failed).

    One record per ``<testcase>``, so two entries sharing both attributes stay two records.
    """
    result: list[tuple[str, str]] = []
    for case in ET.parse(report).getroot().iter("testcase"):
        tags = {child.tag for child in case}
        if tags & {"failure", "error"}:
            outcome = "failed"
        elif "skipped" in tags:
            outcome = "skipped"
        else:
            outcome = "passed"
        result.append((f"{case.get('classname', '')}::{case.get('name', '')}", outcome))
    return result


def problems(found: list[tuple[str, str]], expected: list[str]) -> list[str]:
    """Every expected check that matched nothing or did not pass."""
    errors = []
    for name in expected:
        pattern = re.compile(rf"{re.escape(name)}(\[.*\])?(@.*)?")
        # The test name is what follows the first "::"; a "::" inside a parameter id is not one.
        matches = [
            (case, outcome) for case, outcome in found if pattern.fullmatch(case.split("::", 1)[-1])
        ]
        if not matches:
            errors.append(f"{name}: no test case matched, so nothing was checked")
        elif len(matches) > 1:
            errors.append(f"{name}: matched {len(matches)} test cases, expected exactly one")
        for case, outcome in matches:
            if outcome != "passed":
                errors.append(f"{case}: {outcome}, expected it to pass")
    return errors


def main(argv: list[str]) -> int:
    """Check the report in *argv[0]* against the names after it; 0 when all passed."""
    if len(argv) < 2:
        sys.stderr.write(__doc__ or "")
        return 2
    errors = problems(outcomes(Path(argv[0])), argv[1:])
    for error in errors:
        sys.stdout.write(f"::error title=Check did not pass::{error}\n")
    if not errors:
        sys.stdout.write(f"All {len(argv) - 1} checks passed.\n")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
