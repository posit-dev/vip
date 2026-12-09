"""Tests for versioned Workbench page-object resolution.

Covers ``get_homepage`` (versioned page-object factory) and
``dismiss_new_session_dialog``, both in ``vip.clients.workbench_pages``, plus
the cross-build coverage of the ``RStudioSession`` Workbench Jobs selectors.
"""

from __future__ import annotations

import re
from typing import ClassVar

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from vip.clients.workbench_pages import (
    Homepage,
    Homepage_2026_05,
    NewSessionDialog,
    dismiss_new_session_dialog,
    get_homepage,
    parse_workbench_version,
)
from vip.version import ProductVersion
from vip_tests.workbench.pages.rstudio_session import RStudioSession


class TestGetHomepage:
    def test_below_threshold_returns_baseline(self):
        assert get_homepage("2026.04.9") is Homepage

    def test_well_below_range_returns_baseline(self):
        assert get_homepage("2020.01.0") is Homepage

    def test_exact_threshold_returns_new_class(self):
        assert get_homepage("2026.05.0") is Homepage_2026_05

    def test_above_threshold_returns_new_class(self):
        assert get_homepage("2027.01.0") is Homepage_2026_05

    def test_accepts_product_version_instance(self):
        assert get_homepage(ProductVersion("2026.05.0")) is Homepage_2026_05
        assert get_homepage(ProductVersion("2026.04.0")) is Homepage

    def test_none_falls_back_to_baseline(self):
        assert get_homepage(None) is Homepage

    def test_unparseable_string_falls_back_to_baseline(self):
        assert get_homepage("not-a-version") is Homepage

    def test_new_class_overrides_only_the_delta(self):
        # Homepage_2026_05 should be a real subclass, inheriting everything
        # else unchanged, and only overriding SESSION_DETAILS_DIALOG.
        assert issubclass(Homepage_2026_05, Homepage)
        assert Homepage_2026_05.SESSION_DETAILS_DIALOG != Homepage.SESSION_DETAILS_DIALOG
        assert Homepage_2026_05.POSIT_LOGO == Homepage.POSIT_LOGO
        assert Homepage_2026_05.NEW_SESSION_BUTTON == Homepage.NEW_SESSION_BUTTON


class TestParseWorkbenchVersion:
    """Cover ``parse_workbench_version`` against real homepage footer strings.

    The three "real" cases below are the exact footer text captured from live
    Workbench deployments (2026.01, 2026.06, 2026.07), so the regex is anchored
    to formats that actually ship, not an invented shape.
    """

    # (footer_text, expected_version_substring)
    REAL_FOOTERS: ClassVar[list[tuple[str, str]]] = [
        ('Posit Workbench 2026.01.0+392.pro5, "Apple Blossom" (7534b903).', "2026.01.0+392.pro5"),
        ('Posit Workbench 2026.06.0+242.pro13, "Blue Plumbago" (e0e0c3b7).', "2026.06.0+242.pro13"),
        (
            'Posit Workbench 2026.07.0+139.pro9, "Pacific Dogwood" (f028a7ae).',
            "2026.07.0+139.pro9",
        ),
    ]

    @pytest.mark.parametrize(("footer", "expected"), REAL_FOOTERS)
    def test_extracts_version_from_real_footers(self, footer, expected):
        assert parse_workbench_version(footer) == expected

    @pytest.mark.parametrize(("footer", "expected"), REAL_FOOTERS)
    def test_parsed_output_feeds_product_version(self, footer, expected):
        # The whole point of the substring shape: it must parse with
        # ProductVersion (which then ignores the +build metadata for ordering).
        parsed = parse_workbench_version(footer)
        assert parsed is not None
        pv = ProductVersion(parsed)
        assert (pv.year, pv.month, pv.patch) == (
            int(expected[:4]),
            int(expected[5:7]),
            int(expected.split("+")[0].rsplit(".", 1)[1]),
        )

    def test_build_metadata_ignored_in_comparison(self):
        # Config carries the plain "2026.07.0"; the footer carries build metadata.
        # ProductVersion must treat them as equal.
        running = parse_workbench_version(self.REAL_FOOTERS[2][0])
        assert ProductVersion(running) == ProductVersion("2026.07.0")

    def test_plain_version_without_build_metadata(self):
        assert parse_workbench_version("Posit Workbench 2025.09.1, foo") == "2025.09.1"

    def test_prerelease_suffix_is_captured(self):
        assert (
            parse_workbench_version("Posit Workbench 2026.08.0-daily.20260801+9.pro1, x")
            == "2026.08.0-daily.20260801+9.pro1"
        )

    def test_returns_none_when_no_version_present(self):
        assert parse_workbench_version("Posit Workbench, welcome back") is None

    def test_returns_none_for_empty_string(self):
        assert parse_workbench_version("") is None

    def test_returns_none_when_prefix_missing(self):
        # A bare version with no "Posit Workbench" prefix is not our footer.
        assert parse_workbench_version("Some other product 2026.07.0") is None


