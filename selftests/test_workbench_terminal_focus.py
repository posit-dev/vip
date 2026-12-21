"""Terminal focus and editor-close helpers in vip_tests.workbench.exec, driven by a fake page."""

from __future__ import annotations

import pytest

from vip_tests.workbench import exec as exec_mod


class _Keyboard:
    def __init__(self, log):
        self._log = log

    def press(self, key):
        self._log.append(("press", key))


class _Locator:
    def __init__(self, page, selector):
        self._page = page
        self._selector = selector

    @property
    def last(self):
        return self

    def wait_for(self, state, timeout):
        self._page.log.append(("wait_for", self._selector))

    def fill(self, text):
        self._page.log.append(("fill", text))

    def press(self, key):
        self._page.log.append(("locator-press", key))

    def focus(self):
        self._page.log.append(("focus", self._selector))
        self._page.focus_calls += 1


class _FakePage:
    def __init__(self, platform="Linux x86_64", focused_after=1):
        self.platform = platform
        self.focused_after = focused_after
        self.focus_calls = 0
        self.log: list[tuple] = []
        self.keyboard = _Keyboard(self.log)

    def evaluate(self, script, arg=None):
        if script == "navigator.platform":
            return self.platform
        return self.focus_calls >= self.focused_after

    def locator(self, selector):
        return _Locator(self, selector)

    def wait_for_timeout(self, ms):
        pass

    def get_by_role(self, *args, **kwargs):  # used by _focus_explorer
        return _Locator(self, "explorer")


@pytest.fixture(autouse=True)
def _no_playwright_expect(monkeypatch):
    monkeypatch.setattr(exec_mod, "expect", lambda locator: _Visible())


class _Visible:
    def to_be_visible(self, timeout=None):
        return None


def test_modifier_is_control_on_linux_and_meta_on_mac():
    assert exec_mod._modifier_key(_FakePage("Linux x86_64")) == "Control"
    assert exec_mod._modifier_key(_FakePage("MacIntel")) == "Meta"


def test_close_editor_uses_the_platform_modifier():
    linux, mac = _FakePage("Linux x86_64"), _FakePage("MacIntel")
    exec_mod._close_active_editor(linux)
    exec_mod._close_active_editor(mac)
    assert ("press", "Control+W") in linux.log
    assert ("press", "Meta+W") in mac.log


def test_palette_command_opens_with_the_platform_shortcut_and_runs_the_command():
    page = _FakePage("Linux x86_64")
    exec_mod._run_palette_command(page, "Terminal: Focus Terminal")
    assert page.log[0] == ("press", "Control+Shift+P")
    assert ("fill", ">Terminal: Focus Terminal") in page.log
    assert ("locator-press", "Enter") in page.log


def test_focus_terminal_dismisses_overlays_then_focuses_and_checks():
    page = _FakePage(focused_after=1)
    exec_mod._focus_terminal(page)
    presses = [entry for entry in page.log if entry[0] == "press"]
    assert presses[:2] == [("press", "Escape"), ("press", "Escape")]
    assert page.focus_calls == 1


def test_focus_terminal_retries_until_the_input_holds_focus():
    page = _FakePage(focused_after=3)
    exec_mod._focus_terminal(page)
    assert page.focus_calls == 3


def test_focus_terminal_reports_a_command_that_could_not_be_delivered():
    page = _FakePage(focused_after=99)
    with pytest.raises(exec_mod.ExecError, match="was not delivered"):
        exec_mod._focus_terminal(page)
    assert page.focus_calls == 3


def test_vscode_delivery_confirmed_when_the_capture_file_opens(monkeypatch):
    opened = []
    monkeypatch.setattr(
        exec_mod, "_open_file_in_vscode_editor", lambda p, f, timeout=0: opened.append(f)
    )
    monkeypatch.setattr(exec_mod, "_read_vscode_editor_text", lambda p, timeout=0: "")
    monkeypatch.setattr(exec_mod, "_close_active_editor", lambda p: None)
    exec_mod._confirm_vscode_delivery(_FakePage(), "/tmp/vip_term_x.txt", window_s=5)
    assert opened == ["/tmp/vip_term_x.txt"]


def test_vscode_delivery_failure_is_reported_as_not_delivered(monkeypatch):
    def _missing(page, path, timeout=0):
        raise RuntimeError("no such file")

    monkeypatch.setattr(exec_mod, "_open_file_in_vscode_editor", _missing)
    monkeypatch.setattr(exec_mod.time, "sleep", lambda s: None)
    page = _FakePage()
    with pytest.raises(exec_mod.ExecError, match="was not delivered"):
        exec_mod._confirm_vscode_delivery(page, "/tmp/vip_term_x.txt", window_s=0)
    assert ("press", "Escape") in page.log


def test_retry_clears_the_input_line_before_retyping(monkeypatch):
    page = _FakePage()
    typed = []
    monkeypatch.setattr(exec_mod, "_deliver_terminal_line", lambda p, ti, line: typed.append(line))
    exec_mod._send_terminal_line(page, "echo hi", 1_000, retry=True)
    exec_mod._send_terminal_line(page, "echo hi", 1_000, retry=False)
    assert typed == ["echo hi", "echo hi"]
    pressed = [e[1] for e in page.log if e[0] == "locator-press"]
    assert pressed.count("Control+C") == 1
    assert pressed[-1] == "Enter"
