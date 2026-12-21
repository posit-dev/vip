"""Step definitions for the Connect Quarto PDF rendering test.

TinyTeX installed as root in a directory the content user cannot write to makes
LuaLaTeX fail while building its font cache, so a ``format: pdf`` render fails
even though the HTML Quarto deploy test passes.  This deploys a small document
with ``pdf-engine: lualatex``, lets Connect render it with its default TeX
settings (no cache variables that could hide the problem), and checks the output.
"""

from __future__ import annotations

import json

import pytest
from pytest_bdd import scenario, then, when

from vip import attest
from vip_tests.connect.bundles import _latest_version
from vip_tests.connect.conftest import _make_tar_gz
from vip_tests.helpers import is_pdf, tex_not_installed

_CONTENT_NAME = "vip-quarto-pdf-test"

_QUARTO_PDF_DOCUMENT = (
    "---\ntitle: VIP PDF Test\nformat:\n  pdf:\n    pdf-engine: lualatex\n---\n\nHello from VIP.\n"
)

# Enough of the render log to diagnose a failure without flooding the report.
_LOG_TAIL_CHARS = 4000


@scenario("test_quarto_pdf.feature", "Render a Quarto document to PDF with LuaLaTeX")
def test_quarto_pdf_render():
    pass


@pytest.fixture
def pdf_state():
    """Mutable dict carrying state across the steps of this scenario."""
    return {}


def _quarto_pdf_bundle(connect_client) -> dict[str, str]:
    quarto_versions = connect_client.quarto_versions()
    if not quarto_versions:
        attest.not_applicable("No Quarto installations available on Connect")
    manifest = {
        "version": 1,
        "metadata": {
            "appmode": "quarto-static",
            "primary_document": "index.qmd",
            "content_category": "",
            "has_parameters": False,
        },
        "quarto": {"version": _latest_version(quarto_versions), "engines": ["markdown"]},
    }
    r_versions = connect_client.r_versions()
    if r_versions:
        manifest["platform"] = _latest_version(r_versions)
    return {"index.qmd": _QUARTO_PDF_DOCUMENT, "manifest.json": json.dumps(manifest)}


@when(
    f'I create a VIP test content item named "{_CONTENT_NAME}"',
    target_fixture="pdf_state",
)
def create_pdf_content(connect_client, _connect_created_guids):
    content = connect_client.create_content(_CONTENT_NAME)
    _connect_created_guids.append(content["guid"])
    return {"guid": content["guid"], "name": _CONTENT_NAME}


@when("I upload and deploy a Quarto PDF bundle that uses LuaLaTeX")
def upload_and_deploy_pdf(connect_client, pdf_state):
    archive = _make_tar_gz(_quarto_pdf_bundle(connect_client))
    bundle = connect_client.upload_bundle(pdf_state["guid"], archive)
    pdf_state["task_id"] = connect_client.deploy_bundle(pdf_state["guid"], bundle["id"])["task_id"]


@when("I wait for the Quarto PDF render to complete")
def wait_for_pdf_render(connect_client, pdf_state, vip_config):
    timeout = vip_config.connect.deploy_timeout
    task = connect_client.wait_for_task(pdf_state["task_id"], timeout=timeout)
    output = "\n".join(task.get("output", []) or [])
    if not task.get("finished"):
        pytest.fail(
            f"Quarto PDF render did not finish within {timeout} seconds\n\n"
            f"--- Render log (tail) ---\n{output[-_LOG_TAIL_CHARS:]}"
        )
    if task.get("code") != 0:
        if tex_not_installed(output):
            attest.not_applicable("No TeX installation available on Connect")
        pytest.fail(
            f"Quarto PDF render failed: {task.get('error', 'unknown error')}\n\n"
            f"--- Render log (tail) ---\n{output[-_LOG_TAIL_CHARS:]}"
        )


@then("the rendered output is a nonempty PDF")
def output_is_pdf(connect_client, pdf_state):
    url = connect_client.get_content(pdf_state["guid"]).get("content_url", "")
    if not url:
        attest.unproven("Content URL not available -- cannot fetch the rendered PDF")
    resp = connect_client.fetch_content(url)
    assert resp.status_code < 400, f"Rendered content returned HTTP {resp.status_code}"
    assert is_pdf(resp.content), (
        "Rendered output is not a nonempty PDF: "
        f"{len(resp.content)} bytes, content-type {resp.headers.get('content-type')!r}, "
        f"starts with {resp.content[:40]!r}"
    )


@then("I clean up the test content")
def cleanup_pdf_content(connect_client, pdf_state):
    connect_client.delete_content(pdf_state["guid"])