class _FakeLocator:
    """A locator in the fake page; ``scoped`` is True once filtered to New Session."""

    def __init__(self, page: _FakeDialogPage, kind: str, *, scoped: bool = False):
        self._page = page
        self._kind = kind
        self._scoped = scoped

    def _use(self) -> None:
        if not self._scoped:
            self._page.calls.append(f"unscoped-{self._kind}")

    @property
    def first(self) -> _FakeLocator:
        return self

    def filter(self, *, has: _FakeLocator) -> _FakeLocator:
        self._page.filtered_by = (has._kind, has._page.last_has_text)
        return _FakeLocator(self._page, "dialog", scoped=True)

    def locator(self, selector: str) -> _FakeLocator:
        self._use()
        assert selector == NewSessionDialog.CANCEL_BUTTON
        return _FakeLocator(self._page, "cancel", scoped=self._scoped)

    def count(self) -> int:
        if self._kind == "visible-dialogs":
            return (1 if self._page.open else 0) + self._page.other_dialogs
        self._use()
        if self._kind == "cancel":
            return 1 if self._page.has_cancel else 0
        return 1 if self._page.open else 0

    def is_visible(self) -> bool:
        self._use()
        return self._page.open

    def click(self, timeout: float | None = None) -> None:
        self._use()
        self._page.calls.append("click-cancel")
        if self._page.click_error is not None:
            raise self._page.click_error
        # Models the exit animation: the dialog stays visible until waited on.
        self._page.closing = self._page.cancel_closes

    def press(self, key: str, timeout: float | None = None) -> None:
        self._use()
        self._page.calls.append(f"press-{key}")
        if self._page.escape_closes:
            self._page.closing = True

    def wait_for(self, state: str, timeout: float | None = None) -> None:
        self._use()
        self._page.calls.append(f"wait-{state}")
        if self._page.closing:
            self._page.open = False
        if self._page.open:
            raise PlaywrightTimeoutError("dialog still visible")


class _FakeKeyboard:
    """A page-wide key press would reach whichever modal has focus."""

    def __init__(self, page: _FakeDialogPage):
        self._page = page

    def press(self, key: str) -> None:
        self._page.calls.append(f"unscoped-keyboard-{key}")


class _FakeDialogPage:
    """Just enough of a Playwright ``Page`` to drive the dismiss helper.

    Any locator used without first being filtered to the New Session dialog
    records an ``unscoped-*`` call, so a test fails if the helper could act on
    another open modal.
    """

    def __init__(
        self,
        *,
        has_cancel: bool,
        cancel_closes: bool = True,
        escape_closes: bool = True,
        click_error: Exception | None = None,
        other_dialogs: int = 0,
    ):
        self.open = True
        self.other_dialogs = other_dialogs
        self.closing = False
        self.has_cancel = has_cancel
        self.cancel_closes = cancel_closes
        self.escape_closes = escape_closes
        self.click_error = click_error
        self.calls: list[str] = []
        self.filtered_by: tuple[str, re.Pattern[str] | str | None] | None = None
        self.last_has_text: re.Pattern[str] | str | None = None
        self.keyboard = _FakeKeyboard(self)

    def locator(
        self, selector: str, *, has_text: re.Pattern[str] | str | None = None
    ) -> _FakeLocator:
        self.last_has_text = has_text
        kinds = {
            NewSessionDialog.DIALOG: "dialog",
            NewSessionDialog.TITLE: "title",
            NewSessionDialog.CANCEL_BUTTON: "cancel",
            f"{NewSessionDialog.DIALOG}:visible": "visible-dialogs",
        }
        return _FakeLocator(self, kinds[selector])


