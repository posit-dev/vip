"""Shell command and result parsing for the Workbench Quarto PDF render check.

Kept out of ``test_quarto_pdf.py`` so a selftest can import it: that module is a
pytest-bdd step file and cannot be imported from inside a test.

The check renders a small document with ``pdf-engine: lualatex`` as the signed-in
user, with the user's own home directory and TeX settings. LuaLaTeX writes its font
cache under the TeX tree, so a TinyTeX install that only root can write to fails
the render for every other user.
"""

from __future__ import annotations

import base64
import re
import shlex

QMD_NAME = "vip-quarto-pdf.qmd"
PDF_NAME = "vip-quarto-pdf.pdf"
LOG_NAME = "render.log"

QMD_SOURCE = """---
title: "VIP Quarto PDF check"
format:
  pdf:
    pdf-engine: lualatex
---

Rendered by VIP to check that a Workbench user can build a PDF with LuaLaTeX.
"""

# Exit codes of the render command, one per outcome, so the caller dispatches on
# the code and never on the output text (the ExecError message quotes the whole
# command, which contains every tag).
EXIT_NO_QUARTO = 41
EXIT_NO_TEX = 42
EXIT_NO_WORKDIR = 43
EXIT_RENDER_FAILED = 44

# Lines of render.log echoed back when the render fails. The IDE readback shows a
# bounded window, so the log is cut to its tail; the full file stays in the session.
LOG_TAIL_LINES = 40

_BYTES = re.compile(r"VIP_PDF_BYTES=(\d+)")
_EXIT = re.compile(r"exited with status (\d+): ?(.*)", re.DOTALL)

_SCRIPT = (
    "command -v quarto >/dev/null 2>&1 || { echo VIP_NO_QUARTO; exit %(no_quarto)d; }; "
    "TEX=0; command -v lualatex >/dev/null 2>&1 && TEX=1; "
    'for p in "$HOME"/.TinyTeX/bin/*/lualatex "$HOME"/Library/TinyTeX/bin/*/lualatex; '
    'do [ -x "$p" ] && TEX=1; done; '
    '[ "$TEX" = 1 ] || { echo VIP_NO_TEX; exit %(no_tex)d; }; '
    'D=$(mktemp -d "$HOME/vip-quarto-pdf.XXXXXX") '
    "|| { echo VIP_NO_WORKDIR; exit %(no_workdir)d; }; "
    'cd "$D" && printf %%s %(qmd_b64)s | base64 -d > %(qmd)s; '
    "RC=0; quarto render %(qmd)s > %(log)s 2>&1 || RC=$?; "
    'if [ "$RC" = 0 ] && [ -s %(pdf)s ]; then '
    'echo "VIP_PDF_BYTES=$(wc -c < %(pdf)s | tr -d \' \')"; cd "$HOME"; rm -rf "$D"; exit 0; fi; '
    'echo "VIP_RENDER_FAILED rc=$RC log=$D/%(log)s"; tail -n %(tail)d %(log)s; '
    'find "$D" -mindepth 1 ! -name %(log)s -delete 2>/dev/null; exit %(failed)d'
)


def render_command() -> str:
    """Return the shell command that renders the check document and reports the result.

    It runs under ``sh -c`` so the glob and ``$(...)`` behave the same whatever shell
    the user's terminal runs. Outcomes, by exit code:

    - 0: the PDF exists and is not empty; ``VIP_PDF_BYTES=<n>`` is echoed and the
      working directory is removed.
    - ``EXIT_NO_QUARTO`` / ``EXIT_NO_TEX``: the session has no Quarto, or no LuaLaTeX on
      ``PATH`` or in a per-user TinyTeX, so there is nothing to render with.
    - ``EXIT_NO_WORKDIR``: the home directory is not writable, which is an environment
      problem the check cannot see past.
    - ``EXIT_RENDER_FAILED``: Quarto ran and did not produce a PDF. The tail of the
      render log is echoed, and only ``render.log`` is kept, in a ``vip-quarto-pdf.*``
      directory under the home directory, so the failure can be read afterwards.

    No TeX or cache setting is passed to Quarto: the point is to use the user's own.
    """
    script = _SCRIPT % {
        "no_quarto": EXIT_NO_QUARTO,
        "no_tex": EXIT_NO_TEX,
        "no_workdir": EXIT_NO_WORKDIR,
        "failed": EXIT_RENDER_FAILED,
        "qmd_b64": base64.b64encode(QMD_SOURCE.encode()).decode("ascii"),
        "qmd": QMD_NAME,
        "pdf": PDF_NAME,
        "log": LOG_NAME,
        "tail": LOG_TAIL_LINES,
    }
    return f"sh -c {shlex.quote(script)}"


def exit_status(message: str) -> tuple[int | None, str]:
    """Split a ``terminal_run`` ExecError message into (exit code, captured output).

    The code is ``None`` when the error is not a non-zero exit (a timeout, say).
    """
    m = _EXIT.search(message)
    if not m:
        return None, message
    return int(m.group(1)), m.group(2).strip()


def pdf_bytes(output: str) -> int | None:
    """The PDF size the render command reported, or ``None`` if it reported none."""
    m = _BYTES.search(output)
    return int(m.group(1)) if m else None
