"""Fail unless every named check passed in a JUnit report.

USAGE:
    uv run python scripts/ci/expect_green.py REPORT.xml NAME [NAME ...]

The counterpart of expect_red.py. A suite whose scenarios all skip reports a green run
while proving nothing, so the TLS job names the checks that must have really passed.
Each NAME must match at least one test case by name, and every match must have passed;
a skip, a failure or a name that matches nothing fails the job.
"""

from __future__ import annotations

import sys
from pathlib import Path

from expect_red import outcomes


def problems(found: dict[str, str], expected: list[str]) -> list[str]:
    """Every expected check that matched nothing or did not pass."""
    errors = []
    for name in expected:
        matches = {case: outcome for case, outcome in found.items() if name in case}
        if not matches:
            errors.append(f"{name}: no test case matched, so nothing was checked")
        for case, outcome in matches.items():
            if outcome != "passed":
                errors.append(f"{case}: {outcome}, expected a pass")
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
