"""In-session execution primitives for Workbench IDE tests.

All helpers use **marker-bracketed capture**: each caller's expression is
wrapped with a unique UUID sentinel so its output can be reliably extracted
from the accumulated console scrollback.

Architecture layers used by this module:
- Layer 2 (DSL): this module — called from step definitions
- Layer 3 (Driver Port): delegates to page-object selectors in pages/
- Layer 4 (Driver Adapter): Playwright (via the Page parameter)

Pure helpers (_wrap_r_expr, _wrap_python_expr_inline,
_extract_between_markers) are fully unit-testable without Playwright and are covered
by selftests/test_workbench_exec.py.
"""

from __future__ import annotations

import re
import time
import uuid
import weakref

from playwright.sync_api import Page, expect
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from vip_tests.workbench.pages import (
    ConsolePaneSelectors,
    PositronSession,
    RStudioSession,
    VSCodeSession,
)


class ExecError(RuntimeError):
    """Raised when an expression evaluation fails or its output cannot be captured."""


# ---------------------------------------------------------------------------
# Pure helpers — unit-testable without Playwright
# ---------------------------------------------------------------------------


def _make_sentinels() -> tuple[str, str]:
    """Return a unique (start_marker, end_marker) pair for one eval call."""
    uid = uuid.uuid4().hex
    return f"<<VIP-START-{uid}>>", f"<<VIP-END-{uid}>>"


