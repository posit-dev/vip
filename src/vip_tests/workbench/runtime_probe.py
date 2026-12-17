"""In-session probes for the R and Python versions a Workbench session can run.

On Kubernetes, Workbench takes R and Python from the session image rather than
from a New Session selector, so the checks run inside the session: every
interpreter under the Posit install layout (``/opt/R``, ``/opt/python``) plus the
one on ``PATH`` reports its version. Kept apart from ``test_runtime_versions.py``
(which carries the pytest-bdd ``@scenario``) so they can be unit tested without a
browser; see ``selftests/test_workbench_runtime_probe.py``.
"""

from __future__ import annotations

import re


def _version_probe(globs: list[str], path_names: list[str]) -> str:
    """One console line that runs each matching interpreter with --version."""
    found = ", ".join(f"Sys.glob('{g}')" for g in globs)
    on_path = ", ".join(f"'{n}'" for n in path_names)
    return (
        f"cat(paste(unique(unlist(lapply(unique(c({found}, unname(Sys.which(c({on_path}))))), "
        "function(p) if (nzchar(p) && file.exists(p)) tryCatch(system2(p, '--version', "
        "stdout = TRUE, stderr = TRUE), error = function(e) character()) else character()))), "
        "collapse = ';'))"
    )


PYTHON_VERSIONS_R_EXPR = _version_probe(["/opt/python/*/bin/python3"], ["python3", "python"])
R_VERSIONS_R_EXPR = _version_probe(["/opt/R/*/bin/R"], ["R"])

# The whole version token, so a prerelease such as 3.14.0rc1 never matches 3.14.0.
_PYTHON = re.compile(r"Python (\d+\.\d+\.\d+[^\s;]*)")
_R = re.compile(r"R version (\d+\.\d+\.\d+[^\s;]*)")


def found_versions(output: str, language: str = "python") -> list[str]:
    """The distinct ``X.Y.Z`` versions of *language* in the probe output, sorted."""
    pattern = _R if language == "r" else _PYTHON
    return sorted(set(pattern.findall(output)))


def missing_versions(expected: list[str], output: str, language: str = "python") -> list[str]:
    """Every expected version that no interpreter in the session reported.

    Matches exactly, as the Connect checks do, so ``4.4`` does not stand in for
    ``4.4.3``.
    """
    found = set(found_versions(output, language))
    return [version for version in expected if version not in found]
