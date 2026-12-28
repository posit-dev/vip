"""Selftests for the workbench.exec pure-logic helpers.

These tests cover the deterministic, Playwright-free functions extracted from
``src/vip_tests/workbench/exec.py``:

- ``_wrap_r_expr`` / ``_wrap_python_expr_inline`` — marker-bracketed expression fencing
- ``_extract_between_markers`` — output extraction between UUID sentinels
- ``_make_sentinels`` — UUID sentinel format validation
- ``_detect_ide`` — IDE detection from page DOM selectors
- Routing in ``file_exists`` and ``read_file`` per detected IDE
- Error-path behavior (missing start/end markers)

No live Workbench deployment or Playwright browser is required.
"""

from __future__ import annotations

import re
import shutil
import stat
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

import vip_tests.workbench.exec as exec_mod
from vip_tests.workbench.exec import (
    ExecError,
    _console_submit_diagnostics,
    _deliver_console_line,
    _deliver_terminal_line,
    _detect_ide,
    _extract_between_markers,
    _make_sentinels,
    _normalize_console_text,
    _parse_done_marker,
    _read_file_r_expr,
    _split_marker,
    _submit_console_line,
    _wrap_python_expr_inline,
    _wrap_r_expr,
    ensure_positron_console,
    file_exists,
    read_file,
)
from vip_tests.workbench.pages import PositronSession, RStudioSession, VSCodeSession

# ---------------------------------------------------------------------------
# _make_sentinels
# ---------------------------------------------------------------------------


class TestMakeSentinels:
    def test_returns_two_strings(self):
        start, end = _make_sentinels()
        assert isinstance(start, str)
        assert isinstance(end, str)

    def test_start_has_vip_start_prefix(self):
        start, _ = _make_sentinels()
        assert start.startswith("<<VIP-START-")
        assert start.endswith(">>")

    def test_end_has_vip_end_prefix(self):
        _, end = _make_sentinels()
        assert end.startswith("<<VIP-END-")
        assert end.endswith(">>")

    def test_unique_per_call(self):
        s1, e1 = _make_sentinels()
        s2, e2 = _make_sentinels()
        assert s1 != s2
        assert e1 != e2

    def test_hex_uid_in_sentinel(self):
        start, end = _make_sentinels()
        # extract the uid portion: <<VIP-START-{uid}>>
        uid_from_start = start[len("<<VIP-START-") : -2]
        uid_from_end = end[len("<<VIP-END-") : -2]
        assert uid_from_start == uid_from_end, "start and end should share the same UUID"
        # uid must be a 32-char hex string (uuid4.hex)
        assert re.fullmatch(r"[0-9a-f]{32}", uid_from_start), (
            f"expected 32-char hex, got {uid_from_start!r}"
        )


# ---------------------------------------------------------------------------
# _wrap_r_expr
# ---------------------------------------------------------------------------


class TestWrapRExpr:
    def test_full_marker_not_contiguous_in_source(self):
        """The full marker must NOT appear contiguously in the typed source.

        Consoles echo typed input back into the same pane we read output from.
        If the literal marker appeared in the echo, the readiness wait and
        ``_extract_between_markers`` would match the echoed command instead of
        its output (the regression that captured ``'\\n"); 1 + 1; cat("\\n'``).
        """
        start, end = "<<VIP-START-abc>>", "<<VIP-END-abc>>"
        result = _wrap_r_expr("1 + 1", start, end)
        assert start not in result
        assert end not in result

    def test_marker_halves_present(self):
        start, end = "<<VIP-START-abc>>", "<<VIP-END-abc>>"
        result = _wrap_r_expr("1 + 1", start, end)
        for half in (*_split_marker(start), *_split_marker(end)):
            assert half in result

    def test_contains_expression(self):
        start, end = "<<VIP-START-abc>>", "<<VIP-END-abc>>"
        expr = "Sys.time()"
        result = _wrap_r_expr(expr, start, end)
        assert expr in result

    def test_single_line_output(self):
        """Wrapped expression must not span multiple unbalanced lines.

        The RStudio console input is a single-line widget; the result should
        be expressible as a semicolon-chained statement (no raw newlines that
        would prematurely submit the expression).
        """
        start, end = "<<VIP-START-abc>>", "<<VIP-END-abc>>"
        result = _wrap_r_expr("1 + 1", start, end)
        # Must contain no unescaped newlines outside of string literals
        # (the escaped \n inside the cat strings is fine and expected)
        assert "\n" not in result

    def test_markers_wrap_expression(self):
        start, end = "<<VIP-START-abc>>", "<<VIP-END-abc>>"
        result = _wrap_r_expr("1 + 1", start, end)
        # Start marker (first half) should appear before the expression, which
        # in turn appears before the end marker.
        s1, _ = _split_marker(start)
        e1, _ = _split_marker(end)
        assert result.index(s1) < result.index("1 + 1") < result.index(e1)

    def test_double_quotes_in_expr_inline(self):
        start, end = "<<VIP-START-abc>>", "<<VIP-END-abc>>"
        expr = 'print("hello")'
        result = _wrap_r_expr(expr, start, end)
        # Expression is inlined as-is (no escaping); double quotes appear in the result
        assert expr in result


# ---------------------------------------------------------------------------
# _wrap_python_expr_inline
# ---------------------------------------------------------------------------


class TestWrapPythonExprInline:
    def test_single_line(self):
        """Inline wrapping is one line so IPython runs it on a single Enter."""
        start, end = "<<VIP-START-abc>>", "<<VIP-END-abc>>"
        result = _wrap_python_expr_inline("print(open('/tmp/x').read())", start, end)
        assert len(result.splitlines()) == 1

    def test_full_marker_not_contiguous_in_source(self):
        start, end = "<<VIP-START-abc>>", "<<VIP-END-abc>>"
        result = _wrap_python_expr_inline("1 + 1", start, end)
        assert start not in result
        assert end not in result

    def test_marker_halves_and_expression_present(self):
        start, end = "<<VIP-START-abc>>", "<<VIP-END-abc>>"
        expr = "import os; print(os.path.exists('/tmp/x'))"
        result = _wrap_python_expr_inline(expr, start, end)
        assert expr in result
        for half in (*_split_marker(start), *_split_marker(end)):
            assert half in result


# ---------------------------------------------------------------------------
# _extract_between_markers
# ---------------------------------------------------------------------------


class TestExtractBetweenMarkers:
    def test_basic_extraction(self):
        start, end = "<<S>>", "<<E>>"
        text = "garbage<<S>>\nhello world\n<<E>>more garbage"
        assert _extract_between_markers(text, start, end) == "hello world"

    def test_strips_surrounding_whitespace(self):
        start, end = "<<S>>", "<<E>>"
        text = "<<S>>  \n  value  \n  <<E>>"
        assert _extract_between_markers(text, start, end) == "value"

    def test_empty_content_between_markers(self):
        start, end = "<<S>>", "<<E>>"
        text = "<<S>><<E>>"
        assert _extract_between_markers(text, start, end) == ""

    def test_multi_line_content(self):
        start, end = "<<S>>", "<<E>>"
        text = "<<S>>\nline 1\nline 2\n<<E>>"
        result = _extract_between_markers(text, start, end)
        assert "line 1" in result
        assert "line 2" in result

    def test_raises_on_missing_start_marker(self):
        with pytest.raises(ExecError, match="Start marker"):
            _extract_between_markers("no markers here", "<<S>>", "<<E>>")

    def test_raises_on_missing_end_marker(self):
        with pytest.raises(ExecError, match="End marker"):
            _extract_between_markers("<<S>>content but no end", "<<S>>", "<<E>>")

    def test_uses_first_start_marker(self):
        """When start marker appears twice, extraction uses the first occurrence."""
        start, end = "<<S>>", "<<E>>"
        text = "<<S>>first<<E>>noise<<S>>second<<E>>"
        result = _extract_between_markers(text, start, end)
        assert result == "first"

    def test_full_round_trip_r(self):
        """Simulates the pane: the echoed command followed by the real output.

        Regression guard: because the wrapped command's markers are split, the
        echoed input must NOT contain a full contiguous marker, so extraction
        keys off the executed output (``[1] 2``) rather than the echo.
        """
        start, end = _make_sentinels()
        wrapped = _wrap_r_expr("1 + 1", start, end)
        # Echo of the typed command, then the executed output between markers.
        simulated_output = f"> {wrapped}\n{start}\n[1] 2\n{end}\n> "
        result = _extract_between_markers(simulated_output, start, end)
        assert result == "[1] 2"

    def test_full_round_trip_python(self):
        """Simulates what the cell output would contain for a Python eval."""
        start, end = _make_sentinels()
        simulated_output = f"{start}\n42\n{end}"
        result = _extract_between_markers(simulated_output, start, end)
        assert result == "42"


# ---------------------------------------------------------------------------
# _parse_done_marker
# ---------------------------------------------------------------------------


class TestParseDoneMarker:
    def test_returns_none_when_marker_absent(self):
        """Command still running: no marker line yet, regardless of content."""
        assert _parse_done_marker("some partial output", "VIP_DONE_abc") is None

    def test_parses_success_exit_code(self):
        content = "hello\nworld\nVIP_DONE_abc:0"
        result = _parse_done_marker(content, "VIP_DONE_abc")
        assert result == ("hello\nworld", 0)

    def test_parses_nonzero_exit_code(self):
        """Regression guard for #439: marker is now written even on failure."""
        content = "fatal: destination path 'x' already exists\nVIP_DONE_abc:128"
        result = _parse_done_marker(content, "VIP_DONE_abc")
        assert result == ("fatal: destination path 'x' already exists", 128)

    def test_marker_line_removed_from_output(self):
        content = "line1\nVIP_DONE_abc:1\nline2"
        output, exit_code = _parse_done_marker(content, "VIP_DONE_abc")
        assert "VIP_DONE_abc" not in output
        assert "line1" in output
        assert "line2" in output
        assert exit_code == 1

    def test_empty_output_between_marker(self):
        content = "VIP_DONE_abc:0"
        assert _parse_done_marker(content, "VIP_DONE_abc") == ("", 0)

    def test_does_not_match_different_marker(self):
        """A different run's marker must not be mistaken for this one."""
        content = "output\nVIP_DONE_other:0"
        assert _parse_done_marker(content, "VIP_DONE_abc") is None

    def test_marker_glued_to_output_with_no_trailing_newline(self):
        """Cmd's last line lacking a trailing newline glues the marker onto
        it (`>>` appends raw bytes with no separator); the glued-on leading
        text is real output and must be kept, not dropped.
        """
        content = "foobar" + "VIP_DONE_abc:0"
        assert _parse_done_marker(content, "VIP_DONE_abc") == ("foobar", 0)

    def test_returns_none_for_non_digit_suffix(self):
        """A marker line whose exit-code suffix isn't purely digits yet (a
        partial write mid-poll) must be treated as still-running, not raise.
        """
        content = "VIP_DONE_abc:"
        assert _parse_done_marker(content, "VIP_DONE_abc") is None

    def test_raw_exit_code_parses_but_quoted_does_not(self):
        """Regression guard: R's auto-print wraps a bare (un-cat'd) character
        result in a trailing closing quote, turning ``...:0`` into ``...:0"``.
        The raw form must parse as exit 0; the quoted form must be treated as
        still-running rather than silently misparsed. This is why
        ``_read_file_r_expr`` wraps its read expression in ``cat()`` -- so the
        marker line R's console echoes back is always the raw form.
        """
        raw = "hello\nVIP_DONE_abc:0"
        quoted = 'hello\nVIP_DONE_abc:0"'
        assert _parse_done_marker(raw, "VIP_DONE_abc") == ("hello", 0)
        assert _parse_done_marker(quoted, "VIP_DONE_abc") is None