def _split_marker(marker: str) -> tuple[str, str]:
    """Split *marker* into two non-empty halves.

    The wrap helpers emit the two halves as separate, concatenated string
    literals so the *typed* statement never contains the full contiguous
    marker — only the *executed* output does.  This matters because consoles
    (RStudio, Positron) echo the typed input into the same pane we read back
    from: if the literal marker appeared in the echo, both the readiness wait
    (``to_contain_text(end)``) and ``_extract_between_markers`` would match the
    echoed input instead of the command's output.
    """
    k = max(1, len(marker) // 2)
    return marker[:k], marker[k:]


def _wrap_r_expr(expr: str, start: str, end: str) -> str:
    """Wrap *expr* in a semicolon-chained R statement fenced with VIP markers.

    Produces a single-line statement safe to type into the RStudio / Positron
    console input without triggering continuation prompts.

    Each sub-expression in a semicolon chain is auto-printed at the R REPL,
    so visible-valued expressions (e.g. ``1 + 1``, ``packageVersion('Matrix')``)
    print their result between the markers.

    The markers are emitted as two concatenated ``cat`` arguments so the typed
    source does not contain the full marker (see ``_split_marker``); the printed
    output still contains it contiguously.

    Example output::

        cat("<<VIP-STA", "RT-abc>>\\n", sep=""); 1 + 1; cat("\\n", "<<VIP-E", "ND-abc>>\\n", sep="")
    """
    s1, s2 = _split_marker(start)
    e1, e2 = _split_marker(end)
    return f'cat("{s1}", "{s2}\\n", sep=""); {expr}; cat("\\n", "{e1}", "{e2}\\n", sep="")'


def _read_file_r_expr(path: str) -> str:
    """Build the R expression that reads *path* and emits its raw contents.

    Wrapped in ``cat()`` so R prints the file bytes directly. A bare
    ``paste(readLines(...))`` is auto-printed by the R REPL as a quoted,
    backslash-escaped character vector -- which appends a stray ``"`` to the
    done-marker line (``...:0"``) and makes ``_parse_done_marker`` reject the
    exit code as non-numeric, hanging ``terminal_run`` until timeout.

    A file that does not exist yet reads as empty. ``readLines`` on a missing file is an R
    error, which discards the rest of the typed line, end marker included, so a readback that
    ran before the shell created the capture file would wait out its whole timeout.
    """
    return f'cat(if (file.exists("{path}")) paste(readLines("{path}"), collapse="\\n"))'


def _wrap_python_expr_inline(expr: str, start: str, end: str) -> str:
    """Wrap *expr* as a single-line, semicolon-chained Python statement.

    Positron's Python console is IPython. Typing a multi-line block line by line
    is submitted inconsistently there -- statements get glued together into a
    ``SyntaxError`` -- so the console path submits one line that runs on a single
    Enter, mirroring the R path. *expr* must therefore be simple statements
    (no compound blocks like ``with``); use an expression such as
    ``print(open(p).read())`` rather than a ``with`` block.

    The markers are emitted as concatenated string literals (see
    ``_split_marker``) so the typed source never contains the full contiguous
    marker, only the printed output does.
    """
    s1, s2 = _split_marker(start)
    e1, e2 = _split_marker(end)
    return f'print("{s1}" "{s2}"); {expr}; print("{e1}" "{e2}")'


def _extract_between_markers(text: str, start: str, end: str) -> str:
    """Return the text between *start* and *end*, stripped of surrounding whitespace.

    Raises ExecError if either marker is absent in *text*.
    """
    s = text.find(start)
    if s == -1:
        raise ExecError(f"Start marker not found in captured output (marker={start!r})")
    e = text.find(end, s + len(start))
    if e == -1:
        raise ExecError(f"End marker not found in captured output (marker={end!r})")
    return text[s + len(start) : e].strip()


def _parse_done_marker(content: str, done_marker: str) -> tuple[str, int] | None:
    """Look for a ``{done_marker}:<exit_code>`` line in *content*.

    ``terminal_run`` writes this marker unconditionally, with the command's
    exit code appended, so a fast failure can be told apart from "still
    running" (see issue #439 -- a marker written only via ``&&`` never
    appears when the command exits non-zero).

    The marker is searched for anywhere within a line, not just at its start:
    if *cmd*'s final output line has no trailing newline, the marker glues
    onto it (``>>`` appends raw bytes with no separator), and any text before
    the marker on that line is real output that must be kept, not discarded.
    A suffix that isn't purely digits means the marker line is still being
    written, so this reports "not done yet" rather than raising.

    Returns:
        ``(captured_output, exit_code)`` with the marker line removed (any
        leading output on that line is preserved), or ``None`` if the marker
        has not fully appeared in *content* yet.

    """
    prefix = f"{done_marker}:"
    lines = content.splitlines()
    for i, line in enumerate(lines):
        pos = line.find(prefix)
        if pos == -1:
            continue
        code = line[pos + len(prefix) :].strip()
        if not code.isdigit():
            return None
        before = line[:pos]
        kept = lines[:i] + ([before] if before else []) + lines[i + 1 :]
        return "\n".join(kept).strip(), int(code)
    return None


# ---------------------------------------------------------------------------
# Console line delivery
# ---------------------------------------------------------------------------

# Attempts to get one line into a console input intact. The first attempt is an
# atomic insert; the rest alternate keystroke typing and inserting, so a build
# that ignores either mechanism still gets two tries at the other.
_CONSOLE_DELIVERY_ORDER = ("insert", "type", "insert", "type")
# Enter presses allowed per submit. A completion popup consumes the first Enter
# for itself; extra Enters on an already-submitted (empty) line are harmless --
# they just draw a fresh prompt -- so retrying costs nothing.
_CONSOLE_SUBMIT_ATTEMPTS = 3
# Bounded wait for a freshly loaded console to finish starting R (output pane shown,
# Interrupt button gone -- the signal rstudio-pro's own e2e waits on) before the first
# command is delivered. A fresh session can miss its "busy -> 0" client event
# (rstudio-pro#6598), leaving the console unresponsive; the happy path meets the
# signal on the first polls, so the cap only bites on a stuck console.
_CONSOLE_READY_CAP_MS = 20_000
_CONSOLE_READY_POLL_MS = 250
_CONSOLE_READY_STABLE_POLLS = 2
# Page attribute caching the outcome, so the wait runs once per page, not per call.
_CONSOLE_READY_ATTR = "_vip_console_ready"
# Page attribute recording that the page was reloaded to recover a stuck console.
_CONSOLE_RELOADED_ATTR = "_vip_console_reloaded"
# Budget (ms) for the recovery reload to bring the IDE container back, matching
# rstudio-pro's e2e page-load wait.
_CONSOLE_RELOAD_LOAD_MS = 120_000
# Characters of console output tail quoted in the not-submitted note.
_CONSOLE_OUTPUT_TAIL_CHARS = 300
# Budget (ms) for each best-effort read of the console output pane. Playwright's
# default would wait 30s on a missing element and delay the original failure.
_CONSOLE_PROBE_TIMEOUT_MS = 2_000
# Zero-width characters Ace can splice into its rendered text layer.
_ZERO_WIDTH_CHARS = "\u200b\u200c\u200d\ufeff"


def _normalize_console_text(text: str) -> str:
    """Normalize renderer whitespace artifacts, for typed-vs-landed comparison.

    Ace renders an ordinary space as a non-breaking space, soft-wraps long
    lines by inserting newlines (often with continuation-line indentation)
    that are not in the source, and can splice zero-width characters into its
    text layer -- none of which mean the command was corrupted. Zero-width
    characters are dropped outright, and every remaining run of whitespace
    collapses to a single ordinary space, which absorbs all three artifacts
    (non-breaking space, inserted newline, inserted indentation) without
    discarding whitespace as a signal the way the old "drop it all" version did.

    Collapsing *runs* rather than comparing whitespace character-for-character
    is a deliberate, narrower concession: a single source space can land as
    several rendered whitespace characters (a soft-wrap's newline plus its
    continuation-line indentation), and comparing lengths there would
    false-positive on every long line. But a single space is still a single
    space after collapsing, so real corruption that drops it -- e.g.
    ``cat("a b")`` landing as ``cat("ab")`` -- now normalizes to a visible
    difference instead of disappearing. This is blind only to corruption that
    turns one run of whitespace into a *different-sized* run (e.g. one space
    becoming two), which is a far narrower gap than being blind to whitespace
    entirely.

    Leading and trailing whitespace is stripped rather than collapsed: a
    command line has no meaningful leading/trailing space, but Ace's own
    artifacts (a soft-wrap newline at the very end of a rendered line, for
    instance) land exactly there, and collapsing would otherwise leave a
    stray edge space that has no counterpart in the source to match against.
    """
    stripped = text
    for ch in _ZERO_WIDTH_CHARS:
        stripped = stripped.replace(ch, "")
    return re.sub(r"\s+", " ", stripped).strip()


def _console_looks_ready(page: Page) -> bool:
    """True when the console output pane is shown and R is not busy.

    The console input is visible and typable before R finishes starting, while
    the Interrupt button is still showing. Never raises.
    """
    try:
        shown = page.locator(ConsolePaneSelectors.OUTPUT_ELEMENT).is_visible()
        busy = page.locator(ConsolePaneSelectors.INTERRUPT_R_BTN).first.is_visible()
    except Exception:  # noqa: BLE001
        return False
    return bool(shown) and not busy


def _wait_for_console_ready(page: Page) -> bool:
    """Wait, bounded, for the R console to look ready for a command.

    Condition-based (the same state on consecutive polls), capped at
    ``_CONSOLE_READY_CAP_MS``, and never raises: callers proceed either way and the
    outcome is only recorded for diagnostics. The outcome is cached on *page* so
    the wait costs at most one cap per page, and returns immediately thereafter.
    """
    cached = getattr(page, _CONSOLE_READY_ATTR, None)
    if isinstance(cached, bool):
        return cached
    ready = False
    try:
        stable = 0
        waited = 0
        while True:
            stable = stable + 1 if _console_looks_ready(page) else 0
            if stable >= _CONSOLE_READY_STABLE_POLLS:
                ready = True
                break
            if waited >= _CONSOLE_READY_CAP_MS:
                break
            page.wait_for_timeout(_CONSOLE_READY_POLL_MS)
            waited += _CONSOLE_READY_POLL_MS
    except Exception:  # noqa: BLE001
        pass
    try:
        setattr(page, _CONSOLE_READY_ATTR, ready)
    except Exception:  # noqa: BLE001
        pass
    return ready


def _console_output_mentions(page: Page, line: str) -> int | None:
    """How often the console output pane contains *line*, or None if unreadable."""
    try:
        output = page.locator(ConsolePaneSelectors.OUTPUT_ELEMENT).text_content(
            timeout=_CONSOLE_PROBE_TIMEOUT_MS
        )
        if isinstance(output, str):
            return _normalize_console_text(output).count(_normalize_console_text(line))
    except Exception:  # noqa: BLE001
        pass
    return None


def _reload_console(page: Page) -> bool:
    """Reload the IDE and wait for a ready console; True if it came back.

    Recovery for a console that missed its startup client events
    (rstudio-pro#6598): reload, wait for the IDE container and console input, then
    for the console to look ready again. Bounded and never raises.
    """
    try:
        setattr(page, _CONSOLE_RELOADED_ATTR, True)
        setattr(page, _CONSOLE_READY_ATTR, None)
        page.reload()
        expect(page.locator(RStudioSession.CONTAINER)).to_be_visible(
            timeout=_CONSOLE_RELOAD_LOAD_MS
        )
        expect(page.locator(ConsolePaneSelectors.INPUT)).to_be_visible(
            timeout=_CONSOLE_RELOAD_LOAD_MS
        )
    except Exception:  # noqa: BLE001
        return False
    return _wait_for_console_ready(page)


def _console_input_text(console_input) -> str:
    """Read the text currently sitting in a console input, or "" if unreadable.

    RStudio's ``#rstudio_console_input`` is an Ace editor div, not an ``<input>``
    (``Locator.fill``/``input_value`` raise on it), so the text has to come from
    the rendered DOM. Never raises: an unreadable input must degrade to "no
    verification", not to a test failure.
    """
    try:
        return console_input.text_content() or ""
    except Exception:  # noqa: BLE001
        return ""


def _clear_console_input(page: Page, console_input) -> None:
    """Empty a console input via select-all + Backspace.

    ``Locator.fill("")`` does not work on Ace's editor div, and Escape is not
    usable either -- in RStudio it clears the line only after first closing any
    open completion popup, so its effect depends on state we cannot observe.
    """
    console_input.click()
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.press("Backspace")


def _deliver_console_line(page: Page, console_input, line: str) -> str:
    """Put *line* into *console_input*, verifying that it landed intact.

    Delivery defaults to a single ``keyboard.insert_text`` rather than
    per-character typing. The console is an Ace editor, and typing walks it
    through every intermediate state of the line, which lets its auto-close and
    path-completion machinery rewrite or swallow characters: live, a 171-char
    marker-wrapped command stopped after 142 characters mid-string-literal, with
    Ace's pending ``")`` auto-close pair left behind, and the truncated command
    was never submitted. One atomic insertion presents no intermediate states to
    react to.

    Each attempt is verified by reading the input back, and a mismatch is
    re-sent with the other mechanism. The check is *containment*, not equality:
    Ace keeps hidden helper nodes (notably a font-measurement node holding long
    runs of filler characters) inside its editor DOM, and those would fail an
    equality check on every single call while telling us nothing about the
    command. Containment still catches the failure this exists for -- characters
    going missing -- and is blind only to *extra* text being inserted alongside
    an otherwise intact command.

    Verification is advisory only: if the readback never matches, this returns a
    diagnostic note instead of raising, so a console whose text cannot be read
    back stays exactly as workable as it was before -- the caller's marker
    assertion remains the judge of success.

    Returns:
        "" when the line was verified to have landed intact, otherwise a
        human-readable note describing the mismatch, for the caller to fold into
        its own failure message.

    """
    want = _normalize_console_text(line)
    landed = ""
    for mechanism in _CONSOLE_DELIVERY_ORDER:
        _clear_console_input(page, console_input)
        if mechanism == "insert":
            console_input.focus()
            try:
                page.keyboard.insert_text(line)
            except Exception:  # noqa: BLE001
                # Not every driver/build accepts atomic insertion; the next
                # attempt is a keystroke type, so just move on.
                continue
        else:
            console_input.type(line)
        landed = _console_input_text(console_input)
        if want in _normalize_console_text(landed):
            return ""
    return (
        f"the command never landed in the console input intact after "
        f"{len(_CONSOLE_DELIVERY_ORDER)} attempts: sent {len(line)} chars, "
        f"read back {len(landed)} chars ({landed!r})"
    )


# Probe run when a console line refuses to submit. Reports where keyboard focus
# actually sits, whether any floating overlay (a completion popup is the leading
# suspect for consuming Enter), dialog or Find bar is visible at that moment, and
# the console input's enabled/editable attributes. Class-name
# matching is deliberately loose because RStudio's popup markup is GWT-generated
# and its exact class is not documented anywhere we can rely on.
_SUBMIT_DIAGNOSTIC_JS = """(inputSelector) => {
  const describe = (el) => {
    if (!el) return 'none';
    const cls = (typeof el.className === 'string' ? el.className : '').trim();
    return el.tagName.toLowerCase()
      + (el.id ? '#' + el.id : '')
      + (cls ? '.' + cls.split(/\\s+/).slice(0, 3).join('.') : '');
  };
  const active = document.activeElement;
  const selector = '[class*="complet"],[class*="Complet"],[class*="popup"],'
    + '[class*="Popup"],[class*="autocomplete"],[class*="AutoComplete"]';
  const overlays = Array.from(document.querySelectorAll(selector))
    .filter((el) => el.offsetParent !== null && el.getClientRects().length > 0)
    .slice(0, 6)
    .map(describe);
  const visible = (el) => el.offsetParent !== null && el.getClientRects().length > 0;
  const dialogs = Array.from(document.querySelectorAll(
    '[role="dialog"],[class*="modal"],[class*="Modal"],[class*="dialog"],'
    + '[class*="Dialog"],[class*="find"],[class*="Find"],.ace_search'))
    .filter(visible).slice(0, 4).map(describe);
  const input = document.querySelector(inputSelector);
  const area = input ? input.querySelector('textarea') : null;
  const attr = (el, name) => (el ? el.getAttribute(name) : null);
  return {
    active: describe(active),
    activeIsTextarea: !!active && active.tagName === 'TEXTAREA',
    overlays: overlays,
    dialogs: dialogs,
    input: input ? {
      textarea: !!area,
      disabled: area ? area.disabled : null,
      readOnly: area ? area.readOnly : null,
      contenteditable: attr(area, 'contenteditable') || attr(input, 'contenteditable'),
    } : null,
  };
}"""


def _console_submit_diagnostics(page: Page, line: str = "") -> str:
    """Describe the page state that explains a console line refusing to submit.

    Answers the questions the failure log cannot: does keyboard focus actually
    sit on Ace's hidden textarea (if not, Enter never reaches the editor), is a
    floating overlay, dialog or Find bar visible that could be consuming Enter,
    is the input enabled and editable, was the console seen ready before the first
    Enter (a command sent while R was still starting is ignored), is R busy (the
    Interrupt button is showing), what the console output ends with, and how often
    it already contains *line* (a submitted command is echoed there; the pending
    input line may count as one). Never raises -- diagnostics must not be able
    to fail a test.
    """
    try:
        state = page.evaluate(_SUBMIT_DIAGNOSTIC_JS, ConsolePaneSelectors.INPUT)
    except Exception as exc:  # noqa: BLE001  # pragma: no cover - defensive
        return f"submit diagnostics unavailable ({type(exc).__name__})"
    overlays = state.get("overlays") or []
    ready = getattr(page, _CONSOLE_READY_ATTR, None)
    note = (
        f"focus={state.get('active')!r} "
        f"focusIsTextarea={state.get('activeIsTextarea')} "
        f"visibleOverlays={overlays!r} "
        f"visibleDialogs={(state.get('dialogs') or [])!r} "
        f"input={state.get('input')!r} "
        f"readyBeforeFirstEnter={ready if isinstance(ready, bool) else 'unknown'} "
        f"reloaded={getattr(page, _CONSOLE_RELOADED_ATTR, None) is True}"
    )
    try:
        busy = page.locator(ConsolePaneSelectors.INTERRUPT_R_BTN).first.is_visible()
        note += f" rBusy={busy}"
    except Exception:  # noqa: BLE001
        pass
    try:
        output = page.locator(ConsolePaneSelectors.OUTPUT_ELEMENT).text_content(
            timeout=_CONSOLE_PROBE_TIMEOUT_MS
        )
        if isinstance(output, str):
            normalized = _normalize_console_text(output)
            note += (
                f" outputLen={len(normalized)} "
                f"outputTail={normalized[-_CONSOLE_OUTPUT_TAIL_CHARS:]!r}"
            )
            if line:
                note += f" outputMentionsCommand={normalized.count(_normalize_console_text(line))}"
    except Exception:  # noqa: BLE001
        pass
    return note


def _submit_console_line(page: Page, console_input, line: str) -> str:
    """Press Enter until *line* is no longer sitting in the console input.

    RStudio opens a path-completion popup on the quotes in the marker literals,
    and while it is open Enter accepts the completion instead of submitting --
    leaving the command in the input while the readback waits out its whole
    timeout for output that will never come.

    The success condition is "*line* is gone from the input", not "the input is
    empty", for the same reason ``_deliver_console_line`` tests containment:
    Ace's hidden helper nodes mean the input is never textually empty. Extra
    Enter presses are safe -- once the line is submitted the input holds no
    command, so they only draw a fresh prompt.

    Returns:
        "" once the line is gone, otherwise a note for the caller's failure
        message.

    """
    want = _normalize_console_text(line)
    for _ in range(_CONSOLE_SUBMIT_ATTEMPTS):
        console_input.press("Enter")
        if want not in _normalize_console_text(_console_input_text(console_input)):
            return ""
    return (
        f"the command was not submitted: it was still in the console input after "
        f"{_CONSOLE_SUBMIT_ATTEMPTS} Enter presses. "
        f"{_console_submit_diagnostics(page, line)}"
    )


def _deliver_terminal_line(page: Page, terminal_input, line: str) -> None:
    """Put *line* into an xterm.js terminal input, atomically where possible.

    Same hazard as ``_deliver_console_line``: per-character typing walks the
    widget through every intermediate state of the line and can lose characters
    under load. ``insert_text`` hands xterm.js the whole string in one input
    event, which it relays to the PTY in one write.

    Unlike the console path there is no verification, because there is nothing
    to read back: ``.xterm-helper-textarea`` is a write-only accessibility relay
    that xterm.js drains and clears, and the rendered line lives in a
    canvas/WebGL surface the DOM cannot see. Re-sending on suspicion is not an
    option either -- a command that did run would run twice, which is exactly
    the ``destination path already exists`` class of failure in issue #438. A
    lost command therefore still surfaces as a done-marker timeout; atomic
    delivery is what makes losing it unlikely in the first place.
    """
    terminal_input.focus()
    try:
        page.keyboard.insert_text(line)
    except Exception:  # noqa: BLE001
        # Not every driver/build accepts atomic insertion; keystrokes still work.
        terminal_input.type(line)


# ---------------------------------------------------------------------------
# Console / cell eval primitives
# ---------------------------------------------------------------------------


def _deliver_and_submit(page: Page, console_input, line: str) -> tuple[list[str], bool]:
    """Deliver and submit *line*; return the failure notes and whether submit failed."""
    deliver_note = _deliver_console_line(page, console_input, line)
    submit_note = _submit_console_line(page, console_input, line)
    return [n for n in (deliver_note, submit_note) if n], bool(submit_note)


def rstudio_eval(page: Page, expr: str, timeout: int = 30_000) -> str:
    """Evaluate *expr* as R in the RStudio console and return the captured output.

    Uses marker-bracketed capture to isolate this expression's output from all
    prior scrollback in the console pane.  Waits up to *timeout* milliseconds
    for the end marker to appear before raising ExecError.

    The command is delivered and submitted via ``_deliver_console_line`` /
    ``_submit_console_line`` rather than a blind type-then-Enter: the console is
    an Ace editor that can drop characters mid-line and let a completion popup
    eat the Enter, and neither is visible in the readback until the whole
    *timeout* has burned down.

    Args:
        page: Playwright page for an active RStudio session.
        expr: R expression (single line or semicolon-chained).
        timeout: Max milliseconds to wait for output.

    Returns:
        Raw text between the VIP markers, stripped of whitespace.

    Raises:
        ExecError: End marker did not appear within *timeout*. The message says
            which of the two causes applies: the command never landed in the
            input intact / was never submitted, or it was delivered cleanly and
            the console produced no output anyway — typically a startup script
            (e.g. an ``.Rprofile`` with an interactive Acceptable-Usage-Policy
            prompt) blocking the console.
        PlaywrightTimeoutError: Console input was not visible within *timeout*.

    """
    start, end = _make_sentinels()
    wrapped = _wrap_r_expr(expr, start, end)

    # Ensure the Console tab is active. Console and Terminal are tabs in the
    # same RStudio pane, so a prior terminal_run may have left the Terminal tab
    # selected, which hides the console input and would stall this readback.
    # Only click it when the input is hidden: under load an occluded tab click can
    # open a stray source document (rstudio-pro e2e build #32/#33).
    console_input = page.locator(ConsolePaneSelectors.INPUT)
    console_tab = page.locator(ConsolePaneSelectors.TAB)
    if not console_input.is_visible() and console_tab.count() > 0:
        console_tab.click()

    expect(console_input).to_be_visible(timeout=timeout)
    # The input is visible before R has finished starting; Enter pressed then is ignored.
    _wait_for_console_ready(page)
    notes, not_submitted = _deliver_and_submit(page, console_input, wrapped)
    # A command that provably never reached the console output never ran, so
    # reloading and sending it once more cannot double-run it (cf. issue #438).
    if not_submitted and _console_output_mentions(page, wrapped) == 0 and _reload_console(page):
        notes, _ = _deliver_and_submit(page, page.locator(ConsolePaneSelectors.INPUT), wrapped)

    console_output = page.locator(ConsolePaneSelectors.OUTPUT)
    try:
        expect(console_output).to_contain_text(end, timeout=timeout)
    except (AssertionError, PlaywrightTimeoutError) as exc:
        # expect() raises AssertionError, not PlaywrightTimeoutError, so
        # AssertionError must be caught here or this diagnosis never reaches the
        # report and the failure surfaces as a multi-kilobyte console dump
        # (including Ace's hidden font-measurement node) instead.
        detail = (
            " Delivery diagnostics: "
            + "; ".join(notes)
            + f". reloaded={getattr(page, _CONSOLE_RELOADED_ATTR, None) is True}."
            if notes
            else " The command was verified to have landed in the console input "
            "and been submitted, so the console accepted it but produced no "
            "output: a startup script (e.g. an .Rprofile with an interactive "
            "Acceptable-Usage-Policy prompt) may be blocking it."
        )
        raise ExecError(
            f"R console did not return the expected output within {timeout} ms.{detail}"
        ) from exc

    text = console_output.text_content() or ""
    return _extract_between_markers(text, start, end)


# Positron console selectors — confirmed live via posit-dev/positron/test/e2e/pages/console.ts
# and READBACK-MECHANISM.md (issue #386).
_POSITRON_ACTIVE_CONSOLE = PositronSession.ACTIVE_CONSOLE
_POSITRON_CONSOLE_INPUT = PositronSession.CONSOLE_INPUT
_POSITRON_CONSOLE_LINES = f"{PositronSession.ACTIVE_CONSOLE} div span"
_POSITRON_CONSOLE_READY = f"{PositronSession.ACTIVE_CONSOLE} .active-line-number"
# Kernel/interpreter status label rendered inside the console panel (issue
# #390 diagnostics). Scoped under the panel rather than the active console
# instance: confirmed live to be present while the interpreter is still
# starting, independently of which console instance is currently active.
_POSITRON_STATE_LABEL = f"{PositronSession.CONSOLE_PANEL} {PositronSession.STATE_LABEL}"
# The Console and Terminal share the bottom panel; a prior terminal_run leaves
# the Terminal tab selected, hiding the console. Activate the Console tab first.
_POSITRON_CONSOLE_TAB = PositronSession.CONSOLE_TAB
_POSITRON_START_BUTTON = PositronSession.START_CONSOLE_BUTTON
_POSITRON_QUICKPICK_ROW = PositronSession.INTERPRETER_QUICKPICK_ROW
# Poll cadence for the "start a console" flow. Interpreter discovery is async
# (~10s live on a cold session), so we poll rather than assume immediacy.
_POSITRON_POLL_MS = 1_000
# Grace polls to wait for an R interpreter to appear in the quickpick once any
# row is present: discovery is async and R is sometimes listed after Python, so
# selecting immediately can miss R and fall back to the (less reliable) Python
# console. Bounded so a genuinely R-less deployment settles quickly.
_POSITRON_R_GRACE_POLLS = 10
# Polls to let .positron-console re-render after activating the Console tab. A
# console hidden behind the Terminal is removed from the DOM on some Positron
# builds, so we activate + briefly poll before concluding no console exists.
_POSITRON_REACTIVATE_POLLS = 3
# terminal_run's Positron branch (below) re-reads the marker file via a fresh
# console-eval call on every poll iteration. positron_eval_r/positron_eval_python
# each block for their *entire* passed-in timeout before giving up, so handing
# them the outer loop's whole remaining budget on every attempt means a single
# unresponsive attempt consumes it all -- the "poll every second" loop only ever
# gets one real try (see issue #390 investigation). Cap each attempt to a
# sub-budget generous enough for the happy path (prompt-wait + eval normally
# resolve in well under a second once a console is up) while still leaving room
# for dozens of retries across a typical multi-minute terminal_run timeout.
_POSITRON_READBACK_ATTEMPT_MS = 10_000
# How long the console's status label (see _positron_console_state_label) may
# continuously read "Starting" before terminal_run treats it as wedged rather
# than "still warming up", and fails fast instead of waiting out the full
# timeout. Chosen well above the ~10s cold-start budgets already trusted
# elsewhere in this file (_POSITRON_POLL_MS * _POSITRON_R_GRACE_POLLS,
# ensure_positron_console's own default timeout), so a legitimately slow --
# but eventually successful -- cold start is not mistaken for a hang. This
# value was not validated against a session that recovers from "Starting" (the
# investigation's repro environment never did); treat it as a conservative
# extrapolation, not a measured threshold, and revisit if it proves too eager
# or too slow once tested against a real deployment.
_POSITRON_WEDGED_THRESHOLD_S = 45.0


def ensure_positron_console(page: Page, timeout: int = 45_000) -> bool:
    """Ensure a Positron console session is running on *page*.

    Positron (Workbench 2026+) opens to a Welcome page with **no auto-started
    console** — ``.positron-console`` and its input do not exist until a console
    session is started (issue #477). This clicks "Start New Console Session",
    polls for the asynchronously-discovered interpreter quickpick, selects the
    first interpreter, and waits for the console to render.

    Idempotent: returns immediately if a console is already present. Never
    raises — returns ``True`` when a console is running (already-open or freshly
    started) and ``False`` when none could be started (no/unclickable Start
    button, no interpreter resolved, or the console never rendered within
    *timeout*). Callers decide whether ``False`` is an accurate skip or a failure.

    Args:
        page: Playwright page for an active Positron session.
        timeout: Max total milliseconds to wait, SHARED across interpreter
            discovery and console rendering (not applied twice).

    Returns:
        ``True`` if a console is running, ``False`` otherwise.

    """
    # One poll budget is shared across every phase below so the total wait is
    # bounded by *timeout* rather than a multiple of it.
    remaining = max(1, timeout // _POSITRON_POLL_MS)

    # A console started earlier may be hidden behind the Terminal tab (a prior
    # terminal_run selects it), which removes .positron-console from the DOM on
    # some Positron builds. Activate the Console tab first and give the panel a
    # moment to re-render, so an existing console is detected instead of being
    # missed -- once a session exists its "Start New Console Session" button is
    # gone, so a missed console would otherwise look like "no console" and fail.
    _activate_positron_console(page)
    reactivate = min(remaining, _POSITRON_REACTIVATE_POLLS)
    while reactivate > 0:
        if page.locator(PositronSession.CONSOLE_PANEL).count() > 0:
            return True
        page.wait_for_timeout(_POSITRON_POLL_MS)
        reactivate -= 1
        remaining -= 1

    start = page.locator(_POSITRON_START_BUTTON)
    if start.count() == 0:
        return False
    try:
        start.first.click()
    except Exception:  # noqa: BLE001
        return False

    # Phase 1: poll the interpreter quickpick — discovery lags the click on a
    # cold session (~10s live).
    while page.locator(_POSITRON_QUICKPICK_ROW).count() == 0 and remaining > 0:
        page.wait_for_timeout(_POSITRON_POLL_MS)
        remaining -= 1
    rows = page.locator(_POSITRON_QUICKPICK_ROW)
    if rows.count() == 0:
        return False

    # Prefer an R interpreter. Its console readback uses a single-line,
    # semicolon-chained expression that Positron runs on one Enter, whereas the
    # Python console is IPython, whose multi-line continuation handling makes the
    # marker-bracketed readback unreliable. Discovery is async and R can be listed
    # after Python, so poll a short grace period for an R row before settling on
    # the first offered interpreter.
    def _find_r_row():
        quickpick = page.locator(_POSITRON_QUICKPICK_ROW)
        for i in range(quickpick.count()):
            row = quickpick.nth(i)
            try:
                label = (row.text_content(timeout=_POSITRON_POLL_MS) or "").strip()
            except Exception:  # noqa: BLE001
                continue
            if re.match(r"^R\b", label):
                return row
        return None

    target = None
    grace = min(remaining, _POSITRON_R_GRACE_POLLS)
    while grace > 0:
        target = _find_r_row()
        if target is not None:
            break
        page.wait_for_timeout(_POSITRON_POLL_MS)
        grace -= 1
        remaining -= 1
    if target is None:
        target = page.locator(_POSITRON_QUICKPICK_ROW).first

    # Select the interpreter; fall back to Enter. Both are best-effort so the
    # "never raises" contract holds even if the row/keyboard is detached.
    try:
        target.click()
    except Exception:  # noqa: BLE001
        try:
            page.keyboard.press("Enter")
        except Exception:  # noqa: BLE001
            return False

    # Phase 2: wait (with the remaining budget) for the console to render.
    while remaining > 0:
        if page.locator(PositronSession.CONSOLE_PANEL).count() > 0:
            return True
        page.wait_for_timeout(_POSITRON_POLL_MS)
        remaining -= 1
    return page.locator(PositronSession.CONSOLE_PANEL).count() > 0


def _activate_positron_console(page: Page) -> None:
    """Click the Positron Console tab so the console panel is shown.

    ``terminal_run`` runs the command in the Terminal tab, which hides the
    Console; the console readback must re-activate it (analogous to
    ``rstudio_eval`` clicking the RStudio Console tab). Best-effort.
    """
    tab = page.locator(_POSITRON_CONSOLE_TAB)
    if tab.count() > 0:
        try:
            tab.first.click()
        except Exception:  # noqa: BLE001
            pass


def _positron_console_state_label(page: Page) -> str | None:
    """Return the console panel's kernel/interpreter status label, if present.

    Positron renders a short status label (e.g. "Starting") inside the console
    panel while the interpreter is not yet interactive; it is confirmed live to
    persist indefinitely on a kernel that never becomes ready to execute (issue
    #390). Idle/ready consoles were not observed to render this element in the
    same investigation, but that absence was never directly confirmed against a
    healthy session -- treat ``None`` as "unknown", not "ready".

    Best-effort and never raises: returns ``None`` if the element is absent, or
    if reading it fails for any reason (detached node, closed page, etc.).
    """
    try:
        label = page.locator(_POSITRON_STATE_LABEL).first
        if label.count() == 0:
            return None
        text = label.text_content(timeout=_POSITRON_PROMPT_POLL_MS)
        return text.strip() if text else None
    except Exception:  # noqa: BLE001
        return None


def _positron_wedged_state_detail(page: Page) -> str:
    """Return a human-readable suffix describing the console's status label.

    Used to enrich a "the end marker never appeared" ExecError with ground
    truth about *why*, when available, rather than leaving the caller to guess
    whether the interpreter was still warming up or genuinely stuck. Returns an
    empty string when no status label is present (nothing to add).
    """
    state = _positron_console_state_label(page)
    if not state:
        return ""
    return f" Console status label reads {state!r} -- the interpreter may not be accepting input."


# Interactive prompt shown on the active console line once the interpreter is
# ready for input. Typing during "R x.y.z starting." is silently dropped and
# leaves the REPL at a "+" continuation prompt, so we wait for one of these
# before typing (mirrors Positron's own e2e Console.waitForReady).
_POSITRON_PROMPT_R = ">"
_POSITRON_PROMPT_PYTHON = ">>>"
_POSITRON_PROMPT_POLL_MS = 500


def _wait_for_positron_console_prompt(page: Page, prompt: str, timeout: int) -> None:
    """Block until the active Positron console shows an interactive *prompt*.

    Positron opens the console while the interpreter is still starting; the
    active line reads "R x.y.z starting." (or is blank) before it becomes the
    interactive prompt. Keystrokes typed during startup are dropped or land at a
    "+" continuation prompt, so the wrapped statement never executes and its end
    marker never prints. This polls the active line number until it reads the
    interpreter prompt exactly, re-activating the Console tab each attempt in
    case a prior ``terminal_run`` left the Terminal focused.

    Raises:
        ExecError: the prompt did not appear within *timeout* ms.

    """
    deadline = time.monotonic() + timeout / 1000.0
    active_line = page.locator(_POSITRON_CONSOLE_READY).first
    last = ""
    while time.monotonic() < deadline:
        _activate_positron_console(page)
        try:
            last = (active_line.text_content(timeout=_POSITRON_PROMPT_POLL_MS) or "").strip()
        except PlaywrightTimeoutError:
            last = ""
        if last == prompt:
            return
        page.wait_for_timeout(_POSITRON_PROMPT_POLL_MS)
    raise ExecError(
        f"Positron console did not reach an interactive {prompt!r} prompt within "
        f"{timeout} ms (last active line: {last!r})."
    )


def _positron_console_language(page: Page, timeout: int) -> str:
    """Return ``"r"`` or ``"python"`` for the started Positron console.

    Positron auto-starts whichever interpreter is the session default (R or
    Python), so a file-readback must match the console that actually started
    rather than a language the caller assumed. Starts a console if needed, waits
    for an interactive prompt, and maps it to a language (``">>>"`` → Python,
    ``">"`` → R). Falls back to ``"r"`` if no prompt is readable in time.

    ``timeout`` is the total budget for both phases (console start + prompt
    detection), so callers that pass a remaining-time budget are not billed
    twice.
    """
    deadline = time.monotonic() + timeout / 1000.0
    ensure_positron_console(page, timeout=timeout)
    active_line = page.locator(_POSITRON_CONSOLE_READY).first
    while time.monotonic() < deadline:
        _activate_positron_console(page)
        try:
            last = (active_line.text_content(timeout=_POSITRON_PROMPT_POLL_MS) or "").strip()
        except PlaywrightTimeoutError:
            last = ""
        if last == _POSITRON_PROMPT_PYTHON:
            return "python"
        if last == _POSITRON_PROMPT_R:
            return "r"
        page.wait_for_timeout(_POSITRON_PROMPT_POLL_MS)
    return "r"


def _positron_eval(
    page: Page, wrapped: str, start: str, end: str, prompt: str, label: str, timeout: int
) -> str:
    """Type *wrapped* into the Positron console and return the text between the markers.

    Waits for the interpreter *prompt* before typing to avoid dropped keystrokes
    during startup, then polls the console spans until *end* appears. *label*
    names the language in the timeout error.
    """
    if not ensure_positron_console(page, timeout=timeout):
        raise ExecError(
            "No Positron console could be started (no R/Python interpreter "
            "resolved); cannot evaluate the expression."
        )
    _activate_positron_console(page)
    active = page.locator(_POSITRON_ACTIVE_CONSOLE)
    expect(active.first).to_be_visible(timeout=timeout)

    _wait_for_positron_console_prompt(page, prompt, timeout)

    ci = active.locator(_POSITRON_CONSOLE_INPUT).first
    ci.click()
    page.keyboard.insert_text(wrapped)
    page.keyboard.press("Enter")

    deadline = time.monotonic() + timeout / 1000.0
    while time.monotonic() < deadline:
        spans = active.locator("div span").all_text_contents()
        joined = "".join(spans)
        if end in joined:
            return _extract_between_markers(joined, start, end)
        time.sleep(0.5)

    raise ExecError(
        f"Positron {label} console did not return the expected output within {timeout} ms "
        f"(end marker {end!r} not found).{_positron_wedged_state_detail(page)}"
    )


def positron_eval_r(page: Page, expr: str, timeout: int = 30_000) -> str:
    """Evaluate *expr* as R in the Positron console and return the captured output.

    Uses marker-bracketed capture against the active Positron console instance
    (``.console-instance[style*="z-index: auto"]``).  Waits for the interpreter
    to reach the interactive prompt before typing to avoid dropped keystrokes
    during startup.

    Args:
        page: Playwright page for an active Positron session.
        expr: R expression (single line or semicolon-chained).
        timeout: Max milliseconds to wait for output.

    Returns:
        Raw text between the VIP markers, stripped of whitespace.

    """
    start, end = _make_sentinels()
    wrapped = _wrap_r_expr(expr, start, end)
    return _positron_eval(page, wrapped, start, end, _POSITRON_PROMPT_R, "R", timeout)


def positron_eval_python(page: Page, expr: str, timeout: int = 30_000) -> str:
    """Evaluate *expr* as Python in the Positron console and return the captured output.

    Uses the same active-console selectors as ``positron_eval_r``. Submits a
    single semicolon-chained line (Positron's Python console is IPython, whose
    line-by-line multi-line input is glued together unreliably), so *expr* must
    be simple statements, not a compound block.

    Args:
        page: Playwright page for an active Positron session.
        expr: Python expression or simple statement(s).
        timeout: Max milliseconds to wait for output.

    Returns:
        Raw text between the VIP markers, stripped of whitespace.

    """
    start, end = _make_sentinels()
    wrapped = _wrap_python_expr_inline(expr, start, end)
    return _positron_eval(page, wrapped, start, end, _POSITRON_PROMPT_PYTHON, "Python", timeout)


# ---------------------------------------------------------------------------
# VS Code editor-open readback helpers
# ---------------------------------------------------------------------------


def _focus_explorer(page: Page, timeout: int = 30_000, deadline: float | None = None) -> None:
    """Click the Explorer activity-bar tab to move focus off the terminal.

    When the terminal has focus, ``Meta+Shift+P`` / ``Control+Shift+P`` is
    intercepted by the shell rather than opening the command palette.  Clicking
    Explorer first reliably defocuses the terminal.
    """
    try:
        page.get_by_role("tab", name=re.compile(r"Explorer", re.I)).first.click(
            timeout=_step_timeout(timeout, deadline)
        )
    except Exception:  # noqa: BLE001
        # Fallback: click the first action item in the activity bar.
        try:
            page.locator(".activitybar .actions-container .action-item").first.click(
                timeout=_step_timeout(timeout, deadline)
            )
        except Exception:  # noqa: BLE001
            pass


def _dismiss_workspace_trust(
    page: Page, timeout: int = 30_000, deadline: float | None = None
) -> None:
    """Dismiss the Workspace Trust dialog if it is present.

    VS Code shows this dialog when opening files from ``/tmp`` or other paths
    outside the current workspace.  Clicking "Open" grants trust for the window
    session.  Idempotent — no-op when the dialog is absent.
    """
    dialog_block = page.locator(".monaco-dialog-modal-block")
    if dialog_block.count() == 0:
        return
    # Try the "Open" button first (exact text), then fall back to open/trust/yes.
    buttons = dialog_block.locator(".dialog-buttons .monaco-button")
    count = buttons.count()
    for i in range(count):
        btn = buttons.nth(i)
        text = (btn.text_content(timeout=_step_timeout(timeout, deadline)) or "").strip()
        if text == "Open":
            btn.click(timeout=_step_timeout(timeout, deadline))
            return
    for i in range(count):
        btn = buttons.nth(i)
        text = (btn.text_content(timeout=_step_timeout(timeout, deadline)) or "").strip().lower()
        if re.search(r"open|trust|yes", text):
            btn.click(timeout=_step_timeout(timeout, deadline))
            return


def _modifier_key(page: Page) -> str:
    """The shortcut modifier of the browser's platform: ``Meta`` on macOS, else ``Control``.

    VS Code binds its editor and palette shortcuts to Cmd on macOS and Ctrl elsewhere, so a
    ``Meta+W`` pressed on Linux is silently ignored.
    """
    try:
        platform = page.evaluate("navigator.platform")
    except Exception:  # noqa: BLE001 - an unreadable platform falls back to the Linux/Windows keys
        return "Control"
    return "Meta" if isinstance(platform, str) and "Mac" in platform else "Control"


def _run_palette_command(
    page: Page, command: str, timeout: int = 30_000, deadline: float | None = None
) -> None:
    """Run ``>command`` from the command palette and leave the palette closed or advanced.

    Opens the palette with this platform's shortcut first and the other as a fallback, then
    types the command name and presses Enter. The caller moves focus off the terminal first,
    because a focused terminal hands the shortcut to the shell.
    """
    primary = _modifier_key(page)
    fallback = "Meta" if primary == "Control" else "Control"
    page.keyboard.press(f"{primary}+Shift+P")
    pal = page.locator(".quick-input-box input")
    try:
        pal.wait_for(state="visible", timeout=_step_timeout(3_000, deadline))
    except PlaywrightTimeoutError:
        page.keyboard.press(f"{fallback}+Shift+P")
        pal.wait_for(state="visible", timeout=_step_timeout(timeout, deadline))

    pal.fill(f">{command}", timeout=_step_timeout(timeout, deadline))
    page.wait_for_timeout(300)
    pal.press("Enter", timeout=_step_timeout(timeout, deadline))
    page.wait_for_timeout(300)


def _open_file_in_vscode_editor(
    page: Page, abspath: str, timeout: int = 30_000, deadline: float | None = None
) -> None:
    """Open *abspath* in the Monaco editor via the command palette.

    Uses ``>File: Open File`` in the command palette, filling the absolute
    path into the path input.  Dismisses the Workspace Trust dialog afterward.
    The shortcut for the browser's platform is tried first, the other as a fallback.
    With *deadline* every wait and click is also capped by the time left until then.
    """
    _focus_explorer(page, timeout=timeout, deadline=deadline)

    _run_palette_command(page, "File: Open File", timeout=timeout, deadline=deadline)

    fp = page.locator(".quick-input-box input")
    fp.wait_for(state="visible", timeout=_step_timeout(timeout, deadline))
    fp.fill(abspath, timeout=_step_timeout(timeout, deadline))
    page.wait_for_timeout(300)
    fp.press("Enter", timeout=_step_timeout(timeout, deadline))
    page.wait_for_timeout(500)

    _dismiss_workspace_trust(page, timeout=timeout, deadline=deadline)


def _read_vscode_editor_text(
    page: Page, timeout: int = 30_000, deadline: float | None = None
) -> str:
    """Return the inner text of the active Monaco editor view-lines.

    Monaco *virtualizes* ``.view-lines``: only the lines in the current viewport
    are in the DOM. terminal_run appends its done marker to the LAST line of the
    output file, so on a long log (e.g. an rsconnect deploy transcript) the
    marker is scrolled out of view and never appears in ``.view-lines`` --
    terminal_run then polls until timeout despite the command having finished.
    Jump to the end of the file first so the final lines (with the marker) are
    the ones rendered. With *deadline* both waits are also capped by the time left until then.
    """
    loc = page.locator(".editor-instance .view-lines").first
    expect(loc).to_be_visible(timeout=_step_timeout(timeout, deadline))
    # Ctrl+End moves the cursor to the file's end, scrolling the last lines into
    # the rendered viewport. Meta+End covers the macOS keybinding.
    try:
        page.keyboard.press("Control+End")
        page.keyboard.press("Meta+End")
    except Exception:  # noqa: BLE001
        pass
    page.wait_for_timeout(150)
    return loc.inner_text(timeout=_step_timeout(timeout, deadline))


def _close_active_editor(page: Page) -> None:
    """Close the currently active editor tab.

    Used to force a fresh re-open so the editor re-reads file contents from
    disk on the next ``_open_file_in_vscode_editor`` call.
    """
    try:
        page.keyboard.press(f"{_modifier_key(page)}+W")
    except Exception:  # noqa: BLE001 - a failed close only leaves a tab open
        pass
    page.wait_for_timeout(200)


def read_file_via_vscode_editor(page: Page, path: str, timeout: int = 30_000) -> str:
    """Read *path* from the Workbench server by opening it in the Monaco editor.

    Opens the file via the command palette (``>File: Open File``), reads the
    ``.view-lines`` text, and returns it.  The file is read once per call;
    callers that need to re-read a growing file should call this function again
    (each call closes and re-opens the tab to force a fresh disk read).

    Args:
        page: Playwright page for an active VS Code session.
        path: Absolute server-side file path to open.
        timeout: Max milliseconds to wait for the editor to render.

    Returns:
        File contents as a string.

    """
    _open_file_in_vscode_editor(page, path, timeout=timeout)
    return _read_vscode_editor_text(page, timeout=timeout)


# ---------------------------------------------------------------------------
# IDE detection helper
# ---------------------------------------------------------------------------


def _detect_ide(page: Page) -> str:
    """Identify which IDE is rendered on *page*.

    Positron and VS Code both render ``.monaco-workbench``; Positron is
    distinguished by its unique ``.positron-variables`` pane, which is present
    even on the Welcome page before any console starts (``.positron-console`` is
    console-gated and absent until a console session is started — issue #477).
    ``.positron-console`` is accepted as a fallback. Returns one of
    ``"rstudio"``, ``"positron"``, ``"vscode"``, or ``"unknown"``.
    """
    if page.locator(RStudioSession.CONTAINER).count() > 0:
        return "rstudio"
    if (
        page.locator(PositronSession.VARIABLES_PANE).count() > 0
        or page.locator(PositronSession.CONSOLE_PANEL).count() > 0
    ):
        return "positron"
    if page.locator(VSCodeSession.WORKBENCH).count() > 0:
        return "vscode"
    return "unknown"


# ---------------------------------------------------------------------------
# Terminal execution (redirect + readback, no xterm widget scraping)
# ---------------------------------------------------------------------------


def _visible_terminal_input(page: Page):
    """The active integrated-terminal input, as a single-element locator.

    A session can accumulate more than one terminal — notably, VS Code's Python
    extension spawns a second terminal to auto-activate a newly created venv — so
    the bare ``.xterm-helper-textarea`` selector matches multiple elements and
    Playwright's strict mode rejects ``.click()`` / ``.type()`` on it. Only the
    active terminal is visible, so filter to ``:visible``; ``.last`` breaks a
    transient tie while VS Code is mid-switch between terminals. Every keystroke
    goes to the active terminal anyway, and each ``terminal_run`` is
    self-contained (absolute tmpfile paths + marker readback), so which terminal
    receives it does not matter as long as it is a live shell.
    """
    return page.locator(f"{VSCodeSession.TERMINAL_INPUT}:visible").last


def _ensure_terminal_open(page: Page, timeout: int = 30_000) -> bool:
    """Make the IDE's integrated terminal input visible before use.

    A freshly launched session does not start on the terminal: in RStudio the
    Console tab is selected and the Terminal tab's xterm widget is not rendered
    until the tab is activated; in VS Code/Positron no terminal panel exists
    until one is created. ``terminal_run`` therefore cannot assume
    ``.xterm-helper-textarea`` is already present. This helper is idempotent —
    it returns immediately when a terminal input is already visible.

    Returns True when this call opened the terminal, so the caller can let a freshly
    started shell finish initializing before typing into it.
    """
    if page.locator(f"{VSCodeSession.TERMINAL_INPUT}:visible").count() > 0:
        return False

    if page.locator(RStudioSession.CONTAINER).count() > 0:
        # RStudio: activate the Terminal tab in the console pane. Tab ids follow
        # #rstudio_workbench_tab_<name>; clicking creates a terminal on first open.
        term_tab = page.locator("#rstudio_workbench_tab_terminal")
        if term_tab.count() == 0:
            term_tab = page.get_by_role("tab", name=re.compile(r"\bTerminal\b"))
        if term_tab.count() > 0:
            term_tab.first.click()
    elif page.locator(VSCodeSession.WORKBENCH).count() > 0:
        # VS Code / Positron: open the integrated terminal (creates one if none).
        page.keyboard.press("Control+`")
    expect(_visible_terminal_input(page)).to_be_visible(timeout=timeout)
    return True


_TERMINAL_PAGES: weakref.WeakSet = weakref.WeakSet()


def _is_first_terminal_command(page: Page) -> bool:
    """True the first time a page runs a terminal command, and False after that."""
    try:
        if page in _TERMINAL_PAGES:
            return False
        _TERMINAL_PAGES.add(page)
    except TypeError:  # a page that cannot be weakly referenced is treated as already used
        return False
    return True


def _capture_wrapper(cmd: str, tmpfile: str, done_marker: str, donefile: str | None = None) -> str:
    """The one-line shell text that runs *cmd* and records its output and exit status in files.

    Both redirects onto the pre-created files use ``>|``, because a shell with ``noclobber`` set
    refuses a plain ``>`` onto an existing file. The capture files are created owner-only
    (``umask 077`` applies to the ``: >`` that makes them, not to *cmd*), since command output can
    hold credentials and /tmp is shared. The whole
    line does nothing when the capture file already exists, so typing it a second time after a
    first submission that did start cannot run *cmd* twice. An exit trap in the subshell records
    the status, so it is written even in a shell with ``set -e`` on, which ends at a failure.
    """
    precreate = f"( umask 077; : > {tmpfile}"
    done = f'rc=$?; echo "{done_marker}:$rc" >> {tmpfile}'
    if donefile:
        precreate += f"; : > {donefile}"
        done += f'; echo "{done_marker}:$rc" >| {donefile}'
    return (
        f"if [ ! -e {tmpfile} ]; then {precreate} ); "
        f"( trap '{done}' EXIT; {cmd} ) >| {tmpfile} 2>&1; fi"
    )


def _terminal_input_focused(page: Page) -> bool:
    """True when the active element is an integrated-terminal input."""
    try:
        return bool(
            page.evaluate(
                "(sel) => !!document.activeElement && document.activeElement.matches(sel)",
                VSCodeSession.TERMINAL_INPUT,
            )
        )
    except Exception:  # noqa: BLE001 - an unreadable focus state counts as not focused
        return False


def _focus_terminal(page: Page, timeout: int = 30_000) -> None:
    """Give the integrated terminal's input keyboard focus, or raise ExecError.

    A readback leaves focus in an editor (VS Code), or on the Console tab (Positron), and can
    leave a quick input open. Typing then goes to that widget instead of the shell, the command
    never runs, and the failure only shows up as a done-marker timeout. This dismisses any open
    quick input or notification, runs ``Terminal: Focus Terminal`` so the terminal view is the
    active one, focuses its input, and checks that the input really holds focus.
    """
    for _ in range(2):
        page.keyboard.press("Escape")
    try:
        _focus_explorer(page)
        _run_palette_command(page, "Terminal: Focus Terminal", timeout=timeout)
    except Exception:  # noqa: BLE001 - the direct focus and the check below still decide the outcome
        page.keyboard.press("Escape")
    terminal_input = _visible_terminal_input(page)
    expect(terminal_input).to_be_visible(timeout=timeout)
    for _ in range(3):
        terminal_input.focus()
        if _terminal_input_focused(page):
            return
        page.wait_for_timeout(300)
    raise ExecError(
        "terminal_run: the terminal input could not be focused, so the command was not "
        "delivered to a shell. Something else (a quick input, a dialog, the console) holds "
        "keyboard focus."
    )


# Milliseconds to let a terminal created by terminal_run start its shell before the first line.
_NEW_TERMINAL_SETTLE_MS = 3_000


def _retype_terminal_line(
    page: Page, line: str, timeout: int, *, select_terminal_tab: bool = False
) -> None:
    """Refocus the terminal, clear its input with Ctrl+U, and type *line* and Enter once more.

    Called when the capture file could not be confirmed. The line is guarded by the capture file
    (see ``_capture_wrapper``), so if the first submission did start, this one does nothing; and
    Ctrl+U only discards a half-typed line, where Ctrl+C would interrupt a command that is running.
    """
    if select_terminal_tab:
        # Positron's console readback moves the panel to the Console tab; select Terminal again.
        try:
            page.get_by_role("tab", name=re.compile(r"^Terminal\b", re.I)).first.click(
                timeout=3_000
            )
        except Exception:  # noqa: BLE001 - the focus step below still decides the outcome
            pass
    _focus_terminal(page, timeout=timeout)
    terminal_input = _visible_terminal_input(page)
    terminal_input.press("Control+U")
    _deliver_terminal_line(page, terminal_input, line)
    terminal_input.press("Enter")


# Seconds a Positron terminal command has to create its capture file, and the cap on one
# existence check through the R console.
_POSITRON_DELIVERY_WINDOW_S = 20.0
_POSITRON_EXISTS_ATTEMPT_MS = 6_000


def _confirm_positron_delivery(page: Page, tmpfile: str, window_s: float | None = None) -> None:
    """Raise ExecError unless the command's capture file exists within *window_s*.

    The check goes through the Positron console, which keeps answering while the terminal is
    stuck, so a missing file means the line never reached the shell, not that the console is
    unhealthy.
    """
    window_s = _POSITRON_DELIVERY_WINDOW_S if window_s is None else window_s
    deadline = time.monotonic() + window_s
    last_error = "the console did not answer"
    while True:
        try:
            if file_exists(page, tmpfile, timeout=_POSITRON_EXISTS_ATTEMPT_MS, lang="r"):
                return
            last_error = "the file does not exist"
        except Exception as exc:  # noqa: BLE001 - any console error means "not seen yet"
            last_error = f"{type(exc).__name__}: {exc}"
        if time.monotonic() >= deadline:
            raise ExecError(
                f"terminal_run: the command was not delivered to a shell -- its capture file "
                f"{tmpfile!r} did not appear within {window_s:.0f}s. The terminal did not receive "
                f"the typed line. Last check: {last_error}"
            )
        time.sleep(1.0)


def _capture_paths(tag: str) -> tuple[str, str]:
    """Unique (capture file, done file) paths in /tmp, with *tag* in the names when given."""
    uid = uuid.uuid4().hex
    infix = f"{tag}_" if tag else ""
    return f"/tmp/vip_term_{infix}{uid}.txt", f"/tmp/vip_done_{infix}{uid}.txt"


# How long a VS Code terminal command has to create its capture file before terminal_run
# reports it as not delivered. The redirect creates the file the moment the shell starts the
# command, so a file still missing after this window means the shell never received the line.
_DELIVERY_WINDOW_S = 15.0

# The cap and the floor, in milliseconds, on one UI step of a delivery check attempt.
_DELIVERY_STEP_MS = 3_000
_DELIVERY_STEP_FLOOR_MS = 250


def _delivery_step_ms(deadline: float) -> int:
    """The timeout for one UI step: what is left until *deadline*, within the cap and floor."""
    left_ms = int((deadline - time.monotonic()) * 1000)
    return max(_DELIVERY_STEP_FLOOR_MS, min(_DELIVERY_STEP_MS, left_ms))


def _step_timeout(timeout: int, deadline: float | None) -> int:
    """*timeout*, or less when *deadline* leaves less time for this step."""
    return timeout if deadline is None else min(timeout, _delivery_step_ms(deadline))


def _active_editor_label(page: Page, deadline: float | None = None) -> str | None:
    """The file name on the active editor tab, or None when it cannot be read."""
    try:
        label = page.locator(".tabs-container .tab.active .label-name").first.inner_text(
            timeout=_step_timeout(1_000, deadline)
        )
    except Exception:  # noqa: BLE001 - an unreadable tab label leaves the check inconclusive
        return None
    return label.strip() or None


def _confirm_vscode_delivery(
    page: Page, tmpfile: str, window_s: float = _DELIVERY_WINDOW_S
) -> None:
    """Raise ExecError unless the command's capture file shows up within *window_s*.

    The shell creates *tmpfile* as soon as it starts the command, so opening it in the editor
    succeeds only once the command was really delivered. The active tab must be that file: with
    the Open File picker stuck over another tab, reading the editor would read the wrong file and
    confirm a delivery that never happened, and a tab label that cannot be read confirms nothing
    either. Every UI step is capped by the time left in the window. Failing here reports
    "not delivered" in seconds instead of the full done-marker timeout.
    """
    deadline = time.monotonic() + window_s
    last_error = "no attempt completed"
    while True:
        try:
            _open_file_in_vscode_editor(page, tmpfile, deadline=deadline)
            _read_vscode_editor_text(page, deadline=deadline)
            label = _active_editor_label(page, deadline=deadline)
            expected = tmpfile.rsplit("/", 1)[-1]
            if label != expected:
                raise ExecError(
                    f"the active editor is {label!r}, not the capture file {expected!r}"
                )
            _close_active_editor(page)
            return
        except Exception as exc:  # noqa: BLE001 - any readback failure means "not seen yet"
            last_error = f"{type(exc).__name__}: {exc}"
            page.keyboard.press("Escape")
        if time.monotonic() >= deadline:
            raise ExecError(
                f"terminal_run: the command was not delivered to a shell -- its capture file "
                f"{tmpfile!r} did not appear within {window_s:.0f}s. The terminal did not receive "
                f"the typed line (focus was elsewhere). Last readback error: {last_error}"
            )
        time.sleep(1.0)


# Max characters of captured output quoted in a timeout message. Enough to show
# a clone's progress lines or a shell error, without pasting a whole build log
# into a pytest failure.
_TIMEOUT_CONTENT_CHARS = 400


def _timeout_diagnostics(
    last_content: str | None,
    last_readback_error: str | None,
    readback_successes: int,
) -> str:
    """Explain a ``terminal_run`` timeout from what the polling loop observed.

    A timeout only ever says the done marker never appeared. That is consistent
    with three unrelated faults, and the caller cannot act until they are told
    apart:

    * the readback never worked -- the console never became usable, so nothing is
      known about the command itself (report the readback error, not the command);
    * the readback worked and the file was empty -- the command never started, so
      the terminal never received the typed input;
    * the readback worked and the file held output -- the command started and was
      still running when the budget ran out, so the timeout is the thing to
      question.

    Returns a sentence for each case, with the captured output tail truncated to
    :data:`_TIMEOUT_CONTENT_CHARS`.
    """
    if readback_successes == 0:
        detail = last_readback_error or "no error recorded"
        return (
            "The capture file was never read back successfully "
            f"({readback_successes} successful reads), so the command's own progress is "
            f"unknown -- the console, not the command, is the likely fault. "
            f"Last readback error: {detail}"
        )

    content = last_content or ""
    if not content.strip():
        return (
            f"The capture file read back empty after {readback_successes} successful "
            "reads, so the command appears never to have started -- suspect the "
            "terminal never received the typed command."
        )

    tail = content[-_TIMEOUT_CONTENT_CHARS:]
    elided = "..." if len(content) > _TIMEOUT_CONTENT_CHARS else ""
    return (
        f"The capture file read back after {readback_successes} successful reads but "
        "never contained the done marker, so the command started and was still "
        f"running when the budget expired. Last captured output: {elided}{tail!r}"
    )


def terminal_run(
    page: Page,
    cmd: str,
    timeout: int = 30_000,
    *,
    readback_lang: str = "r",
    tag: str = "",
) -> str:
    """Run a shell command in the IDE terminal using redirect + readback.

    Redirects stdout/stderr to a unique temp file and appends a done marker
    to the file.  Polls for the done marker using a DOM-rendered console eval
    rather than scraping the xterm canvas/WebGL terminal widget.

    Strategy:
    1. Ensure the IDE terminal is open (activate the RStudio Terminal tab or
       create a VS Code/Positron terminal) so its input is present.
    2. Type ``( {cmd} ) > {tmpfile} 2>&1; echo "{done_marker}:$?" >> {tmpfile}``
       in the terminal input (``.xterm-helper-textarea``).  *cmd* is wrapped in
       a subshell so the redirect captures its whole output even when *cmd*
       contains ``||`` / ``&&`` (shell precedence would otherwise bind the
       redirect to the last operand only).  The marker is appended with ``;``
       rather than ``&&`` so it is always written, even when *cmd* fails -- see
       issue #439.
    3. Press Enter to execute.
    4. Poll for the done marker:
       - RStudio/Positron: call ``read_file`` (console eval, fresh each call).
       - VS Code: open the file once in the Monaco editor, then loop:
         read ``.view-lines``; if done_marker present → done; else close tab
         and re-open so the editor re-reads from disk.
    5. Once the marker appears, parse the exit code appended to it. A
       non-zero exit code raises ``ExecError`` immediately with the captured
       output, instead of waiting out the full timeout.

    Args:
        page: Playwright page for an active IDE session.
        cmd: Shell command to run.
        timeout: Max milliseconds to wait for completion.
        readback_lang: ``"r"`` (default) reads back via the R console;
            ``"python"`` reads back via the Python REPL.  Pass ``"python"``
            for pure VS Code sessions without Positron.
        tag: Word put in the capture file names, so a caller's files can be told apart.

    Returns:
        Captured stdout/stderr of the command as a string.

    Raises:
        ExecError: *cmd* exited with a non-zero status (message includes the
            exit code and captured output); the done marker never appeared
            within *timeout*; or, for Positron, the console's own status label
            was observed reading "Starting" continuously for longer than
            _POSITRON_WEDGED_THRESHOLD_S, in which case this raises early
            (see issue #390) instead of waiting out the full *timeout*.

    Note:
        The VS Code editor-open polling path is UNVALIDATED and pending a live
        git_ops run.  The open/close/re-read loop may be slow; it will be tuned
        during live validation.

    """
    done_marker = f"VIP_DONE_{uuid.uuid4().hex}"
    # Separate one-line sentinel file holding only the done marker + exit code.
    # The VS Code readback opens files in the Monaco editor, which *virtualizes*
    # long content (only the viewport renders), so on a long log the marker --
    # always the last line -- can be scrolled out of view and never detected,
    # timing out a command that actually finished. Polling a dedicated one-line
    # file sidesteps virtualization entirely; the full output is read from
    # tmpfile once the marker appears.
    tmpfile, donefile = _capture_paths(tag)
    # Wrap *cmd* in a subshell so the ``> {tmpfile}`` redirect captures the
    # entire command's stdout/stderr regardless of any ``||`` / ``&&`` / ``;``
    # inside *cmd*. Without the group, shell precedence binds the redirect to
    # only the last operand -- e.g. ``command -v python3 || command -v python``
    # sends the ``python3`` hit to the visible terminal, not the file, so
    # terminal_run returns "" with exit 0 (which then runs ``'' -m venv``).
    shell_cmd = _capture_wrapper(cmd, tmpfile, done_marker, donefile)

    ide = _detect_ide(page)

    opened = _ensure_terminal_open(page, timeout=timeout)
    first_command = _is_first_terminal_command(page)
    if ide in ("vscode", "positron"):
        if opened:
            # A just-created terminal's shell is still loading its profile; a line typed
            # before it reads input can be dropped, which shows up as a command that never ran.
            page.wait_for_timeout(_NEW_TERMINAL_SETTLE_MS)
        if not first_command:
            # The first command in a session types into the terminal the way it always did; the
            # palette-driven refocus is for later commands, after a readback has moved focus away.
            # A first command that still goes missing is caught by the delivery check below.
            _focus_terminal(page, timeout=timeout)
    terminal_input = _visible_terminal_input(page)
    # _deliver_terminal_line focuses rather than clicks: the xterm textarea only
    # needs keyboard focus to receive input, and a pointer click is intercepted
    # by the terminal panel's "Terminal actions" toolbar overlay (which sits over
    # the textarea), timing out the click. focus() is not subject to
    # pointer-event interception.
    _deliver_terminal_line(page, terminal_input, shell_cmd)
    terminal_input.press("Enter")

    deadline = time.monotonic() + timeout / 1000.0
    poll_interval = 1.0

    # Readback bookkeeping, reported if this call times out. A timeout means the
    # marker never appeared, but *why* splits three ways -- the command never
    # started, it is still running, or it finished and the readback could not be
    # read -- and only these values distinguish them. See _timeout_diagnostics.
    last_content: str | None = None
    last_readback_error: str | None = None
    readback_successes = 0

    if ide == "positron":
        try:
            _confirm_positron_delivery(page, tmpfile)
        except ExecError:
            _retype_terminal_line(page, shell_cmd, timeout, select_terminal_tab=True)
            _confirm_positron_delivery(page, tmpfile)
        # The completion budget starts once the command is known to have started.
        deadline = time.monotonic() + timeout / 1000.0

    if ide == "vscode":
        try:
            _confirm_vscode_delivery(page, tmpfile)
        except ExecError:
            # The capture file is created the moment the shell starts the command, so its
            # absence proves the line never ran. Clear whatever was typed and send it once more;
            # a second miss is reported as not delivered.
            _retype_terminal_line(page, shell_cmd, timeout)
            _confirm_vscode_delivery(page, tmpfile)
        deadline = time.monotonic() + timeout / 1000.0
        # VS Code: poll the one-line sentinel file (donefile) in the Monaco
        # editor. It is a single line, so Monaco's viewport virtualization
        # cannot hide it (the failure mode when polling the full, possibly long,
        # output file). Once the marker appears, read the full output from
        # tmpfile once for the return value.
        while time.monotonic() < deadline:
            try:
                _open_file_in_vscode_editor(page, donefile, timeout=5_000)
                marker_text = _read_vscode_editor_text(page, timeout=5_000)
                _close_active_editor(page)
                readback_successes += 1
                last_content = marker_text
            except Exception as exc:  # noqa: BLE001
                marker_text = ""
                last_readback_error = f"{type(exc).__name__}: {exc}"
            parsed = _parse_done_marker(marker_text, done_marker)
            if parsed is None:
                # The sentinel file does not exist until the command finishes, so a poll can
                # leave the Open File picker waiting on a path that is not there yet.
                page.keyboard.press("Escape")
            if parsed is not None:
                _, exit_code = parsed
                # Read the actual command output (best-effort; the marker already
                # gave us the exit status, so a flaky output read is non-fatal).
                output = ""
                try:
                    _open_file_in_vscode_editor(page, tmpfile, timeout=5_000)
                    full = _read_vscode_editor_text(page, timeout=5_000)
                    _close_active_editor(page)
                    out_parsed = _parse_done_marker(full, done_marker)
                    output = out_parsed[0] if out_parsed is not None else full
                except Exception:  # noqa: BLE001
                    pass
                if exit_code != 0:
                    raise ExecError(
                        f"terminal_run: command {cmd!r} exited with status {exit_code}: {output}"
                    )
                return output
            time.sleep(poll_interval)
    else:
        # RStudio / Positron: poll via DOM console eval (read_file handles routing).
        # A cold Positron session discovers interpreters and starts its console
        # asynchronously, so read_file can raise (no console yet / output not
        # captured) on early polls; treat those as "not ready" and keep polling
        # until the deadline. RStudio's console is ready immediately, so its
        # ExecError is a real failure and stays fatal (as in the VS Code branch);
        # only the Positron cold-start ExecError is retried.
        #
        # Positron attempts are capped to _POSITRON_READBACK_ATTEMPT_MS rather than
        # given the full remaining budget: read_file's Positron path blocks for its
        # entire timeout before giving up, so handing it the whole remaining budget
        # on every attempt means one unresponsive attempt starves every retry this
        # loop was meant to make (see issue #390). RStudio keeps the original
        # full-remaining-budget behavior -- its console is ready immediately, so
        # there is nothing to retry around.
        positron_wedged_since: float | None = None
        while time.monotonic() < deadline:
            remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
            if ide == "positron":
                # Distinguish "kernel still warming up" from "kernel wedged and
                # will never accept input": if the console's own status label has
                # read "Starting" continuously for longer than any legitimate cold
                # start should take, stop burning the rest of the timeout finding
                # that out the hard way. A missing/unreadable label (None) is
                # treated as "unknown, not wedged" -- it never triggers this path,
                # so an older Positron build without this element, or a console
                # that is genuinely idle, behaves exactly as before.
                state = _positron_console_state_label(page)
                if state and state.strip().lower() == "starting":
                    if positron_wedged_since is None:
                        positron_wedged_since = time.monotonic()
                    elif time.monotonic() - positron_wedged_since > _POSITRON_WEDGED_THRESHOLD_S:
                        raise ExecError(
                            "terminal_run: Positron console has read 'Starting' continuously "
                            f"for over {_POSITRON_WEDGED_THRESHOLD_S:.0f}s -- the interpreter "
                            "kernel appears wedged and unlikely to ever accept execute requests "
                            "(see issue #390). Failing fast instead of waiting out the full "
                            f"{timeout}ms timeout."
                        )
                else:
                    positron_wedged_since = None
                attempt_ms = min(remaining_ms, _POSITRON_READBACK_ATTEMPT_MS)
            else:
                attempt_ms = remaining_ms
            try:
                content = read_file(page, tmpfile, timeout=attempt_ms, lang=readback_lang)
            except ExecError as exc:
                last_readback_error = f"ExecError: {exc}"
                if ide == "positron":
                    time.sleep(poll_interval)
                    continue
                raise
            except Exception as exc:  # noqa: BLE001
                last_readback_error = f"{type(exc).__name__}: {exc}"
                time.sleep(poll_interval)
                continue
            readback_successes += 1
            last_content = content
            parsed = _parse_done_marker(content, done_marker)
            if parsed is not None:
                output, exit_code = parsed
                if exit_code != 0:
                    raise ExecError(
                        f"terminal_run: command {cmd!r} exited with status {exit_code}: {output}"
                    )
                return output
            time.sleep(poll_interval)

    raise ExecError(
        f"terminal_run timed out after {timeout}ms waiting for done marker in {tmpfile!r}. "
        + _timeout_diagnostics(last_content, last_readback_error, readback_successes)
    )


def _script_with_self_delete(shell_cmd: str) -> str:
    """*shell_cmd* preceded by a step that deletes the script file it was read from."""
    return f'rm -f -- "$0"; {shell_cmd}'


def _r_launch_expr(shell_cmd: str) -> str:
    """The R expression that starts *shell_cmd* in bash in the background, as the session user.

    The command is written to an owner-only temporary script that deletes itself, and bash runs
    that file, so a credential in the command never appears in a process's argument list. The
    command goes in an R raw string so no quote or backslash in it needs escaping. ``wait =
    FALSE`` returns the console at once, so the readback polls the capture file meanwhile.
    """
    script = _script_with_self_delete(shell_cmd)
    delimiter = "-----"
    while f'){delimiter}"' in script:
        delimiter += "-"
    raw = f'r"{delimiter}({script}){delimiter}"'
    return (
        'invisible(local({f <- tempfile(fileext = ".sh"); file.create(f); Sys.chmod(f, "0600"); '
        f"writeLines({raw}, f); "
        'system2("bash", shQuote(f), wait = FALSE, stdout = FALSE, stderr = FALSE)}))'
    )


def _python_launch_expr(shell_cmd: str) -> str:
    """The Python statement chain that does what ``_r_launch_expr`` does, for a Python console."""
    script = _script_with_self_delete(shell_cmd)
    return (
        "import os, subprocess, tempfile; fd, p = tempfile.mkstemp(suffix='.sh'); "
        f"os.write(fd, {script!r}.encode()); os.close(fd); "
        "_ = subprocess.Popen(['bash', p], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, "
        "stderr=subprocess.DEVNULL, start_new_session=True)"
    )


def positron_shell_run(
    page: Page,
    cmd: str,
    timeout: int = 30_000,
    *,
    readback_lang: str = "r",
    tag: str = "",
) -> str:
    """Run a shell command from Positron's R console and return its captured output.

    Same contract as ``terminal_run`` (the command's output and a done marker with its exit
    status go to a capture file, which is read back until the marker appears), but the command is
    started with ``system2("bash", ...)`` through the R console instead of typed into the
    integrated terminal, which intermittently drops typed lines. It runs as the session user.

    Raises:
        ExecError: *cmd* exited non-zero, or the done marker did not appear within *timeout*.

    """
    done_marker = f"VIP_DONE_{uuid.uuid4().hex}"
    # The done file is not read here; CI diagnostics use it to report the exit status alone.
    tmpfile, donefile = _capture_paths(tag)
    shell_cmd = _capture_wrapper(cmd, tmpfile, done_marker, donefile)
    # Launch through whichever console is active, as read_file does.
    if _positron_console_language(page, timeout) == "r":
        positron_eval_r(page, _r_launch_expr(shell_cmd), timeout=timeout)
    else:
        positron_eval_python(page, _python_launch_expr(shell_cmd), timeout=timeout)

    deadline = time.monotonic() + timeout / 1000.0
    last_content: str | None = None
    last_readback_error: str | None = None
    readback_successes = 0
    while time.monotonic() < deadline:
        remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
        attempt_ms = min(remaining_ms, _POSITRON_READBACK_ATTEMPT_MS)
        try:
            content = read_file(page, tmpfile, timeout=attempt_ms, lang="r")
        except ExecError as exc:
            last_readback_error = f"ExecError: {exc}"
            time.sleep(1.0)
            continue
        readback_successes += 1
        last_content = content
        parsed = _parse_done_marker(content, done_marker)
        if parsed is not None:
            output, exit_code = parsed
            if exit_code != 0:
                raise ExecError(
                    f"positron_shell_run: command {cmd!r} exited with status {exit_code}: {output}"
                )
            return output
        time.sleep(1.0)
    raise ExecError(
        f"positron_shell_run timed out after {timeout}ms waiting for done marker in {tmpfile!r}. "
        + _timeout_diagnostics(last_content, last_readback_error, readback_successes)
    )


# ---------------------------------------------------------------------------
# Filesystem readback
# ---------------------------------------------------------------------------


def file_exists(page: Page, path: str, timeout: int = 30_000, *, lang: str = "r") -> bool:
    """Check whether *path* exists on the Workbench server via a console expression.

    Auto-detects the IDE (RStudio, Positron, VS Code) and routes to the
    appropriate eval helper:
    - RStudio: R console via ``rstudio_eval``.
    - Positron: R or Python console via ``positron_eval_r`` / ``positron_eval_python``.
    - VS Code: runs a shell check via ``terminal_run`` (``[ -e path ]``) and
      inspects the output; no interpreter console is available.

    Args:
        page: Playwright page for an active IDE session.
        path: Server-side file path to check.
        timeout: Max milliseconds to wait for output.
        lang: ``"r"`` (default) or ``"python"``.  Ignored for VS Code (always
            uses the terminal).

    Returns:
        True if the file exists, False otherwise.

    """
    ide = _detect_ide(page)
    if ide == "positron":
        # Route to whichever interpreter the console actually started, not the
        # caller's assumed language (Positron auto-starts R or Python).
        if _positron_console_language(page, timeout) == "r":
            result = positron_eval_r(page, f'file.exists("{path}")', timeout=timeout)
            return "TRUE" in result
        result = positron_eval_python(
            page, f'import os; print(os.path.exists("{path}"))', timeout=timeout
        )
        return "True" in result
    if ide == "vscode":
        # VS Code has no interpreter console: run the check via the terminal and
        # read the marker back via the editor-open path.
        # Use an ``if`` form so the redirect in terminal_run ({cmd} > tmpfile)
        # captures both branches. A bare ``A && B || C`` would bind the redirect
        # to ``C`` only, dropping VIP_EXISTS when the path exists.
        output = terminal_run(
            page,
            f"if [ -e {path} ]; then echo VIP_EXISTS; else echo VIP_MISSING; fi",
            timeout=timeout,
            readback_lang=lang,
        )
        return "VIP_EXISTS" in output
    # RStudio (and unknown — fall back to RStudio R path)
    result = rstudio_eval(page, f'file.exists("{path}")', timeout=timeout)
    return "TRUE" in result


def _read_file_python_expr(path: str) -> str:
    """The Python expression that prints *path*, or nothing when it does not exist."""
    return f'print(open("{path}").read() if __import__("os").path.exists("{path}") else "")'


def read_file(page: Page, path: str, timeout: int = 30_000, *, lang: str = "r") -> str:
    """Read the contents of *path* from the Workbench server via a console expression.

    Auto-detects the IDE (RStudio, Positron, VS Code) and routes to the
    appropriate eval helper:
    - RStudio: R console via ``rstudio_eval``.
    - Positron: R or Python console via ``positron_eval_r`` / ``positron_eval_python``.
    - VS Code: editor-open via ``read_file_via_vscode_editor`` — opens the file
      in Monaco and reads the rendered ``.view-lines`` text.

    Args:
        page: Playwright page for an active IDE session.
        path: Server-side file path to read.
        timeout: Max milliseconds to wait for output.
        lang: ``"r"`` (default) or ``"python"``.  Ignored for VS Code (always
            uses the editor-open path).

    Returns:
        File contents as a string.

    Raises:
        ExecError: If the expression output cannot be captured.

    """
    ide = _detect_ide(page)
    if ide == "positron":
        # Route to whichever interpreter the console actually started, not the
        # caller's assumed language (Positron auto-starts R or Python).
        if _positron_console_language(page, timeout) == "r":
            return positron_eval_r(page, _read_file_r_expr(path), timeout=timeout)
        # Simple expression (no compound block) so it runs on one line in IPython.
        # A file that does not exist yet reads as empty, as on the R path: an error would drop
        # the end marker and use up the whole timeout.
        return positron_eval_python(page, _read_file_python_expr(path), timeout=timeout)
    if ide == "vscode":
        return read_file_via_vscode_editor(page, path, timeout=timeout)
    # RStudio (and unknown — fall back to RStudio R path)
    return rstudio_eval(page, _read_file_r_expr(path), timeout=timeout)