class TestDismissNewSessionDialog:
    def test_cancel_selector_covers_both_dialog_generations(self):
        assert "#modalCancelBtn" in NewSessionDialog.CANCEL_BUTTON
        assert "button:text-is('Cancel')" in NewSessionDialog.CANCEL_BUTTON

    def test_acts_only_on_the_new_session_dialog(self):
        page = _FakeDialogPage(has_cancel=True)
        dismiss_new_session_dialog(page)
        assert page.filtered_by is not None
        kind, title = page.filtered_by
        assert kind == "title"
        assert isinstance(title, re.Pattern)
        assert title.search("New Session")
        assert title.search(" New Session ")
        assert not title.search("New Session Settings")
        assert not [c for c in page.calls if c.startswith("unscoped-")]

    def test_clicks_cancel_when_present(self):
        page = _FakeDialogPage(has_cancel=True)
        dismiss_new_session_dialog(page)
        assert not page.open
        assert page.calls == ["click-cancel", "wait-hidden"]

    def test_presses_escape_when_no_cancel_button(self):
        page = _FakeDialogPage(has_cancel=False)
        dismiss_new_session_dialog(page)
        assert not page.open
        assert page.calls == ["press-Escape", "wait-hidden"]

    def test_falls_back_to_escape_when_cancel_does_not_close(self):
        page = _FakeDialogPage(has_cancel=True, cancel_closes=False)
        dismiss_new_session_dialog(page)
        assert not page.open
        assert page.calls == ["click-cancel", "wait-hidden", "press-Escape", "wait-hidden"]

    def test_falls_back_to_escape_when_cancel_click_fails(self):
        page = _FakeDialogPage(has_cancel=True, click_error=PlaywrightError("detached"))
        dismiss_new_session_dialog(page)
        assert not page.open
        assert page.calls == ["click-cancel", "press-Escape", "wait-hidden"]

    @pytest.mark.parametrize("has_cancel", [True, False])
    def test_escape_is_sent_to_the_dialog_not_the_page(self, has_cancel):
        page = _FakeDialogPage(has_cancel=has_cancel, cancel_closes=False)
        dismiss_new_session_dialog(page)
        assert "press-Escape" in page.calls
        assert not [c for c in page.calls if c.startswith("unscoped-")]

    @pytest.mark.parametrize("has_cancel", [True, False])
    def test_no_escape_when_another_dialog_is_visible(self, has_cancel):
        page = _FakeDialogPage(has_cancel=has_cancel, cancel_closes=False, other_dialogs=1)
        dismiss_new_session_dialog(page)
        assert page.open
        assert not [c for c in page.calls if "Escape" in c]

    def test_never_raises_when_dialog_stays_open(self):
        page = _FakeDialogPage(
            has_cancel=True,
            escape_closes=False,
            click_error=PlaywrightTimeoutError("not actionable"),
        )
        dismiss_new_session_dialog(page)
        assert page.open
        assert page.calls == ["click-cancel", "press-Escape", "wait-hidden"]


class TestRStudioSessionWorkbenchJobsSelectors:
    """Lock the Workbench Jobs selectors' cross-build coverage.

    These constants OR-join current and legacy RStudio Pro IDs so the
    ``test_workbench_job`` scenario survives the "workbench_jobs" (underscore)
    vs "workbenchjobs" (no underscore) ID drift documented in the class. The
    selectors are only exercised against a live IDE, so these string-level
    assertions are the only automated guard against a "cleanup" silently
    dropping a variant and reintroducing the false-negative skip.
    """

    def test_tab_matches_both_id_forms(self):
        assert "#rstudio_workbench_tab_workbench_jobs" in RStudioSession.WORKBENCH_JOBS_TAB
        assert "#rstudio_workbench_tab_workbenchjobs" in RStudioSession.WORKBENCH_JOBS_TAB

    def test_panel_matches_both_id_forms(self):
        assert "#rstudio_workbench_panel_workbench_jobs" in RStudioSession.WORKBENCH_JOBS_PANEL
        assert "#rstudio_workbench_panel_workbenchjobs" in RStudioSession.WORKBENCH_JOBS_PANEL

    def test_tab_avoids_substring_match_that_collides_with_panel(self):
        # A substring match such as [id*='workbench_jobs'] would also match the
        # panel id, resolving the tab locator to two elements and tripping
        # Playwright strict mode. Keep the tab locator to exact IDs (plus the
        # text fallback) so it targets exactly one element.
        assert "[id*='workbench_jobs']" not in RStudioSession.WORKBENCH_JOBS_TAB
        assert "[id*='workbenchjobs']" not in RStudioSession.WORKBENCH_JOBS_TAB

    def test_new_button_and_submit_button_target_current_ids(self):
        assert "#rstudio_tb_startworkbenchjob" in RStudioSession.WORKBENCH_JOB_NEW_BUTTON
        assert "Start Workbench Job" in RStudioSession.WORKBENCH_JOB_NEW_BUTTON
        assert "#rstudio_dlg_ok" in RStudioSession.WORKBENCH_JOB_SUBMIT_BUTTON

    def test_script_field_targets_the_readonly_picker_by_id(self):
        # The Workbench Job script field is a readonly FileChooserTextBox; the
        # step must never fill() it. Guard the exact id so a future selector
        # broadening does not accidentally reintroduce the .fill() timeout bug.
        assert RStudioSession.WORKBENCH_JOB_SCRIPT_INPUT == "#rstudio_tbb_text_pro_job_script"

    def test_script_browse_button_targets_current_id(self):
        # Browse... button that opens the Choose File dialog (verified live CDP).
        assert (
            "#rstudio_tbb_button_pro_job_script"
            in RStudioSession.WORKBENCH_JOB_SCRIPT_BROWSE_BUTTON
        )

    def test_file_chooser_selectors_target_current_ids(self):
        assert "#file_dialog_name_prompt" in RStudioSession.FILE_CHOOSER_NAME_INPUT
        assert "#rstudio_file_accept_open" in RStudioSession.FILE_CHOOSER_OPEN_BUTTON
        assert "Open" in RStudioSession.FILE_CHOOSER_OPEN_BUTTON
