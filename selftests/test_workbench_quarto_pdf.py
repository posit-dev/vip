"""Tests for the Workbench Quarto PDF render command and result parsing."""

from __future__ import annotations

import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from vip_tests.workbench.quarto_pdf import (
    EXIT_NO_QUARTO,
    EXIT_NO_TEX,
    EXIT_RENDER_FAILED,
    LOG_NAME,
    PDF_NAME,
    QMD_SOURCE,
    exit_status,
    pdf_bytes,
    render_command,
)

_posix_shell = pytest.mark.skipif(
    sys.platform == "win32", reason="runs the render command in a POSIX shell"
)

# Utilities the render command and the stubs call. They are linked into a private
# directory so the tests never see a Quarto or TeX install on the host.
_TOOLS = ("sh", "env", "mktemp", "base64", "wc", "tr", "tail", "find", "rm", "cat")


def _stub(directory: Path, name: str, body: str) -> None:
    path = directory / name
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _tools_dir(tmp_path: Path) -> Path:
    tools = tmp_path / "tools"
    tools.mkdir(exist_ok=True)
    for name in _TOOLS:
        link = tools / name
        if not link.exists():
            link.symlink_to(shutil.which(name) or f"/bin/{name}")
    return tools


def _run(tmp_path: Path, bin_dir: Path) -> tuple[subprocess.CompletedProcess[str], Path]:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {"HOME": str(home), "PATH": f"{bin_dir}:{_tools_dir(tmp_path)}"}
    result = subprocess.run(
        render_command(),
        shell=True,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return result, home


def _bin(tmp_path: Path, *, quarto: str | None, lualatex: bool = True) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    if quarto is not None:
        _stub(bin_dir, "quarto", quarto)
    if lualatex:
        _stub(bin_dir, "lualatex", "exit 0\n")
    return bin_dir


_RENDER_OK = f'printf "%%PDF-1.5 fake" > {PDF_NAME}\necho rendering\n'
_RENDER_FAIL = 'echo "luaotfload | load : no writeable cache path, quiting"\nexit 1\n'


@_posix_shell
class TestRenderCommand:
    def test_success_reports_size_and_removes_workdir(self, tmp_path):
        result, home = _run(tmp_path, _bin(tmp_path, quarto=_RENDER_OK))
        assert result.returncode == 0, result.stdout + result.stderr
        assert pdf_bytes(result.stdout) == len("%PDF-1.5 fake")
        assert list(home.iterdir()) == []

    def test_render_failure_exits_with_failure_code_and_keeps_only_log(self, tmp_path):
        result, home = _run(tmp_path, _bin(tmp_path, quarto=_RENDER_FAIL))
        assert result.returncode == EXIT_RENDER_FAILED
        assert "no writeable cache path" in result.stdout
        [workdir] = list(home.iterdir())
        assert [p.name for p in workdir.iterdir()] == [LOG_NAME]

    def test_zero_exit_without_pdf_is_a_failure(self, tmp_path):
        result, _ = _run(tmp_path, _bin(tmp_path, quarto="exit 0\n"))
        assert result.returncode == EXIT_RENDER_FAILED

    def test_empty_pdf_is_a_failure(self, tmp_path):
        result, _ = _run(tmp_path, _bin(tmp_path, quarto=f": > {PDF_NAME}\n"))
        assert result.returncode == EXIT_RENDER_FAILED

    def test_no_quarto(self, tmp_path):
        result, _ = _run(tmp_path, _bin(tmp_path, quarto=None))
        assert result.returncode == EXIT_NO_QUARTO

    def test_no_tex(self, tmp_path):
        result, _ = _run(tmp_path, _bin(tmp_path, quarto=_RENDER_OK, lualatex=False))
        assert result.returncode == EXIT_NO_TEX

    def test_per_user_tinytex_counts_as_tex(self, tmp_path):
        bin_dir = _bin(tmp_path, quarto=_RENDER_OK, lualatex=False)
        tinytex = tmp_path / "home" / ".TinyTeX" / "bin" / "x86_64-linux"
        tinytex.mkdir(parents=True)
        _stub(tinytex, "lualatex", "exit 0\n")
        result, _ = _run(tmp_path, bin_dir)
        assert result.returncode == 0, result.stdout

    def test_renders_with_the_users_own_settings(self, tmp_path):
        # The stub dumps its environment outside the work directory, which is removed.
        stub = f'env > "{tmp_path}/seen.env"\nprintf "%%PDF" > {PDF_NAME}\n'
        home = tmp_path / "home"
        result, _ = _run(tmp_path, _bin(tmp_path, quarto=stub))
        assert result.returncode == 0
        seen = (tmp_path / "seen.env").read_text(encoding="utf-8")
        assert "TEXMF" not in seen
        assert str(home) in seen

    def test_document_asks_for_lualatex(self):
        assert "format:" in QMD_SOURCE
        assert "pdf-engine: lualatex" in QMD_SOURCE


class TestParsing:
    def test_exit_status_splits_code_and_output(self):
        msg = "terminal_run: command 'x' exited with status 44: VIP_RENDER_FAILED rc=1\nlog tail"
        assert exit_status(msg) == (44, "VIP_RENDER_FAILED rc=1\nlog tail")

    def test_exit_status_none_for_timeout(self):
        assert exit_status("terminal_run timed out after 5ms")[0] is None

    def test_pdf_bytes(self):
        assert pdf_bytes("noise\nVIP_PDF_BYTES=4656\n") == 4656
        assert pdf_bytes("nothing") is None
