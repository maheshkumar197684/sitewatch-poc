"""Task A5: "Download evidence" on the Archive detail and on the Alerts page detail."""

import io
import re
import zipfile
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from sitewatch.console.db import Repository
from tests.e2e.support import OPERATOR_USER, Ingest, LiveServer
from tests.e2e.test_archive_e2e import archive_incident, meets_the_look
from tests.e2e.test_console_ui import TINY_JPEG, login
from tests.e2e.test_looks import LOOKS, set_look

pytestmark = pytest.mark.e2e


def downloads(repo: Repository) -> list[tuple[str, str]]:
    rows = repo.list_audit(action="evidence downloaded")
    return [(r["actor"], r["incident_id"]) for r in rows]


def save_zip(page: Page, button_name: str, where: Path) -> tuple[str, dict[str, bytes]]:
    with page.expect_download() as info:
        page.get_by_role("link", name=button_name).click()
    dl = info.value
    path = where / dl.suggested_filename
    dl.save_as(path)
    with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as zf:
        return dl.suggested_filename, {n: zf.read(n) for n in zf.namelist()}


@pytest.mark.parametrize("look", LOOKS)
def test_download_evidence_from_the_archive(
    page: Page, server: LiveServer, ingest: Ingest, look: str, tmp_path: Path
) -> None:
    repo: Repository = server.app.state.repo
    iid = archive_incident(
        server, ingest, "2026-12-02", "22:42", snapshot=True,
        reasons=["person in equipment yard after hours"],
    )  # fmt: skip
    set_look(page, server.url, look)
    login(page, server.url)
    page.goto(f"{server.url}/archive?day=2026-12-02&site=construction-b&incident={iid}")
    slot = page.get_by_test_id("evidence-slot")
    button = slot.get_by_role("link", name="Download evidence")
    expect(button).to_be_visible()
    expect(button).to_have_attribute("href", f"/api/v1/incidents/{iid}/evidence.zip")
    meets_the_look(page, look, "archive detail with Download evidence")
    assert downloads(repo) == []

    name, files = save_zip(page, "Download evidence", tmp_path)
    assert re.fullmatch(rf"wardline-construction-b-20261202-2242-{iid[:8]}\.zip", name), name
    assert sorted(files) == ["details.json", "details.txt", "snapshot.jpg"]
    assert files["snapshot.jpg"] == TINY_JPEG
    sheet = files["details.txt"].decode("utf-8")
    assert "Construction B" in sheet and "12/02/2026 10:42 PM MST" in sheet
    assert "person in equipment yard after hours" in sheet
    assert "No clip was saved for this incident." in sheet
    assert downloads(repo) == [(OPERATOR_USER, iid)]
    # The page stays put: the download does not navigate away.
    expect(page.get_by_test_id("archive-detail")).to_contain_text("Construction B")


@pytest.mark.parametrize("look", LOOKS)
def test_download_evidence_from_the_alerts_page(
    page: Page, server: LiveServer, ingest: Ingest, look: str, tmp_path: Path
) -> None:
    repo: Repository = server.app.state.repo
    iid = ingest.incident(verdict="ALERT", camera="yard")
    ingest.media(iid, "snapshot", TINY_JPEG, site="construction-b")
    set_look(page, server.url, look)
    login(page, server.url)
    page.get_by_test_id("queue-row").first.click()
    detail = page.get_by_test_id("detail")
    button = detail.get_by_role("link", name="Download evidence")
    expect(button).to_be_visible()
    meets_the_look(page, look, "alerts detail with Download evidence")

    name, files = save_zip(page, "Download evidence", tmp_path)
    assert name.startswith("wardline-construction-b-") and name.endswith(f"-{iid[:8]}.zip")
    assert sorted(files) == ["details.json", "details.txt", "snapshot.jpg"]
    assert "Status: Open" in files["details.txt"].decode("utf-8")
    assert downloads(repo) == [(OPERATOR_USER, iid)]
    # Still on the Alerts page, the actions still there.
    expect(page.get_by_role("button", name="Acknowledge", exact=True)).to_be_visible()
