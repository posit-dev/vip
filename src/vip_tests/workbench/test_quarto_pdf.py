"""Step definitions for the Workbench Quarto PDF render check.

A TinyTeX install that only root can write to lets LuaLaTeX run for root and fail
for everyone else, because it cannot create its font cache. The scenario renders a
small document with ``pdf-engine: lualatex`` from a normal user session, with the
user's own home directory and TeX settings, so that failure shows up here. The
command and its result parsing live in ``quarto_pdf.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import NoReturn

import pytest
from playwright.sync_api import Page, expect
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from pytest_bdd import given, scenario, then, when

from vip import attest
from vip.clients.workbench_pages import Homepage, NewSessionDialog, dismiss_new_session_dialog
from vip.timeouts import timeout_scale
from vip_tests.workbench.conftest import (
    TIMEOUT_CLEANUP,
    TIMEOUT_DIALOG,
    TIMEOUT_IDE_LOAD,
    TIMEOUT_PAGE_LOAD,
    TIMEOUT_QUICK,
    assert_homepage_loaded,
    join_session,
    unique_session_name,
    workbench_login,
)
from vip_tests.workbench.exec import ExecError, terminal_run
from vip_tests.workbench.pages import RStudioSession
from vip_tests.workbench.quarto_pdf import (
    EXIT_NO_QUARTO,
    EXIT_NO_TEX,
    EXIT_NO_WORKDIR,
    EXIT_RENDER_FAILED,
    exit_status,
    pdf_bytes,
    render_command,
)

pytestmark = pytest.mark.order(60)

_FILENAME = Path(__file__).name

# The first LuaLaTeX run builds its font database, which takes minutes on a cold
# user cache, and Quarto may fetch missing LaTeX packages. Scaled by
# VIP_TIMEOUT_SCALE for slow deployments.
_RENDER_TIMEOUT_MS = int(600_000 * timeout_scale())


@scenario(
    "test_quarto_pdf.feature",
    "User renders a Quarto document to PDF with LuaLaTeX",
)
def test_quarto_pdf_render():
    pass


@pytest.fixture
def quarto_context() -> dict:
    """Holds session and render state across steps."""
    return {"name": None, "output": "", "cleaned_up": False}


@pytest.fixture(autouse=True)
def _quit_session_on_teardown(page: Page, workbench_url: str, quarto_context: dict):
    """Best-effort session cleanup when a step fails before the cleanup step runs."""
    yield
    if not quarto_context.get("name") or quarto_context.get("cleaned_up"):
        return
    try:
        page.goto(workbench_url.rstrip("/") + "/home")
        checkbox = page.locator(Homepage.session_checkbox(quarto_context["name"]))
        if checkbox.count() > 0:
            checkbox.click()
            quit_btn = page.locator(Homepage.QUIT_BUTTON)
            if quit_btn.count() > 0:
                quit_btn.click()
    except Exception:  # noqa: BLE001
        # Best-effort cleanup -- don't mask the original failure or skip.
        pass


def _cancel_dialog_and_skip(page: Page, reason: str) -> NoReturn:
    dismiss_new_session_dialog(page)
    attest.not_applicable(reason)


@given("the user is logged in to Workbench")
def user_logged_in(
    page: Page,
    workbench_url: str,
    test_username: str,
    test_password: str,
    auth_provider: str,
    interactive_auth: bool,
    auth_mode: str,
    workbench_auth_error: str | None,
):
    workbench_login(
        page,
        workbench_url,
        test_username,
        test_password,
        auth_provider,
        interactive_auth,
        auth_mode=auth_mode,
        workbench_auth_error=workbench_auth_error,
    )
    assert_homepage_loaded(page)


@when("the user starts an RStudio session")
def start_rstudio_session(page: Page, quarto_context: dict):
    session_name = unique_session_name(_FILENAME)
    quarto_context["name"] = session_name

    page.locator(Homepage.NEW_SESSION_BUTTON).first.click(timeout=TIMEOUT_DIALOG)
    dialog = page.locator(NewSessionDialog.DIALOG)
    expect(dialog.locator(NewSessionDialog.TITLE)).to_have_text(
        "New Session", timeout=TIMEOUT_DIALOG
    )

    ide_display = NewSessionDialog.ide_display_name("RStudio")
    ide_tab = dialog.get_by_role("tab", name=ide_display)
    if ide_tab.count() == 0:
        _cancel_dialog_and_skip(page, f"{ide_display} IDE not available in this Workbench")
    ide_tab.click(timeout=TIMEOUT_QUICK)

    launch_btn = dialog.locator(NewSessionDialog.LAUNCH_BUTTON)
    try:
        launch_btn.wait_for(state="visible", timeout=TIMEOUT_QUICK)
    except PlaywrightTimeoutError:
        dismiss_new_session_dialog(page)
        attest.unproven(
            f"{ide_display} tab opened but its Launch button never appeared, so no session "
            "could be started and the Quarto PDF check never ran. The tab opening means the "
            "IDE is present; this is a UI or readiness problem, not a missing IDE."
        )

    page.fill(NewSessionDialog.SESSION_NAME, session_name)
    join_checkbox = page.locator(NewSessionDialog.JOIN_CHECKBOX)
    if join_checkbox.is_checked():
        join_checkbox.click()
    expect(join_checkbox).not_to_be_checked(timeout=TIMEOUT_QUICK)
    launch_btn.click(timeout=TIMEOUT_QUICK)

    join_session(page, session_name)
    expect(page.locator(RStudioSession.CONTAINER)).to_be_visible(timeout=TIMEOUT_IDE_LOAD)


@when("the user renders a Quarto document to PDF with LuaLaTeX")
def render_quarto_pdf(page: Page, quarto_context: dict):
    try:
        quarto_context["output"] = terminal_run(page, render_command(), timeout=_RENDER_TIMEOUT_MS)
    except ExecError as exc:
        code, output = exit_status(str(exc))
        # Dispatch on the exit code: the ExecError message quotes the whole command,
        # which contains every tag, so matching tag text would match any failure.
        if code == EXIT_NO_QUARTO:
            attest.not_applicable("Quarto is not installed in the Workbench session")
        if code == EXIT_NO_TEX:
            attest.not_applicable("No TeX (LuaLaTeX) is installed in the Workbench session")
        if code == EXIT_NO_WORKDIR:
            attest.unproven(
                "The session's home directory is not writable, so no document could be created"
            )
        if code == EXIT_RENDER_FAILED:
            raise AssertionError(
                "Quarto render to PDF failed with pdf-engine lualatex in a normal user "
                "session. The render log was kept in the session's home directory. "
                f"Output:\n{output}"
            ) from exc
        raise


@then("the render succeeds and produces a nonempty PDF")
def pdf_is_nonempty(quarto_context: dict):
    size = pdf_bytes(quarto_context["output"])
    assert size, f"Quarto reported no PDF size. Output:\n{quarto_context['output']}"


@then("the session is cleaned up")
def session_cleaned_up(page: Page, workbench_url: str, quarto_context: dict):
    session_name = quarto_context["name"]
    quarto_context["cleaned_up"] = True

    page.goto(workbench_url.rstrip("/") + "/home")
    expect(page.locator(Homepage.POSIT_LOGO)).to_be_visible(timeout=TIMEOUT_PAGE_LOAD)

    checkbox = page.locator(Homepage.session_checkbox(session_name))
    expect(checkbox).to_be_visible(timeout=TIMEOUT_DIALOG)
    checkbox.click()

    quit_btn = page.locator(Homepage.QUIT_BUTTON)
    expect(quit_btn).to_be_visible(timeout=TIMEOUT_QUICK)
    quit_btn.click()

    expect(page.locator(Homepage.session_link(session_name))).not_to_be_visible(
        timeout=TIMEOUT_CLEANUP
    )
