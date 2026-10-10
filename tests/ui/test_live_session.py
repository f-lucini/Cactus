"""
A real session, started and stopped from the Web UI: `-p none` (no AWS) and
no editor, so it needs Docker (the tools image and the session's network)
but no login of any kind. On a server of its own, whose home holds nothing
else, so the list is empty to start with.
"""

import re
import subprocess
from pathlib import Path

import pytest

from .conftest import docker_cleanup, isolated_home, launch_tab, open_advanced, open_session_form, serve, wait_for

pytestmark = [pytest.mark.ui, pytest.mark.e2e]

# The first start on a machine builds the tools image.
START_TIMEOUT = 1800


@pytest.fixture(scope="module")
def live_server(docker, tmp_path_factory, artifacts):
    with serve(isolated_home(tmp_path_factory, "ui-live-home"), artifacts, "live") as started:
        yield started


def test_session_started_and_stopped_from_the_ui(page, live_server, sign_in, expect, tmp_path_factory):
    from cactus.devcontainer import network_name, workspace_hash

    server = live_server
    workspace = tmp_path_factory.mktemp("ui-live-workspace")
    subprocess.run(["git", "init", "-q", str(workspace)], capture_output=True)
    (workspace / "README.md").write_text("ui test\n", encoding="utf-8")
    sign_in(page, via=server)
    expect(page.get_by_text("No sessions yet.")).to_be_visible()

    session_id = ws_hash = None
    try:
        open_session_form(page, expect)
        page.get_by_label("Workspace directory", exact=True).fill(str(workspace))
        page.get_by_role("checkbox", name=re.compile(r"^No AWS access")).check()
        command = open_advanced(page)
        launch_tab(page, "Container")
        page.get_by_role("checkbox", name=re.compile(r"^Do not open the editor")).check()
        expect(command).to_contain_text("-p none")
        expect(command).to_contain_text("--no-ide")
        page.get_by_role("button", name="Start session").click()

        card = page.get_by_test_id("session-card").filter(has_text=workspace.name)
        expect(card).to_be_visible()
        session = wait_for(lambda: next((s for s in server.api("GET", "/sessions")[1]
                                         if Path(s["workspace"]).name == workspace.name), None), 30, "the session")
        session_id, ws_hash = session["session_id"], workspace_hash(session["workspace"])
        status = wait_for(lambda: (now := server.session_status(session_id)) not in ("starting", None) and now,
                          START_TIMEOUT, "the session to come up", interval=5)
        assert status == "running", f"{server.api('GET', f'/sessions/{session_id}')[1]}\n{server.log()}"

        expect(card).to_contain_text("running")
        expect(card).to_contain_text("no AWS access")
        expect(page.get_by_role("heading", name="Active", exact=True)).to_be_visible()
        card.click()
        expect(page.get_by_role("row", name=re.compile(r"^Status\s+running"))).to_be_visible()
        assert server.layout.active_file(ws_hash).is_file()

        # The Permissions page lists it, with nothing to take back or revoke without AWS.
        nav = page.locator("nav.app-nav")
        nav.get_by_role("link", name=re.compile(r"^Permissions")).click()
        expect(page.get_by_text("✓ No pending requests")).to_be_visible()
        expect(page.get_by_text(f"{session_id} · no AWS access")).to_be_visible()
        expect(page.get_by_role("button", name="Revoke AWS session")).to_be_disabled()

        # Stopped from its card, after the browser's confirmation.
        nav.get_by_role("link", name=re.compile(r"^Sessions")).click()
        page.once("dialog", lambda dialog: dialog.accept())
        card.get_by_role("button", name="Stop", exact=True).click()
        expect(card).to_contain_text("stopped", timeout=180_000)
        expect(card.get_by_role("button", name="Stop", exact=True)).to_have_count(0)
        expect(card.get_by_role("button", name="Start again")).to_be_visible()
        expect(page.get_by_role("heading", name="Active", exact=True)).to_have_count(0)

        # Gone: no lock, no container, no network left behind.
        assert not server.layout.active_file(ws_hash).exists()
        left = subprocess.run(["docker", "ps", "-aq", "--filter", f"label=cactus.workspace={ws_hash}"],
                              capture_output=True, text=True, timeout=60).stdout.split()
        assert not left, left
        assert subprocess.run(["docker", "network", "inspect", network_name(ws_hash)],
                              capture_output=True, timeout=60).returncode != 0, "the session's network is still there"
    finally:
        if session_id and server.session_status(session_id) in ("starting", "running"):
            server.api("DELETE", f"/sessions/{session_id}")
        if ws_hash:
            docker_cleanup(ws_hash)