# ---------------------------------------------------------------------------
# _read_file_r_expr
# ---------------------------------------------------------------------------


class TestReadFileRExpr:
    def test_wraps_read_in_cat(self):
        """The read expression must be cat()'d, not left as a bare/auto-printed
        expression -- R's console auto-print wraps a bare character result in
        quotes and escapes embedded newlines as literal ``\\n``, which broke
        the done-marker exit-code parse (see TestParseDoneMarker above).
        """
        expr = _read_file_r_expr("/tmp/foo.txt")
        assert expr.startswith("cat(")
        assert "readLines(" in expr
        assert "paste(" in expr

    def test_embeds_path(self):
        expr = _read_file_r_expr("/tmp/vip_term_abc.txt")
        assert '"/tmp/vip_term_abc.txt"' in expr

    @pytest.mark.skipif(shutil.which("R") is None, reason="needs R")
    def test_a_missing_file_still_prints_the_end_marker(self, tmp_path):
        """An R error drops the rest of the typed line, so a readback that runs before the
        shell creates the capture file must not raise one.
        """
        line = exec_mod._wrap_r_expr(
            _read_file_r_expr((tmp_path / "none.txt").as_posix()), "<<S-1234>>", "<<E-1234>>"
        )
        done = subprocess.run(
            ["R", "--interactive", "--vanilla", "--quiet", "--no-readline"],
            input=line + "\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        assert _extract_between_markers(done.stdout, "<<S-1234>>", "<<E-1234>>") == ""

    def test_guards_against_a_file_that_does_not_exist_yet(self):
        assert 'if (file.exists("/tmp/a.txt"))' in _read_file_r_expr("/tmp/a.txt")


# ---------------------------------------------------------------------------
# _detect_ide
# ---------------------------------------------------------------------------


def _make_page_mock(present_selectors: set[str]) -> MagicMock:
    """Return a MagicMock page whose locator().count() reflects *present_selectors*.

    Any selector in *present_selectors* returns count() == 1; others return 0.
    """
    page = MagicMock()

    def locator_side_effect(selector):
        loc = MagicMock()
        loc.count.return_value = 1 if selector in present_selectors else 0
        return loc

    page.locator.side_effect = locator_side_effect
    return page


class TestDetectIde:
    def test_rstudio_detected(self):
        page = _make_page_mock({RStudioSession.CONTAINER})
        assert _detect_ide(page) == "rstudio"

    def test_positron_detected_even_with_monaco(self):
        """Positron renders .monaco-workbench AND .positron-console; must win over vscode."""
        page = _make_page_mock({PositronSession.CONSOLE_PANEL, VSCodeSession.WORKBENCH})
        assert _detect_ide(page) == "positron"

    def test_positron_detected_via_variables_pane_without_console(self):
        """Positron opens without an auto-started console (issue #477): the console
        panel is absent on the Welcome page, but ``.positron-variables`` is always
        present, so detection must not depend on a running console.
        """
        page = _make_page_mock({PositronSession.VARIABLES_PANE, VSCodeSession.WORKBENCH})
        assert _detect_ide(page) == "positron"

    def test_vscode_detected_without_positron_console(self):
        page = _make_page_mock({VSCodeSession.WORKBENCH})
        assert _detect_ide(page) == "vscode"

    def test_unknown_when_nothing_present(self):
        page = _make_page_mock(set())
        assert _detect_ide(page) == "unknown"


# ---------------------------------------------------------------------------
# ensure_positron_console
# ---------------------------------------------------------------------------


class _FakeKeyboard:
    def __init__(self, raises=False):
        self.pressed: list[str] = []
        self._raises = raises

    def press(self, key):
        if self._raises:
            raise RuntimeError("keyboard detached")
        self.pressed.append(key)


class _EnsureFakeLocator:
    """Locator whose count()/click() reflect the parent fake page's state."""

    def __init__(self, page, selector):
        self._page = page
        self._selector = selector

    @property
    def first(self):
        return self

    def nth(self, index):
        return self

    def text_content(self, timeout=None):
        # Interpreter rows report an R label so ensure_positron_console's
        # R-preference selects a row on the first grace poll (these tests
        # exercise the start/select/render flow, not language routing).
        if self._selector == PositronSession.INTERPRETER_QUICKPICK_ROW:
            return "R 4.5.2" if self.count() >= 1 else ""
        return ""

    def count(self):
        p = self._page
        if self._selector == PositronSession.CONSOLE_PANEL:
            if p.has_console_panel:
                return 1
            return 1 if (p.interpreter_selected and p.console_renders) else 0
        if self._selector == PositronSession.START_CONSOLE_BUTTON:
            return 1 if p.has_start_button else 0
        if self._selector == PositronSession.INTERPRETER_QUICKPICK_ROW:
            if p.quickpick_after is None:
                return 0
            return 1 if p.polls >= p.quickpick_after else 0
        return 0

    def click(self, timeout=None):
        if self._selector == PositronSession.START_CONSOLE_BUTTON:
            self._page.start_clicked += 1
        elif self._selector == PositronSession.INTERPRETER_QUICKPICK_ROW:
            if self._page.row_click_raises:
                raise RuntimeError("row detached")
            self._page.rows_clicked += 1
            self._page.interpreter_selected = True


class _EnsureFakePage:
    """Scriptable fake Positron page for ensure_positron_console tests.

    - ``has_console_panel``: a console is already running.
    - ``has_start_button``: the "Start New Console Session" button is present.
    - ``quickpick_after``: number of poll cycles before the interpreter quickpick
      populates (``None`` = never, i.e. no interpreter resolves).
    - ``console_renders``: whether the console appears after selecting an interpreter.
    """

    def __init__(
        self,
        *,
        has_console_panel=False,
        has_start_button=True,
        quickpick_after=0,
        console_renders=True,
        row_click_raises=False,
        keyboard_raises=False,
    ):
        self.has_console_panel = has_console_panel
        self.has_start_button = has_start_button
        self.quickpick_after = quickpick_after
        self.console_renders = console_renders
        self.row_click_raises = row_click_raises
        self.polls = 0
        self.interpreter_selected = False
        self.start_clicked = 0
        self.rows_clicked = 0
        self.keyboard = _FakeKeyboard(raises=keyboard_raises)

    def locator(self, selector):
        return _EnsureFakeLocator(self, selector)

    def wait_for_timeout(self, ms):
        self.polls += 1


class TestEnsurePositronConsole:
    def test_returns_true_without_clicking_when_console_already_running(self):
        page = _EnsureFakePage(has_console_panel=True)
        assert ensure_positron_console(page) is True
        assert page.start_clicked == 0

    def test_returns_false_when_no_start_button(self):
        page = _EnsureFakePage(has_console_panel=False, has_start_button=False)
        assert ensure_positron_console(page) is False

    def test_starts_console_when_quickpick_populates_asynchronously(self):
        """Interpreter discovery lags the Start click (~10s live). ensure must
        poll the quickpick, then select an interpreter and confirm the console.
        """
        page = _EnsureFakePage(quickpick_after=2, console_renders=True)
        assert ensure_positron_console(page, timeout=10_000) is True
        assert page.start_clicked == 1
        assert page.rows_clicked == 1
        assert page.interpreter_selected is True

    def test_returns_false_when_no_interpreter_resolves(self):
        """Genuinely no interpreter available: quickpick never populates → False
        (caller decides on an accurate skip, not a misleading 'not installed').
        """
        page = _EnsureFakePage(quickpick_after=None)
        assert ensure_positron_console(page, timeout=3_000) is False
        assert page.rows_clicked == 0

    def test_returns_false_when_console_never_renders_after_select(self):
        page = _EnsureFakePage(quickpick_after=0, console_renders=False)
        assert ensure_positron_console(page, timeout=3_000) is False
        assert page.interpreter_selected is True

    def test_never_raises_when_both_row_click_and_enter_fail(self):
        """Honour the "never raises" contract: if selecting the interpreter row
        fails AND the Enter keyboard fallback also raises, return False.
        """
        page = _EnsureFakePage(
            quickpick_after=0,
            console_renders=False,
            row_click_raises=True,
            keyboard_raises=True,
        )
        assert ensure_positron_console(page, timeout=2_000) is False

    def test_total_wait_bounded_by_timeout(self):
        """The poll budget is SHARED across discovery + render, so total waits
        never exceed ~timeout (not ~2x). Interpreter resolves after 2 polls but
        the console never renders; with timeout=5000ms / 1000ms poll the total
        wait cycles must stay <= 5 (a per-loop budget would allow ~7).
        """
        page = _EnsureFakePage(quickpick_after=2, console_renders=False)
        assert ensure_positron_console(page, timeout=5_000) is False
        assert page.polls <= 5


# ---------------------------------------------------------------------------
# Routing in file_exists
# ---------------------------------------------------------------------------


class TestFileExistsRouting:
    def test_rstudio_calls_rstudio_eval(self, monkeypatch):
        page = MagicMock()
        monkeypatch.setattr(exec_mod, "_detect_ide", lambda p: "rstudio")
        mock_rstudio_eval = MagicMock(return_value="TRUE")
        mock_positron_eval_r = MagicMock()
        mock_positron_eval_python = MagicMock()
        mock_editor_read = MagicMock()
        monkeypatch.setattr(exec_mod, "rstudio_eval", mock_rstudio_eval)
        monkeypatch.setattr(exec_mod, "positron_eval_r", mock_positron_eval_r)
        monkeypatch.setattr(exec_mod, "positron_eval_python", mock_positron_eval_python)
        monkeypatch.setattr(exec_mod, "read_file_via_vscode_editor", mock_editor_read)

        result = file_exists(page, "/tmp/foo.txt", lang="r")

        assert result is True
        mock_rstudio_eval.assert_called_once()
        mock_positron_eval_r.assert_not_called()
        mock_positron_eval_python.assert_not_called()
        mock_editor_read.assert_not_called()

    def test_positron_r_calls_positron_eval_r(self, monkeypatch):
        page = MagicMock()
        monkeypatch.setattr(exec_mod, "_detect_ide", lambda p: "positron")
        # Positron routes by the started console's language, not the lang arg.
        monkeypatch.setattr(exec_mod, "_positron_console_language", lambda p, t: "r")
        mock_rstudio_eval = MagicMock()
        mock_positron_eval_r = MagicMock(return_value="TRUE")
        mock_positron_eval_python = MagicMock()
        mock_editor_read = MagicMock()
        monkeypatch.setattr(exec_mod, "rstudio_eval", mock_rstudio_eval)
        monkeypatch.setattr(exec_mod, "positron_eval_r", mock_positron_eval_r)
        monkeypatch.setattr(exec_mod, "positron_eval_python", mock_positron_eval_python)
        monkeypatch.setattr(exec_mod, "read_file_via_vscode_editor", mock_editor_read)

        result = file_exists(page, "/tmp/foo.txt")

        assert result is True
        mock_positron_eval_r.assert_called_once()
        mock_rstudio_eval.assert_not_called()
        mock_positron_eval_python.assert_not_called()
        mock_editor_read.assert_not_called()

    def test_positron_python_calls_positron_eval_python(self, monkeypatch):
        page = MagicMock()
        monkeypatch.setattr(exec_mod, "_detect_ide", lambda p: "positron")
        # Positron routes by the started console's language, not the lang arg.
        monkeypatch.setattr(exec_mod, "_positron_console_language", lambda p, t: "python")
        mock_rstudio_eval = MagicMock()
        mock_positron_eval_r = MagicMock()
        mock_positron_eval_python = MagicMock(return_value="True")
        mock_editor_read = MagicMock()
        monkeypatch.setattr(exec_mod, "rstudio_eval", mock_rstudio_eval)
        monkeypatch.setattr(exec_mod, "positron_eval_r", mock_positron_eval_r)
        monkeypatch.setattr(exec_mod, "positron_eval_python", mock_positron_eval_python)
        monkeypatch.setattr(exec_mod, "read_file_via_vscode_editor", mock_editor_read)

        result = file_exists(page, "/tmp/foo.txt")

        assert result is True
        mock_positron_eval_python.assert_called_once()
        mock_rstudio_eval.assert_not_called()
        mock_positron_eval_r.assert_not_called()
        mock_editor_read.assert_not_called()

    def test_vscode_uses_terminal_run(self, monkeypatch):
        """VS Code file_exists routes through terminal_run (no console eval)."""
        page = MagicMock()
        monkeypatch.setattr(exec_mod, "_detect_ide", lambda p: "vscode")
        mock_rstudio_eval = MagicMock()
        mock_positron_eval_r = MagicMock()
        mock_positron_eval_python = MagicMock()
        mock_editor_read = MagicMock()
        mock_terminal_run = MagicMock(return_value="VIP_EXISTS")
        monkeypatch.setattr(exec_mod, "rstudio_eval", mock_rstudio_eval)
        monkeypatch.setattr(exec_mod, "positron_eval_r", mock_positron_eval_r)
        monkeypatch.setattr(exec_mod, "positron_eval_python", mock_positron_eval_python)
        monkeypatch.setattr(exec_mod, "read_file_via_vscode_editor", mock_editor_read)
        monkeypatch.setattr(exec_mod, "terminal_run", mock_terminal_run)

        result = file_exists(page, "/tmp/foo.txt", lang="python")

        assert result is True
        mock_terminal_run.assert_called_once()
        mock_rstudio_eval.assert_not_called()
        mock_positron_eval_r.assert_not_called()
        mock_positron_eval_python.assert_not_called()
        mock_editor_read.assert_not_called()

    def test_vscode_returns_false_when_missing(self, monkeypatch):
        """VS Code file_exists returns False when VIP_MISSING is in terminal output."""
        page = MagicMock()
        monkeypatch.setattr(exec_mod, "_detect_ide", lambda p: "vscode")
        mock_terminal_run = MagicMock(return_value="VIP_MISSING")
        monkeypatch.setattr(exec_mod, "terminal_run", mock_terminal_run)

        result = file_exists(page, "/tmp/nonexistent.txt", lang="python")

        assert result is False


# ---------------------------------------------------------------------------
# Routing in read_file
# ---------------------------------------------------------------------------


class TestReadFileRouting:
    def test_rstudio_calls_rstudio_eval(self, monkeypatch):
        page = MagicMock()
        monkeypatch.setattr(exec_mod, "_detect_ide", lambda p: "rstudio")
        # cat()'d output is raw -- no "[1]" index, no quoting -- so the mock
        # return value here is the *raw* form, not R's auto-printed form.
        mock_rstudio_eval = MagicMock(return_value="hello world")
        mock_positron_eval_r = MagicMock()
        mock_positron_eval_python = MagicMock()
        mock_editor_read = MagicMock()
        monkeypatch.setattr(exec_mod, "rstudio_eval", mock_rstudio_eval)
        monkeypatch.setattr(exec_mod, "positron_eval_r", mock_positron_eval_r)
        monkeypatch.setattr(exec_mod, "positron_eval_python", mock_positron_eval_python)
        monkeypatch.setattr(exec_mod, "read_file_via_vscode_editor", mock_editor_read)

        result = read_file(page, "/tmp/foo.txt", lang="r")

        assert result == "hello world"
        rstudio_expr = mock_rstudio_eval.call_args[0][1]
        assert rstudio_expr.startswith("cat(")  # not a bare auto-printed expr
        mock_rstudio_eval.assert_called_once()
        mock_positron_eval_r.assert_not_called()
        mock_positron_eval_python.assert_not_called()
        mock_editor_read.assert_not_called()

    def test_positron_r_calls_positron_eval_r(self, monkeypatch):
        page = MagicMock()
        monkeypatch.setattr(exec_mod, "_detect_ide", lambda p: "positron")
        # Positron routes by the started console's language, not the lang arg.
        monkeypatch.setattr(exec_mod, "_positron_console_language", lambda p, t: "r")
        mock_rstudio_eval = MagicMock()
        # cat()'d output is raw -- no "[1]" index, no quoting.
        mock_positron_eval_r = MagicMock(return_value="file contents")
        mock_positron_eval_python = MagicMock()
        mock_editor_read = MagicMock()
        monkeypatch.setattr(exec_mod, "rstudio_eval", mock_rstudio_eval)
        monkeypatch.setattr(exec_mod, "positron_eval_r", mock_positron_eval_r)
        monkeypatch.setattr(exec_mod, "positron_eval_python", mock_positron_eval_python)
        monkeypatch.setattr(exec_mod, "read_file_via_vscode_editor", mock_editor_read)

        result = read_file(page, "/tmp/foo.txt")

        assert result == "file contents"
        positron_expr = mock_positron_eval_r.call_args[0][1]
        assert positron_expr.startswith("cat(")  # not a bare auto-printed expr
        mock_positron_eval_r.assert_called_once()
        mock_rstudio_eval.assert_not_called()
        mock_positron_eval_python.assert_not_called()
        mock_editor_read.assert_not_called()

    def test_positron_python_calls_positron_eval_python(self, monkeypatch):
        page = MagicMock()
        monkeypatch.setattr(exec_mod, "_detect_ide", lambda p: "positron")
        # Positron routes by the started console's language, not the lang arg.
        monkeypatch.setattr(exec_mod, "_positron_console_language", lambda p, t: "python")
        mock_rstudio_eval = MagicMock()
        mock_positron_eval_r = MagicMock()
        mock_positron_eval_python = MagicMock(return_value="python file contents")
        mock_editor_read = MagicMock()
        monkeypatch.setattr(exec_mod, "rstudio_eval", mock_rstudio_eval)
        monkeypatch.setattr(exec_mod, "positron_eval_r", mock_positron_eval_r)
        monkeypatch.setattr(exec_mod, "positron_eval_python", mock_positron_eval_python)
        monkeypatch.setattr(exec_mod, "read_file_via_vscode_editor", mock_editor_read)

        result = read_file(page, "/tmp/foo.txt")

        assert result == "python file contents"
        mock_positron_eval_python.assert_called_once()
        mock_rstudio_eval.assert_not_called()
        mock_positron_eval_r.assert_not_called()
        mock_editor_read.assert_not_called()

    def test_vscode_calls_editor_read(self, monkeypatch):
        """VS Code read_file routes to read_file_via_vscode_editor (no console eval)."""
        page = MagicMock()
        monkeypatch.setattr(exec_mod, "_detect_ide", lambda p: "vscode")
        mock_rstudio_eval = MagicMock()
        mock_positron_eval_r = MagicMock()
        mock_positron_eval_python = MagicMock()
        mock_editor_read = MagicMock(return_value="vscode file contents")
        monkeypatch.setattr(exec_mod, "rstudio_eval", mock_rstudio_eval)
        monkeypatch.setattr(exec_mod, "positron_eval_r", mock_positron_eval_r)
        monkeypatch.setattr(exec_mod, "positron_eval_python", mock_positron_eval_python)
        monkeypatch.setattr(exec_mod, "read_file_via_vscode_editor", mock_editor_read)

        result = read_file(page, "/tmp/foo.txt", lang="python")

        assert result == "vscode file contents"
        mock_editor_read.assert_called_once()
        mock_rstudio_eval.assert_not_called()
        mock_positron_eval_r.assert_not_called()
        mock_positron_eval_python.assert_not_called()

    def test_vscode_read_ignores_lang_parameter(self, monkeypatch):
        """VS Code read_file uses editor-open regardless of lang."""
        page = MagicMock()
        monkeypatch.setattr(exec_mod, "_detect_ide", lambda p: "vscode")
        mock_editor_read = MagicMock(return_value="editor contents")
        mock_rstudio_eval = MagicMock()
        monkeypatch.setattr(exec_mod, "read_file_via_vscode_editor", mock_editor_read)
        monkeypatch.setattr(exec_mod, "rstudio_eval", mock_rstudio_eval)

        result_r = read_file(page, "/tmp/foo.txt", lang="r")
        result_py = read_file(page, "/tmp/foo.txt", lang="python")

        assert result_r == "editor contents"
        assert result_py == "editor contents"
        assert mock_editor_read.call_count == 2
        mock_rstudio_eval.assert_not_called()


# ---------------------------------------------------------------------------
# _visible_terminal_input
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _positron_console_state_label / _positron_wedged_state_detail (issue #390)
# ---------------------------------------------------------------------------


class TestPositronConsoleStateLabel:
    """``_positron_console_state_label`` must be a safe, best-effort read: it
    is polled on every terminal_run iteration, so it can never raise, and its
    absence must mean "unknown", not "ready" (see the caveat in its
    docstring -- a healthy console was never directly observed in the
    investigation, only a permanently-"Starting" one).
    """

    def test_returns_stripped_text_when_present(self):
        page = MagicMock()
        page.locator.return_value.first.count.return_value = 1
        page.locator.return_value.first.text_content.return_value = "  Starting  "

        assert exec_mod._positron_console_state_label(page) == "Starting"

    def test_returns_none_when_element_absent(self):
        page = MagicMock()
        page.locator.return_value.first.count.return_value = 0

        assert exec_mod._positron_console_state_label(page) is None

    def test_returns_none_when_text_content_empty(self):
        page = MagicMock()
        page.locator.return_value.first.count.return_value = 1
        page.locator.return_value.first.text_content.return_value = ""

        assert exec_mod._positron_console_state_label(page) is None

    def test_never_raises_on_detached_node(self):
        """A detached element or closed page must not turn a diagnostic read
        into a new failure mode -- swallow and report "unknown".
        """
        page = MagicMock()
        page.locator.side_effect = RuntimeError("page closed")

        assert exec_mod._positron_console_state_label(page) is None

    def test_scoped_under_console_panel(self):
        """The selector must be scoped under CONSOLE_PANEL, not the bare
        class name -- ``.state-label`` alone is not distinctive enough.
        """
        page = MagicMock()
        page.locator.return_value.first.count.return_value = 0

        exec_mod._positron_console_state_label(page)

        selector = page.locator.call_args[0][0]
        assert PositronSession.CONSOLE_PANEL in selector
        assert PositronSession.STATE_LABEL in selector


class TestPositronWedgedStateDetail:
    def test_empty_when_no_label(self, monkeypatch):
        monkeypatch.setattr(exec_mod, "_positron_console_state_label", lambda p: None)

        assert exec_mod._positron_wedged_state_detail(MagicMock()) == ""

    def test_includes_label_text_when_present(self, monkeypatch):
        monkeypatch.setattr(exec_mod, "_positron_console_state_label", lambda p: "Starting")

        detail = exec_mod._positron_wedged_state_detail(MagicMock())

        assert "'Starting'" in detail


class TestVisibleTerminalInput:
    """A session may hold more than one terminal (VS Code's Python extension
    spawns one to activate a venv), so the input must be resolved by the
    ``:visible`` filter + ``.last`` -- a bare ``.xterm-helper-textarea`` locator
    matches multiple elements and trips Playwright strict mode on click/type.
    """

    def test_filters_to_visible_and_last(self):
        from vip_tests.workbench.exec import _visible_terminal_input
        from vip_tests.workbench.pages import VSCodeSession

        page = MagicMock()
        _visible_terminal_input(page)

        selector = page.locator.call_args[0][0]
        assert selector == f"{VSCodeSession.TERMINAL_INPUT}:visible"
        # ``.last`` is what disambiguates a transient two-terminal tie.
        assert page.locator.return_value.last is _visible_terminal_input(page)


# ---------------------------------------------------------------------------
# terminal_run
# ---------------------------------------------------------------------------


class _FixedUUID:
    hex = "deadbeef"


class TestTerminalRun:
    """Regression coverage for #439: fast-failing commands must raise
    ExecError immediately with the real output, not a generic timeout.
    """

    def _patch_common(self, monkeypatch, ide="rstudio"):
        monkeypatch.setattr(exec_mod, "_detect_ide", lambda p: ide)
        monkeypatch.setattr(exec_mod, "_ensure_terminal_open", lambda p, timeout=30_000: None)
        monkeypatch.setattr(exec_mod, "_focus_terminal", lambda p, timeout=30_000: None)
        monkeypatch.setattr(exec_mod, "_confirm_vscode_delivery", lambda p, f, window_s=0: None)
        monkeypatch.setattr(
            exec_mod, "_confirm_positron_delivery", lambda p, f, window_s=None: None
        )
        monkeypatch.setattr(exec_mod.uuid, "uuid4", _FixedUUID)

    @staticmethod
    def _typed_cmd(page):
        """The command string terminal_run sent to the (visible) terminal.

        Delivery goes through ``_deliver_terminal_line``, which prefers one
        atomic ``page.keyboard.insert_text`` and only falls back to keystroke
        typing on the ``.last`` child mock (``_visible_terminal_input`` returns
        ``page.locator(...).last``, so ``.type()`` lands there rather than on
        ``page.locator.return_value``). Read whichever mechanism was used.
        """
        if page.keyboard.insert_text.call_args is not None:
            return page.keyboard.insert_text.call_args[0][0]
        return page.locator.return_value.last.type.call_args[0][0]

    def test_writes_done_marker_unconditionally(self, monkeypatch):
        """The marker must be appended with ``;`` so it is written even when
        *cmd* fails -- ``&&`` silently drops it on non-zero exit (#439).
        """
        self._patch_common(monkeypatch)
        monkeypatch.setattr(
            exec_mod, "read_file", MagicMock(return_value="ok\nVIP_DONE_deadbeef:0")
        )
        page = MagicMock()

        exec_mod.terminal_run(page, "false", timeout=1_000)

        typed_cmd = self._typed_cmd(page)
        assert "&&" not in typed_cmd
        # rc is captured once ($?) then written to both the output file and the
        # one-line sentinel file, so the marker is always recorded even on
        # failure (the #439 guarantee).
        assert "rc=$?" in typed_cmd
        assert 'echo "VIP_DONE_deadbeef:$rc" >> ' in typed_cmd
        assert 'echo "VIP_DONE_deadbeef:$rc" >| ' in typed_cmd

    def test_returns_output_on_success(self, monkeypatch):
        self._patch_common(monkeypatch)
        monkeypatch.setattr(
            exec_mod, "read_file", MagicMock(return_value="hello\nVIP_DONE_deadbeef:0")
        )
        page = MagicMock()

        result = exec_mod.terminal_run(page, "echo hello", timeout=1_000)

        assert result == "hello"

    def test_wraps_cmd_in_subshell_before_redirect(self, monkeypatch):
        """*cmd* must be grouped in ``( ... )`` before the ``> tmpfile`` redirect.

        Regression guard: an ``||``/``&&`` inside *cmd* would otherwise bind the
        redirect to only its last operand, so a short-circuited command (e.g.
        ``command -v python3 || command -v python``) sends its output to the
        visible terminal instead of the capture file -- terminal_run then returns
        "" with exit 0 and the caller builds an empty ``'' -m venv`` invocation.
        """
        self._patch_common(monkeypatch)
        monkeypatch.setattr(
            exec_mod, "read_file", MagicMock(return_value="/usr/bin/python3\nVIP_DONE_deadbeef:0")
        )
        page = MagicMock()

        exec_mod.terminal_run(page, "command -v python3 || command -v python", timeout=1_000)

        typed_cmd = self._typed_cmd(page)
        assert (
            "EXIT; command -v python3 || command -v python ) >| /tmp/vip_term_deadbeef.txt 2>&1;"
            in (typed_cmd)
        )

    def test_raises_exec_error_immediately_on_nonzero_exit(self, monkeypatch):
        """Fast failure must surface as an immediate ExecError with the real
        output, not a 120s timeout with the output discarded.
        """
        self._patch_common(monkeypatch)
        error_output = "fatal: destination path 'repo' already exists"
        mock_read_file = MagicMock(return_value=f"{error_output}\nVIP_DONE_deadbeef:128")
        monkeypatch.setattr(exec_mod, "read_file", mock_read_file)
        page = MagicMock()

        with pytest.raises(ExecError, match="128") as excinfo:
            exec_mod.terminal_run(page, "git clone ...", timeout=1_000)

        assert error_output in str(excinfo.value)
        # Must not have looped until timeout -- a single poll is enough.
        mock_read_file.assert_called_once()

    def test_still_times_out_when_marker_never_appears(self, monkeypatch):
        """A genuinely hung command (no marker at all) still times out."""
        self._patch_common(monkeypatch)
        monkeypatch.setattr(exec_mod, "read_file", MagicMock(return_value="still running..."))
        monkeypatch.setattr(exec_mod.time, "sleep", lambda s: None)
        page = MagicMock()

        with pytest.raises(ExecError, match="timed out"):
            exec_mod.terminal_run(page, "sleep 999", timeout=10)

    def test_timeout_reports_last_readback_content(self, monkeypatch):
        """A timeout must quote what the capture file actually held.

        Whether the command never started, is still running, or finished while
        the readback failed are three different bugs, and the bare
        "timed out ... waiting for done marker" message cannot tell them apart --
        which is why the CI flake it reports has recurred unchanged. Readback
        succeeding with partial output proves the command started, so that
        content has to survive into the message.
        """
        self._patch_common(monkeypatch)
        monkeypatch.setattr(exec_mod, "read_file", MagicMock(return_value="Cloning into 'repo'..."))
        monkeypatch.setattr(exec_mod.time, "sleep", lambda s: None)
        page = MagicMock()

        with pytest.raises(ExecError) as excinfo:
            exec_mod.terminal_run(page, "git clone ...", timeout=10)

        msg = str(excinfo.value)
        assert "timed out" in msg
        assert "Cloning into 'repo'..." in msg

    def test_timeout_reports_empty_capture_file(self, monkeypatch):
        """A readable but empty capture file means the command never started.

        Distinct from a partial-output timeout: the console is fine and the file
        exists, so the typed command never reached the terminal -- pointing at
        input delivery rather than at the command or the budget.
        """
        self._patch_common(monkeypatch)
        monkeypatch.setattr(exec_mod, "read_file", MagicMock(return_value="   "))
        monkeypatch.setattr(exec_mod.time, "sleep", lambda s: None)
        page = MagicMock()

        with pytest.raises(ExecError) as excinfo:
            exec_mod.terminal_run(page, "git clone ...", timeout=10)

        msg = str(excinfo.value)
        assert "read back empty" in msg
        assert "never to have started" in msg

    def test_timeout_reports_when_no_readback_ever_succeeded(self, monkeypatch):
        """A timeout where every readback failed must say so, and say why.

        This is the opposite diagnosis to a partial-output timeout: the console
        never became usable, so the capture file was never read at all and the
        command's own progress is unknown. Reporting the last readback error
        distinguishes it instead of blaming the command.
        """
        self._patch_common(monkeypatch, ide="positron")
        monkeypatch.setattr(
            exec_mod,
            "read_file",
            MagicMock(side_effect=ExecError("console not ready")),
        )
        monkeypatch.setattr(exec_mod, "_positron_console_state_label", lambda p: None)
        monkeypatch.setattr(exec_mod.time, "sleep", lambda s: None)
        page = MagicMock()

        with pytest.raises(ExecError) as excinfo:
            exec_mod.terminal_run(page, "git clone ...", timeout=10)

        msg = str(excinfo.value)
        assert "timed out" in msg
        assert "never read back successfully" in msg
        assert "console not ready" in msg

    def test_positron_attempt_timeout_is_capped(self, monkeypatch):
        """Positron attempts must be capped to _POSITRON_READBACK_ATTEMPT_MS,
        not handed the outer loop's entire remaining budget: read_file's
        Positron path blocks for its whole timeout before giving up, so one
        unresponsive attempt would otherwise starve every retry this loop is
        meant to make (issue #390).
        """
        self._patch_common(monkeypatch, ide="positron")
        monkeypatch.setattr(exec_mod, "_positron_console_state_label", lambda p: None)
        mock_read_file = MagicMock(return_value="ok\nVIP_DONE_deadbeef:0")
        monkeypatch.setattr(exec_mod, "read_file", mock_read_file)
        page = MagicMock()

        # timeout is far larger than _POSITRON_READBACK_ATTEMPT_MS, so an
        # uncapped attempt would receive close to the full value.
        exec_mod.terminal_run(page, "echo ok", timeout=120_000)

        called_timeout = mock_read_file.call_args.kwargs["timeout"]
        assert called_timeout <= exec_mod._POSITRON_READBACK_ATTEMPT_MS

    def test_rstudio_attempt_timeout_is_not_capped(self, monkeypatch):
        """RStudio's console is ready immediately (no retry loop to protect),
        so its attempts must keep receiving the full remaining budget --
        the cap is Positron-specific.
        """
        self._patch_common(monkeypatch, ide="rstudio")
        mock_read_file = MagicMock(return_value="ok\nVIP_DONE_deadbeef:0")
        monkeypatch.setattr(exec_mod, "read_file", mock_read_file)
        page = MagicMock()

        exec_mod.terminal_run(page, "echo ok", timeout=120_000)

        called_timeout = mock_read_file.call_args.kwargs["timeout"]
        assert called_timeout > exec_mod._POSITRON_READBACK_ATTEMPT_MS

    def test_positron_never_polls_state_label_for_other_ides(self, monkeypatch):
        """The wedge check is Positron-specific; RStudio/VS Code must never
        even query the state label.
        """
        self._patch_common(monkeypatch, ide="rstudio")
        monkeypatch.setattr(
            exec_mod, "read_file", MagicMock(return_value="ok\nVIP_DONE_deadbeef:0")
        )
        mock_label = MagicMock(return_value=None)
        monkeypatch.setattr(exec_mod, "_positron_console_state_label", mock_label)
        page = MagicMock()

        exec_mod.terminal_run(page, "echo ok", timeout=1_000)

        mock_label.assert_not_called()

    class _SteppingClock:
        """A fake ``time.monotonic`` that advances by *step* seconds per call.

        terminal_run's Positron branch calls ``time.monotonic()`` several times
        per loop iteration (deadline check, remaining-budget calc, wedge-timer
        bookkeeping); a fixed step per call is enough to deterministically walk
        past the wedged threshold within a couple of iterations without relying
        on wall-clock time or ``time.sleep``.
        """

        def __init__(self, step=20.0):
            self._t = 0.0
            self._step = step

        def __call__(self):
            self._t += self._step
            return self._t

    def test_positron_fails_fast_when_console_stuck_starting(self, monkeypatch):
        """Regression coverage for issue #390: a console whose status label
        reads "Starting" for longer than _POSITRON_WEDGED_THRESHOLD_S must
        raise a specific, actionable ExecError well before the full timeout
        elapses, instead of silently consuming the whole budget.
        """
        self._patch_common(monkeypatch, ide="positron")
        monkeypatch.setattr(exec_mod, "read_file", MagicMock(return_value="still starting..."))
        monkeypatch.setattr(exec_mod, "_positron_console_state_label", lambda p: "Starting")
        monkeypatch.setattr(exec_mod.time, "sleep", lambda s: None)
        monkeypatch.setattr(exec_mod.time, "monotonic", self._SteppingClock(step=20.0))
        page = MagicMock()

        # A timeout far larger than _POSITRON_WEDGED_THRESHOLD_S: if the wedge
        # check did not fire, this would either loop for a very long time
        # (real timeout) or raise the generic "timed out" ExecError instead.
        with pytest.raises(ExecError, match="wedged") as excinfo:
            exec_mod.terminal_run(page, "git clone ...", timeout=600_000)

        assert "Starting" in str(excinfo.value)
        assert "390" in str(excinfo.value)

    def test_positron_state_label_none_does_not_trigger_wedge_detection(self, monkeypatch):
        """A console whose status label is absent/unreadable (an older
        Positron build, or a genuinely healthy session where the investigation
        never observed the label at all) must fall back to today's behavior --
        the plain timeout -- rather than being treated as wedged.
        """
        self._patch_common(monkeypatch, ide="positron")
        monkeypatch.setattr(exec_mod, "read_file", MagicMock(return_value="still running..."))
        monkeypatch.setattr(exec_mod, "_positron_console_state_label", lambda p: None)
        monkeypatch.setattr(exec_mod.time, "sleep", lambda s: None)
        page = MagicMock()

        with pytest.raises(ExecError, match="timed out") as excinfo:
            exec_mod.terminal_run(page, "sleep 999", timeout=10)

        assert "wedged" not in str(excinfo.value)

    def test_positron_wedge_timer_resets_when_label_changes(self, monkeypatch):
        """A status label that moves off "Starting" (even transiently) must
        reset the wedge timer -- only a *continuous* "Starting" reading is
        evidence of a hang, not a single slow poll.
        """
        self._patch_common(monkeypatch, ide="positron")
        monkeypatch.setattr(exec_mod, "read_file", MagicMock(return_value="still running..."))
        # Alternate between "Starting" and "Idle" on every call, so the
        # continuous-duration tracker never accumulates enough evidence to fire.
        labels = iter(["Starting", "Idle"] * 50)
        monkeypatch.setattr(
            exec_mod, "_positron_console_state_label", lambda p: next(labels, "Idle")
        )
        monkeypatch.setattr(exec_mod.time, "sleep", lambda s: None)
        monkeypatch.setattr(exec_mod.time, "monotonic", self._SteppingClock(step=20.0))
        page = MagicMock()

        with pytest.raises(ExecError, match="timed out") as excinfo:
            exec_mod.terminal_run(page, "sleep 999", timeout=600_000)

        assert "wedged" not in str(excinfo.value)

    def _patch_vscode(self, monkeypatch, content):
        """VS Code polls via editor-open/read/close instead of ``read_file``."""
        self._patch_common(monkeypatch, ide="vscode")
        monkeypatch.setattr(
            exec_mod, "_open_file_in_vscode_editor", lambda p, path, timeout=5_000: None
        )
        monkeypatch.setattr(exec_mod, "_close_active_editor", lambda p: None)
        mock_read = MagicMock(return_value=content)
        monkeypatch.setattr(exec_mod, "_read_vscode_editor_text", mock_read)
        return mock_read

    def test_writes_marker_to_sentinel_file(self, monkeypatch):
        """The marker is written to BOTH the output file and a one-line sentinel
        file. VS Code polls the sentinel to dodge Monaco's viewport
        virtualization (which can hide the marker on a long output file).
        """
        self._patch_common(monkeypatch)
        monkeypatch.setattr(
            exec_mod, "read_file", MagicMock(return_value="ok\nVIP_DONE_deadbeef:0")
        )
        page = MagicMock()

        exec_mod.terminal_run(page, "echo ok", timeout=1_000)

        typed_cmd = self._typed_cmd(page)
        assert "/tmp/vip_term_" in typed_cmd  # output file
        assert "/tmp/vip_done_" in typed_cmd  # one-line sentinel file

    def test_vscode_returns_output_on_success(self, monkeypatch):
        """The VS Code editor-open polling path has its own copy of the
        marker-parsing logic and must be covered independently of the
        RStudio/Positron ``read_file`` path exercised above.
        """
        self._patch_vscode(monkeypatch, "hello\nVIP_DONE_deadbeef:0")
        page = MagicMock()

        result = exec_mod.terminal_run(page, "echo hello", timeout=1_000)

        assert result == "hello"

    def test_vscode_raises_exec_error_immediately_on_nonzero_exit(self, monkeypatch):
        """Regression guard: the VS Code branch must also raise ExecError
        immediately on failure rather than looping until timeout (#439).
        """
        error_output = "fatal: destination path 'repo' already exists"
        mock_read = self._patch_vscode(monkeypatch, f"{error_output}\nVIP_DONE_deadbeef:128")
        page = MagicMock()

        with pytest.raises(ExecError, match="128") as excinfo:
            exec_mod.terminal_run(page, "git clone ...", timeout=1_000)

        assert error_output in str(excinfo.value)
        # A single poll suffices: the sentinel (donefile) read detects the
        # marker, then one more read fetches the output for the error message.
        # Two reads, not a timeout loop.
        assert mock_read.call_count == 2


# ---------------------------------------------------------------------------
# Console line delivery (issue: RStudio dropped the tail of a typed command)
# ---------------------------------------------------------------------------


class _AceFakeInput:
    """Ace-like console input that can lose the tail of keystroke-typed text.

    Models the two RStudio behaviours that broke ``rstudio_eval`` live: the
    console pane is an Ace editor, so per-keystroke typing can stop partway
    through a line and the editor's auto-close leaves its own pending closers
    to the right of the cursor; and its completion popup can consume the Enter
    that should have submitted the line.
    """

    def __init__(self, page):
        self._page = page

    def click(self, timeout=None):
        pass

    def focus(self, timeout=None):
        pass

    def is_visible(self, timeout=None):
        return True

    def count(self):
        # Stands in for both the Console tab and the console input; rstudio_eval
        # only asks whether the tab exists before clicking it.
        return 1

    def text_content(self, timeout=None):
        return self._page.line + self._page.helper_node_text

    def inner_text(self, timeout=None):
        return self.text_content()

    def type(self, text, **kwargs):
        self._page.deliveries.append(("type", text))
        drop = self._page.drop_tail_on_type.pop(0) if self._page.drop_tail_on_type else 0
        if drop:
            # Truncate, then append the auto-close pair Ace leaves behind for
            # the still-open quote and call paren (exactly what the live console
            # showed: 142 of 171 chars, then a stray `")`).
            self._page.line += text[:-drop] + '")'
        else:
            self._page.line += text

    def press(self, key, **kwargs):
        self._page.keyboard.press(key)


class _AceFakeKeyboard:
    def __init__(self, page):
        self._page = page

    def insert_text(self, text):
        self._page.deliveries.append(("insert", text))
        if self._page.insert_text_noop:
            return
        self._page.line += text

    def press(self, key):
        self._page.pressed.append(key)
        if key == "Enter":
            if self._page.first_enter_ms is None:
                self._page.first_enter_ms = self._page.clock_ms
            if self._page.swallow_enters > 0:
                self._page.swallow_enters -= 1
                return
            self._page.submitted.append(self._page.line)
            self._page.line = ""
        elif key == "Backspace":
            self._page.line = ""


class _AceFakePage:
    """Scriptable fake RStudio console page for delivery/submit tests.

    - ``insert_text_noop``: the editor ignores atomic ``insert_text`` entirely.
    - ``drop_tail_on_type``: per-``type()``-call count of trailing characters to
      lose (``[29, 0]`` = first typing attempt truncates, second lands intact).
    - ``swallow_enters``: how many Enter presses the completion popup eats.
    - ``helper_node_text``: text from Ace's hidden helper nodes, always present
      in the input's DOM text and never part of the command.
    """

    def __init__(
        self,
        *,
        insert_text_noop=False,
        drop_tail_on_type=None,
        swallow_enters=0,
        helper_node_text="",
    ):
        self.clock_ms = 0
        self.first_enter_ms: int | None = None
        self.insert_text_noop = insert_text_noop
        self.helper_node_text = helper_node_text
        self.drop_tail_on_type = list(drop_tail_on_type or [])
        self.swallow_enters = swallow_enters
        self.line = ""
        self.submitted: list[str] = []
        self.pressed: list[str] = []
        self.deliveries: list[tuple[str, str]] = []
        self.keyboard = _AceFakeKeyboard(self)
        self.input = _AceFakeInput(self)

    def locator(self, selector):
        return self.input

    def wait_for_timeout(self, ms):
        self.clock_ms += ms


class TestNormalizeConsoleText:
    def test_strips_ace_rendering_whitespace_at_the_edges(self):
        """Ace renders spaces as NBSP and soft-wraps long lines by inserting
        a newline that is not in the source. A newline landing at the very
        end of a rendered line has no counterpart to match against, so it
        must fully disappear, and a mid-line NBSP must still line up with
        the ordinary space at the same position in the source.
        """
        rendered = 'cat("a", "b")\n'  # noqa: RUF001 - NBSP is the Ace-rendered input under test
        assert _normalize_console_text(rendered) == _normalize_console_text('cat("a", "b")')

    def test_strips_zero_width_characters(self):
        assert _normalize_console_text("ab​c") == "abc"

    def test_detects_real_character_loss(self):
        assert _normalize_console_text('cat("45cbb")') != _normalize_console_text(
            'cat("45cbb0e569")'
        )

    def test_collapses_soft_wrap_indentation_to_a_single_space(self):
        """A single source space can land as a soft-wrap newline plus the
        continuation line's indentation. That whole run must collapse back
        to the one significant space the source actually has, or a long
        line would false-positive on every eval.
        """
        assert _normalize_console_text('cat("a \n    b")') == _normalize_console_text('cat("a b")')

    def test_detects_a_dropped_space_inside_a_literal(self):
        """The corruption this normalization exists to catch: a dropped
        space inside an R string literal is a different command, not a
        rendering artifact, and must compare as different.
        """
        assert _normalize_console_text('cat("a b")') != _normalize_console_text('cat("ab")')


class TestDeliverConsoleLine:
    LINE = 'cat("<<VIP-START-abc", "def>>\\n", sep=""); 1 + 1'

    def test_atomic_insert_is_tried_first_and_needs_no_retype(self):
        """A single insert_text carries the whole line, so the editor never sees
        the intermediate states its auto-close and completion popup react to.
        """
        page = _AceFakePage()
        note = _deliver_console_line(page, page.input, self.LINE)
        assert note == ""
        assert page.deliveries == [("insert", self.LINE)]
        assert page.line == self.LINE

    def test_falls_back_to_typing_when_insert_text_lands_nothing(self):
        page = _AceFakePage(insert_text_noop=True)
        note = _deliver_console_line(page, page.input, self.LINE)
        assert note == ""
        assert [kind for kind, _ in page.deliveries] == ["insert", "type"]
        assert page.line == self.LINE

    def test_retypes_when_the_line_lands_corrupted(self):
        """The live failure: the tail of the command never arrived and Ace's
        auto-close left a stray `")`. Verification must catch that and re-send
        rather than submitting a truncated command.
        """
        page = _AceFakePage(insert_text_noop=True, drop_tail_on_type=[29, 0])
        note = _deliver_console_line(page, page.input, self.LINE)
        assert note == ""
        assert page.line == self.LINE
        assert [kind for kind, _ in page.deliveries].count("type") == 2

    def test_returns_diagnostic_without_raising_when_never_verified(self):
        """Verification must only ever help: if the readback never matches, say
        so in a note and let the caller's marker assertion be the judge. Raising
        here would turn a console we simply cannot read into a hard failure.
        """
        page = _AceFakePage(insert_text_noop=True, drop_tail_on_type=[29] * 8)
        note = _deliver_console_line(page, page.input, self.LINE)
        assert note != ""
        assert "landed" in note
        assert str(len(self.LINE)) in note


class TestSubmitConsoleLine:
    def test_single_enter_on_a_responsive_console(self):
        page = _AceFakePage()
        page.line = "1 + 1"
        note = _submit_console_line(page, page.input, "1 + 1")
        assert note == ""
        assert page.submitted == ["1 + 1"]
        assert page.pressed == ["Enter"]

    def test_retries_enter_when_the_completion_popup_eats_it(self):
        """RStudio opens a path-completion popup on the quotes in the marker
        literals; while it is open Enter accepts the completion instead of
        submitting, leaving the command sitting in the input.
        """
        page = _AceFakePage(swallow_enters=1)
        page.line = "1 + 1"
        note = _submit_console_line(page, page.input, "1 + 1")
        assert note == ""
        assert page.submitted == ["1 + 1"]
        assert page.pressed == ["Enter", "Enter"]

    def test_reports_a_line_that_never_submits(self):
        page = _AceFakePage(swallow_enters=99)
        page.line = "1 + 1"
        note = _submit_console_line(page, page.input, "1 + 1")
        assert "not submitted" in note


class TestConsoleVerificationToleratesAceHelperNodes:
    """Ace keeps hidden helper nodes (a font-measurement node holding long runs
    of filler characters) inside its editor DOM, so the input is never textually
    equal to the command nor ever textually empty. Both checks must therefore
    ask "is the command present / gone", not "does the text match / is it empty",
    or every single eval would report a bogus mismatch and burn every retry.
    """

    ACE_JUNK = "X" * 512

    LINE = 'cat("<<VIP-START-abc", "def>>\\n", sep=""); 1 + 1'

    def test_delivery_verifies_despite_trailing_helper_text(self):
        page = _AceFakePage(helper_node_text=self.ACE_JUNK)
        note = _deliver_console_line(page, page.input, self.LINE)
        assert note == ""
        assert [kind for kind, _ in page.deliveries] == ["insert"]

    def test_submit_verifies_despite_trailing_helper_text(self):
        page = _AceFakePage(helper_node_text=self.ACE_JUNK)
        page.line = self.LINE
        note = _submit_console_line(page, page.input, self.LINE)
        assert note == ""
        assert page.pressed == ["Enter"]


class TestRstudioEvalErrorPath:
    def test_raises_execerror_not_raw_assertionerror_on_missing_marker(self, monkeypatch):
        """Playwright's expect() raises AssertionError, not TimeoutError, so the
        original ``except PlaywrightTimeoutError`` never fired and the failure
        surfaced as an 8KB console dump instead of the intended diagnosis.
        """

        def boom(*args, **kwargs):
            raise AssertionError("Locator expected to contain text ...")

        monkeypatch.setattr(
            exec_mod,
            "expect",
            lambda *a, **k: MagicMock(to_be_visible=lambda **kw: None, to_contain_text=boom),
        )
        page = _AceFakePage()
        with pytest.raises(ExecError) as excinfo:
            exec_mod.rstudio_eval(page, "1 + 1", timeout=100)
        assert "did not return the expected output" in str(excinfo.value)

    def test_error_message_carries_the_delivery_diagnostic(self, monkeypatch):
        """When the command demonstrably never landed intact, that fact belongs
        in the failure message — it is the difference between a one-line
        diagnosis and re-deriving it from a console dump.
        """

        def boom(*args, **kwargs):
            raise AssertionError("Locator expected to contain text ...")

        monkeypatch.setattr(
            exec_mod,
            "expect",
            lambda *a, **k: MagicMock(to_be_visible=lambda **kw: None, to_contain_text=boom),
        )
        page = _AceFakePage(insert_text_noop=True, drop_tail_on_type=[20] * 8)
        with pytest.raises(ExecError) as excinfo:
            exec_mod.rstudio_eval(page, "1 + 1", timeout=100)
        assert "landed" in str(excinfo.value)


class TestDeliverTerminalLine:
    LINE = "( git clone repo ) > /tmp/vip_term_x.txt 2>&1; rc=$?"

    def test_prefers_one_atomic_insert(self):
        """xterm.js relays a single input event to the PTY as one write, so the
        command cannot be torn apart mid-flight the way keystrokes can.
        """
        page = MagicMock()
        terminal_input = MagicMock()
        _deliver_terminal_line(page, terminal_input, self.LINE)
        page.keyboard.insert_text.assert_called_once_with(self.LINE)
        terminal_input.focus.assert_called_once()
        terminal_input.type.assert_not_called()

    def test_falls_back_to_typing_when_insert_text_is_unsupported(self):
        page = MagicMock()
        page.keyboard.insert_text.side_effect = RuntimeError("not supported")
        terminal_input = MagicMock()
        _deliver_terminal_line(page, terminal_input, self.LINE)
        terminal_input.type.assert_called_once_with(self.LINE)

    def test_never_resends(self):
        """Re-sending a shell command that may already have run would run it
        twice -- the ``destination path already exists`` failure class in #438.
        Delivery is one-shot by design; loss surfaces as a done-marker timeout.
        """
        page = MagicMock()
        terminal_input = MagicMock()
        _deliver_terminal_line(page, terminal_input, self.LINE)
        assert page.keyboard.insert_text.call_count == 1


class TestConsoleSubmitDiagnostics:
    """The submit-failure note has to answer why Enter was eaten, because the
    console dump cannot: live, a command landed intact and still refused to
    submit, and nothing in the report said where focus was or what was on top.
    """

    def test_reports_focus_and_visible_overlays(self):
        page = MagicMock()
        page.evaluate.return_value = {
            "active": "textarea.ace_text-input",
            "activeIsTextarea": True,
            "overlays": ["div#rstudio_popup.ace_autocomplete"],
        }
        note = _console_submit_diagnostics(page)
        assert "ace_text-input" in note
        assert "focusIsTextarea=True" in note
        assert "ace_autocomplete" in note

    def test_reports_when_focus_is_not_the_hidden_textarea(self):
        """If focus is not on Ace's textarea, Enter never reaches the editor at
        all -- a different cause from a popup stealing it, and the note must be
        able to tell them apart.
        """
        page = MagicMock()
        page.evaluate.return_value = {
            "active": "div#rstudio_console_input",
            "activeIsTextarea": False,
            "overlays": [],
        }
        note = _console_submit_diagnostics(page)
        assert "focusIsTextarea=False" in note
        assert "visibleOverlays=[]" in note

    def test_never_raises_when_evaluate_fails(self):
        page = MagicMock()
        page.evaluate.side_effect = RuntimeError("execution context destroyed")
        note = _console_submit_diagnostics(page)
        assert "unavailable" in note
        assert "RuntimeError" in note

    def test_reports_busy_state_and_whether_output_echoes_the_command(self):
        """Tells "never submitted" apart from "submitted but R is busy/silent"."""
        page = MagicMock()
        page.evaluate.return_value = {"active": "body", "activeIsTextarea": True, "overlays": []}
        page.locator.return_value.first.is_visible.return_value = True
        page.locator.return_value.text_content.return_value = "> 1 + 1\n> 1  +  1"
        note = _console_submit_diagnostics(page, "1 + 1")
        assert "rBusy=True" in note
        assert "outputMentionsCommand=2" in note

    def test_probe_failures_do_not_raise_or_drop_the_base_note(self):
        page = MagicMock()
        page.evaluate.return_value = {"active": "body", "activeIsTextarea": True, "overlays": []}
        page.locator.side_effect = RuntimeError("page closed")
        note = _console_submit_diagnostics(page, "1 + 1")
        assert "focusIsTextarea=True" in note
        assert "rBusy" not in note

    def test_submit_note_carries_the_diagnostics(self):
        page = _AceFakePage(swallow_enters=99)
        page.evaluate = MagicMock(
            return_value={"active": "body", "activeIsTextarea": False, "overlays": []}
        )
        page.line = "1 + 1"
        note = _submit_console_line(page, page.input, "1 + 1")
        assert "not submitted" in note
        assert "focusIsTextarea=False" in note


class _ConsoleLoc:
    """Locator stand-in for the console pane elements other than the input."""

    def __init__(self, page, selector):
        self._page = page
        self._selector = selector

    @property
    def first(self):
        return self

    def count(self):
        return 0

    def is_visible(self, timeout=None):
        if self._selector == "[id^='rstudio_tb_interruptr']":
            return self._page.clock_ms < self._page.busy_until_ms
        if self._selector == "#rstudio_console_output":
            return self._page.output_shown
        return True

    def text_content(self, timeout=None):
        if self._selector == "#rstudio_console_output" and self._page.output_echoes_line:
            return self._page.line
        return ""


class _ConsolePage(_AceFakePage):
    """Fake RStudio page with a busy Interrupt button and a reload that can unstick Enter.

    - ``busy_until_ms``: virtual time until which the Interrupt button shows.
    - ``stuck_until_reload``: Enter is ignored until ``reload()``;
      ``still_stuck_after_reload`` keeps it ignored afterwards too.
    - ``output_echoes_line``: the console output pane already contains the command.
    """

    def __init__(
        self,
        *,
        busy_until_ms=0,
        stuck_until_reload=False,
        still_stuck_after_reload=False,
        output_echoes_line=False,
    ):
        super().__init__(swallow_enters=10**6 if stuck_until_reload else 0)
        self.busy_until_ms = busy_until_ms
        self.still_stuck_after_reload = still_stuck_after_reload
        self.output_echoes_line = output_echoes_line
        self.output_shown = True
        self.reloads = 0

    def locator(self, selector):
        if selector == "#rstudio_console_input":
            return self.input
        return _ConsoleLoc(self, selector)

    def reload(self):
        self.reloads += 1
        self.line = ""
        self.swallow_enters = 10**6 if self.still_stuck_after_reload else 0


class TestConsoleReadiness:
    def test_ready_immediately_costs_one_poll_and_is_cached(self):
        page = _ConsolePage()
        assert exec_mod._wait_for_console_ready(page) is True
        assert page.clock_ms == 250
        assert exec_mod._wait_for_console_ready(page) is True
        assert page.clock_ms == 250

    def test_output_pane_not_shown_is_not_ready(self):
        page = _ConsolePage()
        page.output_shown = False
        assert exec_mod._wait_for_console_ready(page) is False

    def test_timeout_returns_false_after_the_cap_and_is_cached(self):
        page = _ConsolePage(busy_until_ms=10**9)
        assert exec_mod._wait_for_console_ready(page) is False
        assert 20_000 <= page.clock_ms <= 20_250
        spent = page.clock_ms
        assert exec_mod._wait_for_console_ready(page) is False
        assert page.clock_ms == spent

    def test_never_raises(self):
        page = MagicMock()
        page.locator.side_effect = RuntimeError("page closed")
        assert exec_mod._wait_for_console_ready(page) is False


def _patch_eval(monkeypatch, page):
    """Stub expect() so the end marker is "seen" only once a command was submitted."""

    def to_contain_text(*args, **kwargs):
        if not page.submitted:
            raise AssertionError("Locator expected to contain text ...")

    monkeypatch.setattr(
        exec_mod,
        "expect",
        lambda *a, **k: MagicMock(to_be_visible=lambda **kw: None, to_contain_text=to_contain_text),
    )
    monkeypatch.setattr(exec_mod, "_extract_between_markers", lambda *a, **k: "ok")


class TestRstudioEvalReadinessAndRecovery:
    def test_first_enter_waits_for_the_console_to_stop_being_busy(self, monkeypatch):
        page = _ConsolePage(busy_until_ms=3_000)
        _patch_eval(monkeypatch, page)
        assert exec_mod.rstudio_eval(page, "1 + 1") == "ok"
        assert page.first_enter_ms is not None
        assert page.first_enter_ms >= 3_000
        assert page.reloads == 0

    def test_readiness_timeout_still_proceeds(self, monkeypatch):
        page = _ConsolePage(busy_until_ms=10**9)
        _patch_eval(monkeypatch, page)
        assert exec_mod.rstudio_eval(page, "1 + 1") == "ok"
        assert page.first_enter_ms >= 20_000
        assert len(page.submitted) == 1

    def test_not_submitted_reloads_once_and_resends(self, monkeypatch):
        page = _ConsolePage(stuck_until_reload=True)
        _patch_eval(monkeypatch, page)
        assert exec_mod.rstudio_eval(page, "1 + 1") == "ok"
        assert page.reloads == 1
        assert len(page.submitted) == 1

    def test_still_stuck_after_reload_raises_with_diagnostics_after_one_reload(self, monkeypatch):
        page = _ConsolePage(stuck_until_reload=True, still_stuck_after_reload=True)
        page.evaluate = MagicMock(
            return_value={"active": "body", "activeIsTextarea": False, "overlays": []}
        )
        _patch_eval(monkeypatch, page)
        with pytest.raises(ExecError) as excinfo:
            exec_mod.rstudio_eval(page, "1 + 1")
        assert page.reloads == 1
        assert page.submitted == []
        assert "not submitted" in str(excinfo.value)
        assert "reloaded=True" in str(excinfo.value)

    def test_command_already_echoed_is_never_reloaded_or_resent(self, monkeypatch):
        page = _ConsolePage(stuck_until_reload=True, output_echoes_line=True)
        _patch_eval(monkeypatch, page)
        with pytest.raises(ExecError) as excinfo:
            exec_mod.rstudio_eval(page, "1 + 1")
        assert page.reloads == 0
        assert page.pressed.count("Enter") == 3
        assert "reloaded=False" in str(excinfo.value)

    def test_console_tab_is_clicked_only_when_the_input_is_hidden(self, monkeypatch):
        page = _ConsolePage()
        _patch_eval(monkeypatch, page)
        tab = MagicMock()
        tab.count.return_value = 1
        original = page.locator
        monkeypatch.setattr(
            page,
            "locator",
            lambda sel: tab if sel == "#rstudio_workbench_tab_console" else original(sel),
        )
        exec_mod.rstudio_eval(page, "1 + 1")
        tab.click.assert_not_called()


class TestConsoleSubmitEvidence:
    def test_reports_output_tail_input_state_dialogs_and_readiness(self):
        page = MagicMock()
        page.evaluate.return_value = {
            "active": "textarea.ace_text-input",
            "activeIsTextarea": True,
            "overlays": [],
            "dialogs": ["div.gwt-DialogBox"],
            "input": {
                "textarea": True,
                "disabled": False,
                "readOnly": True,
                "contenteditable": None,
            },
        }
        page.locator.return_value.first.is_visible.return_value = False
        page.locator.return_value.text_content.return_value = "a" * 395 + "ZZZZZ"
        page._vip_console_ready = False
        note = exec_mod._console_submit_diagnostics(page, "1 + 1")
        assert page.evaluate.call_args.args[1] == "#rstudio_console_input"
        assert "visibleDialogs=['div.gwt-DialogBox']" in note
        assert "'readOnly': True" in note
        assert "readyBeforeFirstEnter=False" in note
        assert "reloaded=False" in note
        assert "outputLen=400" in note
        assert "outputTail='" + "a" * 295 + "ZZZZZ'" in note
        assert "\n" not in note


class TestConsoleProbeTimeouts:
    """A missing output pane must not stall the failure path for Playwright's 30s default."""

    def test_diagnostics_read_the_output_pane_with_a_short_timeout(self):
        page = MagicMock()
        page.evaluate.return_value = {"active": "body", "activeIsTextarea": True, "overlays": []}
        page.locator.return_value.first.is_visible.return_value = False
        page.locator.return_value.text_content.return_value = "> 1 + 1"
        exec_mod._console_submit_diagnostics(page, "1 + 1")
        page.locator.return_value.text_content.assert_called_once_with(timeout=2000)

    def test_mentions_probe_reads_the_output_pane_with_a_short_timeout(self):
        page = MagicMock()
        page.locator.return_value.text_content.return_value = "> 1 + 1"
        assert exec_mod._console_output_mentions(page, "1 + 1") == 1
        page.locator.return_value.text_content.assert_called_once_with(timeout=2000)

    def test_busy_state_survives_an_unreadable_output_pane(self):
        page = MagicMock()
        page.evaluate.return_value = {"active": "body", "activeIsTextarea": True, "overlays": []}
        page.locator.return_value.first.is_visible.return_value = True
        page.locator.return_value.text_content.side_effect = TimeoutError("no output element")
        note = exec_mod._console_submit_diagnostics(page, "1 + 1")
        assert "rBusy=True" in note
        assert "outputLen" not in note


class TestVscodeDeliveryRetry:
    def _setup(self, monkeypatch, confirms):
        monkeypatch.setattr(exec_mod, "_detect_ide", lambda p: "vscode")
        monkeypatch.setattr(exec_mod, "_ensure_terminal_open", lambda p, timeout=30_000: False)
        monkeypatch.setattr(exec_mod, "_focus_terminal", lambda p, timeout=30_000, **kw: None)
        monkeypatch.setattr(exec_mod.uuid, "uuid4", _FixedUUID)
        delivered = []
        monkeypatch.setattr(
            exec_mod, "_deliver_terminal_line", lambda p, ti, line: delivered.append(line)
        )
        outcomes = iter(confirms)

        def confirm(page, tmpfile, window_s=0):
            if next(outcomes) == "miss":
                raise exec_mod.ExecError("not delivered")

        monkeypatch.setattr(exec_mod, "_confirm_vscode_delivery", confirm)
        monkeypatch.setattr(exec_mod, "_open_file_in_vscode_editor", lambda *a, **k: None)
        monkeypatch.setattr(
            exec_mod, "_read_vscode_editor_text", lambda *a, **k: "VIP_DONE_deadbeef:0"
        )
        monkeypatch.setattr(exec_mod, "_close_active_editor", lambda *a, **k: None)
        return delivered

    def test_a_missed_first_delivery_is_retyped_once_after_clearing_the_line(self, monkeypatch):
        delivered = self._setup(monkeypatch, ["miss", "ok"])
        page = MagicMock()
        exec_mod.terminal_run(page, "echo hi", timeout=1_000)
        assert len(delivered) == 2
        pressed = [c.args[0] for c in page.locator.return_value.last.press.call_args_list]
        assert "Control+U" in pressed

    def test_two_misses_raise_not_delivered(self, monkeypatch):
        delivered = self._setup(monkeypatch, ["miss", "miss"])
        with pytest.raises(exec_mod.ExecError, match="not delivered"):
            exec_mod.terminal_run(MagicMock(), "echo hi", timeout=1_000)
        assert len(delivered) == 2


class TestPositronDeliveryRetry:
    def _setup(self, monkeypatch, exists):
        monkeypatch.setattr(exec_mod, "_detect_ide", lambda p: "positron")
        monkeypatch.setattr(exec_mod, "_ensure_terminal_open", lambda p, timeout=30_000: False)
        monkeypatch.setattr(exec_mod, "_focus_terminal", lambda p, timeout=30_000, **kw: None)
        monkeypatch.setattr(exec_mod, "_positron_console_state_label", lambda p: None)
        monkeypatch.setattr(exec_mod.uuid, "uuid4", _FixedUUID)
        monkeypatch.setattr(exec_mod.time, "sleep", lambda s: None)
        delivered = []
        monkeypatch.setattr(
            exec_mod, "_deliver_terminal_line", lambda p, ti, line: delivered.append(line)
        )
        answers = iter(exists)
        monkeypatch.setattr(exec_mod, "file_exists", lambda *a, **k: next(answers))
        monkeypatch.setattr(
            exec_mod, "read_file", MagicMock(return_value="ok\nVIP_DONE_deadbeef:0")
        )
        return delivered

    def test_a_present_capture_file_means_one_delivery(self, monkeypatch):
        delivered = self._setup(monkeypatch, [True])
        exec_mod.terminal_run(MagicMock(), "echo hi", timeout=1_000)
        assert len(delivered) == 1

    def test_a_missing_capture_file_is_retyped_once_after_ctrl_c(self, monkeypatch):
        monkeypatch.setattr(exec_mod, "_POSITRON_DELIVERY_WINDOW_S", 0.0)
        delivered = self._setup(monkeypatch, [False, True])
        page = MagicMock()
        exec_mod.terminal_run(page, "echo hi", timeout=1_000)
        assert len(delivered) == 2
        pressed = [c.args[0] for c in page.locator.return_value.last.press.call_args_list]
        assert "Control+U" in pressed

    def test_two_misses_raise_not_delivered_instead_of_timing_out(self, monkeypatch):
        monkeypatch.setattr(exec_mod, "_POSITRON_DELIVERY_WINDOW_S", 0.0)
        delivered = self._setup(monkeypatch, [False, False])
        with pytest.raises(exec_mod.ExecError, match="not delivered"):
            exec_mod.terminal_run(MagicMock(), "echo hi", timeout=1_000)
        assert len(delivered) == 2


class TestFirstCommandSkipsTheRefocus:
    def test_only_commands_after_the_first_refocus_the_terminal(self, monkeypatch):
        monkeypatch.setattr(exec_mod, "_detect_ide", lambda p: "vscode")
        monkeypatch.setattr(exec_mod, "_ensure_terminal_open", lambda p, timeout=30_000: False)
        monkeypatch.setattr(exec_mod, "_confirm_vscode_delivery", lambda p, f, window_s=0: None)
        monkeypatch.setattr(exec_mod.uuid, "uuid4", _FixedUUID)
        monkeypatch.setattr(exec_mod, "_open_file_in_vscode_editor", lambda *a, **k: None)
        monkeypatch.setattr(
            exec_mod, "_read_vscode_editor_text", lambda *a, **k: "VIP_DONE_deadbeef:0"
        )
        monkeypatch.setattr(exec_mod, "_close_active_editor", lambda *a, **k: None)
        refocused = []
        monkeypatch.setattr(
            exec_mod, "_focus_terminal", lambda p, timeout=30_000, **kw: refocused.append(1)
        )

        page = MagicMock()
        exec_mod.terminal_run(page, "echo one", timeout=1_000)
        assert refocused == []
        exec_mod.terminal_run(page, "echo two", timeout=1_000)
        assert refocused == [1]

        other = MagicMock()
        exec_mod.terminal_run(other, "echo one", timeout=1_000)
        assert refocused == [1]


class TestCaptureWrapper:
    @pytest.mark.skipif(sys.platform == "win32", reason="runs the wrapper in a POSIX shell")
    def test_running_the_line_twice_runs_the_command_once_and_the_files_are_owner_only(
        self, tmp_path
    ):
        tmp, done = tmp_path / "cap.txt", tmp_path / "done.txt"
        counter = tmp_path / "count"
        line = exec_mod._capture_wrapper(f"echo x >> {counter}", str(tmp), "VIP_DONE_m", str(done))
        for _ in range(2):
            subprocess.run(["bash", "-c", line], check=True)
        assert counter.read_text(encoding="utf-8") == "x\n"
        assert "VIP_DONE_m:0" in tmp.read_text(encoding="utf-8")
        assert stat.S_IMODE(tmp.stat().st_mode) == 0o600
        assert stat.S_IMODE(done.stat().st_mode) == 0o600

    @pytest.mark.skipif(sys.platform == "win32", reason="runs the wrapper in a POSIX shell")
    def test_the_command_keeps_the_callers_umask(self, tmp_path):
        out = tmp_path / "made.txt"
        line = exec_mod._capture_wrapper(f"touch {out}", str(tmp_path / "c.txt"), "VIP_DONE_m")
        subprocess.run(["bash", "-c", f"umask 022; {line}"], check=True)
        assert stat.S_IMODE(out.stat().st_mode) == 0o644


def test_the_completion_budget_starts_after_the_delivery_check(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(exec_mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(exec_mod.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(exec_mod, "_detect_ide", lambda p: "vscode")
    monkeypatch.setattr(exec_mod, "_ensure_terminal_open", lambda p, timeout=30_000: False)
    monkeypatch.setattr(exec_mod, "_focus_terminal", lambda p, timeout=30_000, **kw: None)
    monkeypatch.setattr(exec_mod, "_deliver_terminal_line", lambda p, ti, line: None)
    monkeypatch.setattr(exec_mod.uuid, "uuid4", _FixedUUID)
    monkeypatch.setattr(exec_mod, "_open_file_in_vscode_editor", lambda *a, **k: None)
    monkeypatch.setattr(exec_mod, "_close_active_editor", lambda *a, **k: None)
    monkeypatch.setattr(exec_mod, "_read_vscode_editor_text", lambda *a, **k: "VIP_DONE_deadbeef:0")

    def slow_confirm(page, tmpfile, window_s=0):
        clock[0] += 100.0

    monkeypatch.setattr(exec_mod, "_confirm_vscode_delivery", slow_confirm)
    exec_mod.terminal_run(MagicMock(), "echo hi", timeout=1_000)


@pytest.mark.skipif(sys.platform == "win32", reason="runs the wrapper in a POSIX shell")
class TestWrapperRecordsTheStatus:
    @pytest.mark.parametrize("options", ["", "set -e; "])
    @pytest.mark.parametrize(
        ("cmd", "status"), [("true", 0), ("echo a; false", 1), ("exit 7", 7), ("sh -c 'exit 2'", 2)]
    )
    def test_the_exit_status_reaches_both_files(self, tmp_path, options, cmd, status):
        tmp, done = tmp_path / "cap.txt", tmp_path / "done.txt"
        line = exec_mod._capture_wrapper(cmd, str(tmp), "VIP_DONE_m", str(done))
        subprocess.run(["bash", "-c", options + line], check=False)
        assert done.read_text(encoding="utf-8").strip() == f"VIP_DONE_m:{status}"
        parsed = exec_mod._parse_done_marker(tmp.read_text(encoding="utf-8"), "VIP_DONE_m")
        assert parsed is not None
        assert parsed[1] == status

    def test_the_command_still_stops_at_a_failure_under_set_e(self, tmp_path):
        tmp = tmp_path / "cap.txt"
        line = exec_mod._capture_wrapper("false; echo after", str(tmp), "VIP_DONE_m")
        subprocess.run(["bash", "-c", f"set -e; {line}"], check=False)
        text = tmp.read_text(encoding="utf-8")
        assert "after" not in text
        assert "VIP_DONE_m:1" in text


def test_the_python_console_readback_treats_a_missing_file_as_empty(tmp_path):
    path = tmp_path / "cap.txt"
    expr = exec_mod._read_file_python_expr(path.as_posix())
    run = [sys.executable, "-c", expr]
    missing = subprocess.run(run, capture_output=True, text=True, encoding="utf-8", check=True)
    assert missing.stdout.strip() == ""
    path.write_text("hello", encoding="utf-8")
    found = subprocess.run(run, capture_output=True, text=True, encoding="utf-8", check=True)
    assert found.stdout.strip() == "hello"


class TestWrapperUnderNoclobber:
    @pytest.mark.skipif(sys.platform == "win32", reason="runs the wrapper in a POSIX shell")
    def test_the_command_still_runs_when_the_shell_has_noclobber_set(self, tmp_path):
        tmp, done = tmp_path / "cap.txt", tmp_path / "done.txt"
        line = exec_mod._capture_wrapper("echo ran", str(tmp), "VIP_DONE_m", str(done))
        subprocess.run(["bash", "-c", f"set -C; {line}"], check=True)
        assert "ran" in tmp.read_text(encoding="utf-8")
        assert done.read_text(encoding="utf-8").strip() == "VIP_DONE_m:0"


class TestConfirmChecksTheActiveEditor:
    def _patch(self, monkeypatch, label):
        monkeypatch.setattr(exec_mod, "_open_file_in_vscode_editor", lambda *a, **k: None)
        monkeypatch.setattr(exec_mod, "_read_vscode_editor_text", lambda *a, **k: "text")
        monkeypatch.setattr(exec_mod, "_close_active_editor", lambda *a, **k: None)
        monkeypatch.setattr(exec_mod, "_active_editor_label", lambda page, deadline=None: label)
        monkeypatch.setattr(exec_mod.time, "sleep", lambda s: None)

    def test_the_capture_file_tab_confirms_delivery(self, monkeypatch):
        self._patch(monkeypatch, "vip_term_abc.txt")
        exec_mod._confirm_vscode_delivery(MagicMock(), "/tmp/vip_term_abc.txt", window_s=0)

    def test_another_tab_does_not_confirm_delivery(self, monkeypatch):
        self._patch(monkeypatch, "notes.md")
        with pytest.raises(exec_mod.ExecError, match="not delivered"):
            exec_mod._confirm_vscode_delivery(MagicMock(), "/tmp/vip_term_abc.txt", window_s=0)

    def test_an_unreadable_label_does_not_confirm_delivery(self, monkeypatch):
        self._patch(monkeypatch, None)
        with pytest.raises(exec_mod.ExecError, match="not delivered"):
            exec_mod._confirm_vscode_delivery(MagicMock(), "/tmp/vip_term_abc.txt", window_s=0)

    def test_each_ui_step_gets_only_the_time_left_in_the_window(self, monkeypatch):
        """Every wait and click of the real file-open helpers uses up its whole timeout here."""
        clock = [0.0]
        steps: list[int] = []
        monkeypatch.setattr(exec_mod.time, "monotonic", lambda: clock[0])

        def spend(*args, timeout, **kwargs):
            steps.append(timeout)
            clock[0] += timeout / 1000
            return "Open"

        page = MagicMock()
        page.get_by_role.return_value.first.click.side_effect = spend
        picker = page.locator.return_value
        picker.wait_for.side_effect = picker.fill.side_effect = picker.press.side_effect = spend
        picker.count.return_value = 1
        buttons = picker.locator.return_value
        buttons.count.return_value = 1
        buttons.nth.return_value.text_content.side_effect = spend
        buttons.nth.return_value.click.side_effect = spend

        with pytest.raises(exec_mod.ExecError, match="not delivered"):
            exec_mod._confirm_vscode_delivery(page, "/tmp/vip_term_abc.txt", window_s=5)
        assert steps[:2] == [3_000, 2_000]
        assert set(steps[2:]) == {exec_mod._DELIVERY_STEP_FLOOR_MS}
        buttons.nth.return_value.click.assert_called_once()

    def test_the_text_read_and_tab_lookup_get_only_the_time_left(self, monkeypatch):
        clock = [0.0]
        steps: list[int] = []
        monkeypatch.setattr(exec_mod.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(exec_mod, "_open_file_in_vscode_editor", lambda *a, **k: None)
        monkeypatch.setattr(exec_mod, "expect", lambda loc: loc.checks)

        def spend(timeout):
            steps.append(timeout)
            clock[0] += timeout / 1000
            return "other.txt"

        page = MagicMock()
        first = page.locator.return_value.first
        first.checks.to_be_visible.side_effect = spend
        first.inner_text.side_effect = spend
        with pytest.raises(exec_mod.ExecError, match="not delivered"):
            exec_mod._confirm_vscode_delivery(page, "/tmp/vip_term_abc.txt", window_s=3.5)
        assert steps == [3_000, 500, exec_mod._DELIVERY_STEP_FLOOR_MS]


def test_opening_a_file_passes_the_timeout_to_every_ui_step(monkeypatch):
    monkeypatch.setattr(exec_mod, "_dismiss_workspace_trust", lambda page, **kwargs: None)
    page = MagicMock()
    exec_mod._open_file_in_vscode_editor(page, "/tmp/x.txt", timeout=700)
    explorer = page.get_by_role.return_value.first.click
    assert explorer.call_args.kwargs["timeout"] == 700
    picker = page.locator.return_value
    assert picker.fill.call_args_list
    for call in picker.fill.call_args_list + picker.press.call_args_list:
        assert call.kwargs["timeout"] == 700


def test_a_tag_marks_the_capture_file_names():
    tagged, done = exec_mod._capture_paths("git")
    assert tagged.startswith("/tmp/vip_term_git_")
    assert done.startswith("/tmp/vip_done_git_")
    assert "git" not in exec_mod._capture_paths("")[0]
