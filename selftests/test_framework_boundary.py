"""Guards the framework/test-layer boundary: ``vip`` must not import ``vip_tests``."""

from __future__ import annotations

import subprocess
import sys


def _loaded_vip_tests(module: str) -> list[str]:
    code = (
        "import sys; import " + module + "; "
        "print('\\n'.join(sorted(m for m in sys.modules "
        "if m == 'vip_tests' or m.startswith('vip_tests.'))))"
    )
    out = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=120,
    )
    return out.stdout.split()


def test_cleanup_command_does_not_import_vip_tests():
    assert _loaded_vip_tests("vip.cli.cleanup") == []


def test_workbench_ui_does_not_import_vip_tests():
    assert _loaded_vip_tests("vip.workbench_ui") == []


def test_workbench_pages_does_not_import_vip_tests():
    assert _loaded_vip_tests("vip.clients.workbench_pages") == []
