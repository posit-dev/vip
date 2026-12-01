"""In-session probe for the Python versions a Workbench session can run.

On Kubernetes, Workbench takes Python from the session image rather than from a
New Session selector, so the check runs inside the session: every interpreter
under ``/opt/python`` (the Posit install layout) plus ``python3``/``python`` on
``PATH`` reports its version. Kept apart from ``test_runtime_versions.py`` (which
carries the pytest-bdd ``@scenario``) so it can be unit tested without a browser;
see ``selftests/test_workbench_python_probe.py``.
"""

from __future__ import annotations

import re

# One console line: run each interpreter with --version and print the answers.
PYTHON_VERSIONS_R_EXPR = (
    "cat(paste(unique(unlist(lapply(unique(c(Sys.glob('/opt/python/*/bin/python3'), "
    "unname(Sys.which(c('python3', 'python'))))), function(p) if (nzchar(p) && file.exists(p)) "
    "tryCatch(system2(p, '--version', stdout = TRUE, stderr = TRUE), "
    "error = function(e) character()) else character()))), collapse = ';'))"
)

_VERSION = re.compile(r"Python (\d+\.\d+\.\d+)")


def found_versions(output: str) -> list[str]:
    """The distinct ``X.Y.Z`` versions in the probe's output, sorted."""
    return sorted(set(_VERSION.findall(output)))


def missing_versions(expected: list[str], output: str) -> list[str]:
    """Every expected version that no interpreter in the session reported.

    Matches exactly, as the Connect Python check does, so ``3.12`` does not stand
    in for ``3.12.11``.
    """
    found = set(found_versions(output))
    return [version for version in expected if version not in found]
