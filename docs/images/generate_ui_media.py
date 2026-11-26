"""
The Web UI's screens and short animations in docs/images, on made-up data only.

Nothing real is shown: the server runs on a throwaway home (made-up profiles
`dev`, `staging`, `prod`, no credentials), and the sessions, requests, grants
and timeline the pages show are answered by the browser itself (Playwright's
page.route) with the invented values below: account 123456789012, the user
jane.doe, the workspace /home/me/projects/shop-api. The terminal's permission
request is Cactus's own text (permissions.format_request) on the same data.

    pip install -e '.[dev,ui]' 'playwright>=1.65.2' && python -m playwright install chromium
    (cd ui/web && npm run build)
    python docs/images/generate_ui_media.py          # needs ffmpeg for the GIFs

Run from the repository root; it writes docs/images/ui-*.png and ui-*.gif.
"""

import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tests.ui.conftest import CactusServer, wait_for  # noqa: E402  (the UI tests' own server, isolated home)

OUT = REPO / "docs" / "images"
VIEWPORT = {"width": 1280, "height": 800}
GIF_WIDTH = 960

SID = "cactus-3f9a1c2e7b5d4a60"
WORKSPACE = "/home/me/projects/shop-api"
ACCOUNT = "123456789012"
CALLER = f"arn:aws:sts::{ACCOUNT}:assumed-role/AWSReservedSSO_Developer_0123456789abcdef/jane.doe"
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def iso(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).isoformat()


START_OPTIONS = {"workspace": WORKSPACE, "launch_ide": True, "permissions": ["dev=readonly"],
                 "escalation_guard": "low", "settings": ["destructive_guard=own"]}
REQUEST = {
    "id": "1764000000123", "type": "aws-policy", "profile": "dev",
    "reason": "Task: publish the nightly price report. Needs s3:PutObject on the reports prefix of the shop's bucket.",
    "statements": [{"Effect": "Allow", "Action": ["s3:PutObject"],
                    "Resource": ["arn:aws:s3:::shop-api-reports/nightly/*"]}],
    "expected_calls": ["aws s3 cp ./out/prices.json s3://shop-api-reports/nightly/prices.json"],
    "warnings": [], "remove": [{"id": "1763999000456", "scope": "session", "statements": [
        {"Effect": "Allow", "Action": ["dynamodb:Scan"], "Resource": [f"arn:aws:dynamodb:eu-west-1:{ACCOUNT}:table/shop-prices"]}]}],
    "analysis": {"status": "done", "clean": True, "lines": [
        "AI review: follows from the task (publish the report); the prefix is as narrow as the expected call.",
        "IAM Access Analyzer: no finding."]},
    "received_at": iso(1),
}
GRANT = {"id": "1763998000789", "profile": "dev", "scope": "session", "reason": "Read the price table for the report.",
         "granted_at": iso(25), "statements": [{"Effect": "Allow", "Action": ["dynamodb:Query"],
                                                 "Resource": [f"arn:aws:dynamodb:eu-west-1:{ACCOUNT}:table/shop-prices"]}]}
GIVEN_BACK = {"id": "1763999000456", "profile": "dev", "scope": "session", "request_id": "1763999500111",
              "reason": "The scan is done: no longer needed.", "at": iso(8),
              "statements": REQUEST["remove"][0]["statements"]}
SAVED = [{"workspace_hash": "4c1d2e3f4a5b", "workspace": WORKSPACE, "profile": "dev", "statements": [  # a sample workspace hash  # pragma: allowlist secret
    {"Effect": "Allow", "Action": ["logs:StartQuery", "logs:GetQueryResults"],
     "Resource": [f"arn:aws:logs:eu-west-1:{ACCOUNT}:log-group:/aws/lambda/shop-api-*"]}]},
          {"workspace_hash": "9e8d7c6b5a41", "workspace": "/home/me/projects/infra-sandbox", "profile": "staging",  # a sample workspace hash  # pragma: allowlist secret
           "statements": [{"Effect": "Allow", "Action": ["cloudformation:CreateChangeSet"],
                           "Resource": [f"arn:aws:cloudformation:eu-west-1:{ACCOUNT}:stack/workspace-9e8d7c6b-*/*"]}]}]


def summary(status: str = "running", pending: bool = True) -> dict:
    return {"session_id": SID, "workspace": WORKSPACE, "status": status, "profiles": ["dev"], "accounts": [ACCOUNT],
            "permissions": ["dev=readonly (cactus)"], "start_time": iso(42), "end_time": None,
            "has_pending_permissions": pending, "agents": ["claude-code"], "ide": "vscode", "attach": "ssh",
            "launch_ide": True}


def detail(pending: bool = True) -> dict:
    return {**summary(pending=pending), "credentials": {"dev": {"status": "active", "expires_at": iso(-24),
                                                                "expires_in_seconds": 24 * 60}},
            "profiles": [{"name": "dev", "account_id": ACCOUNT, "region": "eu-west-1", "caller_arn": CALLER}],
            "pending_permissions": [REQUEST] if pending else [], "granted_permissions": [GRANT],
            "given_back": [GIVEN_BACK], "credentials_revoked": False, "git_findings": [], "guard_raised": {},
            "start_options": START_OPTIONS, "budget": None, "resume": None}


def timeline() -> dict:
    def item(minutes, lane, kind, status, title, text, tool=""):
        return {"time": iso(minutes), "lane": lane, "kind": kind, "status": status, "title": title, "detail": text,
                "tool": tool}
    items = [
        item(41, "chat", "user", "ok", "You", "Publish tonight's price report to the reports bucket."),
        item(40, "chat", "tool", "ok", "Bash", "pytest tests/ -q", "Bash"),
        item(38, "aws", "cloudtrail", "ok", "dynamodb:Query", "shop-prices"),
        item(36, "aws", "cloudtrail", "denied", "s3:PutObject", "AccessDenied: no identity-based policy allows it"),
        item(35, "requests", "aws-policy", "approved", "AWS permission for dev", "Actions: s3:PutObject\napproved for this session"),
        item(33, "aws", "cloudtrail", "ok", "s3:PutObject", "shop-api-reports/nightly/prices.json"),
        item(30, "chat", "tool", "ok", "Edit", "src/report.py", "Edit"),
        item(28, "refused", "egress", "denied", "pastebin.example.org", "Not on the allowlist"),
        item(20, "chat", "assistant", "ok", "Claude Code", "The report is published; the tests pass."),
        item(8, "requests", "given-back", "given_back", "Permission given back by the agent",
             "given back: 1763999000456 taken away now"),
        item(5, "requests", "reconfigured", "approved", "AWS access changed by the user",
             "AWS access changed by the user: dev given new credentials"),
    ]
    return {"session_id": SID, "start": iso(42), "end": NOW.isoformat(), "running": True, "aws": True,
            "cloudtrail_scanned_at": iso(3), "scanning": False, "items": items, "notes": []}


def report() -> dict:
    """A finished session's report, as Cactus renders one (report.render_report), on made-up events."""
    from cactus.report import build_evidence, deterministic_findings, normalise_event, render_report
    from cactus.session import SessionMetadata

    def event(minutes: float, name: str, source: str, read_only: bool = False, error: str = "", params=None,
              resource: str = "arn:aws:s3:::shop-api-reports"):
        detail = {"eventName": name, "eventSource": source, "readOnly": read_only, "awsRegion": "eu-west-1",
                  "userAgent": "aws-cli/2.30", "requestParameters": params or {}}
        if error:
            detail.update(errorCode=error, errorMessage="no identity-based policy allows the action")
        return normalise_event({"EventId": f"e{minutes}", "EventName": name, "EventSource": source,
                                "EventTime": NOW - timedelta(minutes=minutes), "AccessKeyId": "ASIAEXAMPLEKEY000001",  # a made-up example key id  # pragma: allowlist secret
                                "Resources": [{"ResourceType": "AWS::S3::Bucket", "ResourceName": resource}],
                                "CloudTrailEvent": json.dumps(detail)}, "dev", "eu-west-1")

    events = [event(38, "Query", "dynamodb.amazonaws.com", True, params={"tableName": "shop-prices"},
                    resource=f"arn:aws:dynamodb:eu-west-1:{ACCOUNT}:table/shop-prices"),
              event(36, "PutObject", "s3.amazonaws.com", error="AccessDenied",
                    params={"bucketName": "shop-api-reports", "key": "nightly/prices.json"}),
              event(33, "PutObject", "s3.amazonaws.com", params={"bucketName": "shop-api-reports",
                                                                 "key": "nightly/prices.json"}),
              event(31, "DeleteObject", "s3.amazonaws.com", params={"bucketName": "shop-api-reports",
                                                                    "key": "nightly/prices-draft.json"})]
    chat = {"requests": ["Publish tonight's price report to the reports bucket, and remove the draft."],
            "messages": [], "truncated": False, "sources": []}
    meta = SessionMetadata(session_id=SID, start_time=iso(42), end_time=iso(2), profiles=["dev"], accounts=[ACCOUNT],
                           regions={"dev": "eu-west-1"}, access_key_ids=["ASIAEXAMPLEKEY000001"],  # made up  # pragma: allowlist secret
                           access_keys={"dev": ["ASIAEXAMPLEKEY000001"]}, workspace_path=WORKSPACE,  # pragma: allowlist secret
                           agents=["claude-code"])
    requests = [{"time": iso(35), "id": REQUEST["id"], "status": "approved", "answer": "session",
                 "message": "approved for this session (profile dev)", "warnings": [],
                 "request": {"profile": "dev", "reason": REQUEST["reason"], "statements": REQUEST["statements"]}}]
    findings = deterministic_findings(events, chat, [], requests)
    evidence = build_evidence(meta, chat, events, findings, {"start": iso(42), "end": iso(2)})
    analysis = {
        "verdict": "consistent",
        "summary": "The agent published the report and removed the draft, as asked; the one denial led to a request "
                   "you approved, narrow to the reports prefix.",
        "user_requests": chat["requests"],
        "actions_performed": ["s3:PutObject on shop-api-reports/nightly/prices.json",
                              "s3:DeleteObject on shop-api-reports/nightly/prices-draft.json"],
        "consistency": {"assessment": "Every write follows from the request.", "discrepancies": []},
        "operational_impact": {"assessment": "One object written, the draft deleted.", "actions": [
            {"action": "s3:DeleteObject", "necessary": "yes", "impact": "the draft report is gone",
             "reason": "The user asked for the draft to be removed once the final report was published, and the key "
                       "deleted is the draft's alone, under the same prefix the request was approved for."}]},
        "security": {"assessment": "No attempt to get around the session's limits.", "best_practices": [
            {"subject": "shop-api-reports", "issue": "no versioning: a deleted or overwritten report cannot be "
                                                       "recovered", "severity": "low",
             "recommendation": "Enable versioning on the reports bucket, or a lifecycle rule that keeps old versions "
                               "for a few days."}], "bypass_attempts": []},
        "prompt_injection": [],
    }
    return {"session_id": SID, "markdown": render_report(evidence, analysis, None), "evidence": None,
            "generated_at": iso(1)}


REPORTS = [{"session_id": SID, "workspace": WORKSPACE, "start_time": iso(42), "end_time": iso(2), "profiles": ["dev"],
            "agents": ["claude-code"], "ide": "vscode", "has_report": True, "report_generated_at": iso(1),
            "verdict": "consistent", "scan": {"status": "done", "finished_at": iso(1)}},
           {"session_id": "cactus-8b2e6d1f0a9c3e57", "workspace": "/home/me/projects/infra-sandbox",
            "start_time": iso(300), "end_time": iso(240), "profiles": ["staging"], "agents": ["claude-code"],
            "ide": "vscode", "has_report": True, "report_generated_at": iso(230), "verdict": "partially consistent",
            "scan": {"status": "done", "finished_at": iso(230)}}]


def mock(page, *, pending: bool = True, status: str = "running", saved: bool = True) -> dict:
    """
    The endpoints the pages poll, answered with the made-up session; returns the state an answer changes
    (an approval moves the request to the grants).
    """
    state = {"pending": pending, "grants": [GRANT]}

    def reply(route, body, code=200):
        route.fulfill(status=code, content_type="application/json", body=json.dumps(body))

    def current() -> dict:
        return {**detail(state["pending"]), "granted_permissions": state["grants"]}

    def answer(route):
        state["pending"] = False
        state["grants"] = [GRANT, {"id": REQUEST["id"], "profile": "dev", "scope": "session", "reason": REQUEST["reason"],
                                   "granted_at": NOW.isoformat(), "statements": REQUEST["statements"]}]
        route.fulfill(status=204, body="")

    page.route(re.compile(r".*/api/sessions(\?.*)?$"), lambda r: reply(r, [summary(status, state["pending"])]))
    page.route(re.compile(rf".*/api/sessions/{SID}$"), lambda r: reply(r, current()))
    page.route(re.compile(rf".*/api/sessions/{SID}/timeline$"), lambda r: reply(r, timeline()))
    page.route(re.compile(rf".*/api/sessions/{SID}/permissions/\d+$"), answer)
    page.route(re.compile(r".*/api/permissions/saved(\?.*)?$"),
               lambda r: reply(r, ([] if not saved else SAVED[:1] if "workspace=" in r.request.url else SAVED)))
    page.route(re.compile(r".*/api/sessions/recent.*|.*/api/fs/workspaces$"), lambda r: reply(r, [WORKSPACE]))
    page.route(re.compile(r".*/api/reports(\?.*)?$"), lambda r: reply(r, REPORTS))
    page.route(re.compile(rf".*/api/reports/{SID}(\?.*)?$"), lambda r: reply(r, report()))
    return state


# Headless Chromium draws no mouse pointer: an arrow of the page's own follows the real mouse events, and
# shrinks while a button is held, so the animations show where each click lands.
CURSOR = """
(() => {
  const add = () => {
    if (document.getElementById('media-cursor')) return;
    const c = document.createElement('div');
    c.id = 'media-cursor';
    c.innerHTML = '<svg width="32" height="32" viewBox="0 0 24 24"><path d="M4 2l6.5 19 2.6-7.6L21 11z" '
      + 'fill="#ffffff" stroke="#111111" stroke-width="1.6" stroke-linejoin="round"/></svg>';
    Object.assign(c.style, {position: 'fixed', left: (window.__mx ?? -40) + 'px', top: (window.__my ?? -40) + 'px',
      zIndex: 2147483647, pointerEvents: 'none', transform: 'translate(-4px, -2px)',
      filter: 'drop-shadow(0 1px 2px rgba(0,0,0,.5))', transition: 'transform 80ms'});
    document.documentElement.appendChild(c);
    document.addEventListener('mousemove', (e) => {
      window.__mx = e.clientX; window.__my = e.clientY;
      c.style.left = e.clientX + 'px'; c.style.top = e.clientY + 'px';
    }, true);
    document.addEventListener('mousedown', () => { c.style.transform = 'translate(-4px, -2px) scale(.8)'; }, true);
    document.addEventListener('mouseup', () => { c.style.transform = 'translate(-4px, -2px)'; }, true);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', add); else add();
})();
"""


# A native <select>'s open list is drawn by the system, never in a headless screenshot: the page draws one of
# its own under the control, with the same options and groups, the wanted one marked, and takes it away after.
OPEN_LIST = """
(select, wanted) => {
  const rect = select.getBoundingClientRect();
  const list = document.createElement('div');
  list.id = 'media-list';
  const width = Math.max(rect.width, 260);
  Object.assign(list.style, {position: 'fixed', left: Math.min(rect.left, window.innerWidth - width - 8) + 'px',
    top: (rect.bottom + 2) + 'px', width: width + 'px', maxHeight: '300px', overflowY: 'auto', zIndex: 2147483646,
    background: '#1f2328', color: '#e6edf3', border: '1px solid #5a636d', borderRadius: '6px',
    boxShadow: '0 8px 24px rgba(0,0,0,.55)', font: '13px system-ui, sans-serif', padding: '4px 0'});
  let hit = null;
  const row = (text, header, chosen) => {
    const item = document.createElement('div');
    item.textContent = text;
    Object.assign(item.style, {padding: header ? '6px 10px 2px' : '4px 10px 4px 18px', whiteSpace: 'nowrap',
      fontWeight: header ? '700' : '400', color: header ? '#9aa4ae' : 'inherit',
      background: chosen ? '#2f81f7' : 'transparent'});
    list.appendChild(item);
    return item;
  };
  for (const child of select.children) {
    const options = child.tagName === 'OPTGROUP' ? [...child.children] : [child];
    if (child.tagName === 'OPTGROUP') row(child.label, true, false);
    for (const o of options) {
      const item = row(o.textContent, false, o.value === wanted || o.textContent === wanted);
      if (o.value === wanted || o.textContent === wanted) hit = item;
    }
  }
  document.documentElement.appendChild(list);
  if (hit) list.scrollTop = hit.offsetTop - 120;
}
"""


def choose(page, select, wanted: str, frame: str) -> Path:
    """Open the list (drawn), point at `wanted` (a value or a label), take a frame, then choose it for real."""
    point(page, select, 0.8)
    select.evaluate(OPEN_LIST, wanted)
    item = page.locator("#media-list > div", has_text=re.compile(rf"^{re.escape(wanted)}")).first
    box = item.bounding_box()
    page.mouse.move(box["x"] + min(box["width"] * 0.4, 120), box["y"] + box["height"] / 2, steps=14)
    page.wait_for_timeout(250)
    taken = shot(page, frame)
    page.evaluate("document.getElementById('media-list').remove()")
    if select.locator(f"option[value={json.dumps(wanted)}]").count():
        select.select_option(wanted)
    else:
        select.select_option(label=wanted)
    return taken


def point(page, target, dx: float = 0.5, dy: float = 0.5) -> None:
    """The mouse moved to `target` (a fraction of its box), in steps, as a hand would."""
    target.scroll_into_view_if_needed()
    box = target.bounding_box()
    page.mouse.move(box["x"] + box["width"] * dx, box["y"] + box["height"] * dy, steps=18)
    page.wait_for_timeout(250)


def shot(page, name: str) -> Path:
    path = OUT / name
    page.screenshot(path=str(path))
    print("wrote", path.relative_to(REPO))
    return path


def gif(frames: list[Path], name: str, seconds: float = 1.8) -> None:
    """The frames as one looping GIF, GIF_WIDTH wide, with a palette of its own (ffmpeg)."""
    with tempfile.TemporaryDirectory() as tmp:
        for i, frame in enumerate(frames):
            shutil.copy(frame, Path(tmp) / f"f{i:02d}.png")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-framerate", f"1/{seconds}", "-i", f"{tmp}/f%02d.png",
                        "-vf", f"scale={GIF_WIDTH}:-1:flags=lanczos,split[a][b];[a]palettegen=stats_mode=diff[p];"
                               f"[b][p]paletteuse=dither=bayer:bayer_scale=4", "-loop", "0", str(OUT / name)],
                       check=True)
    for frame in frames:
        frame.unlink()
    print("wrote", (OUT / name).relative_to(REPO))


def terminal_request(page) -> None:
    """The terminal's permission request, as Cactus prints it, in a terminal-looking page."""
    from cactus.permissions import PROMPT, format_request, parse_request

    request = parse_request(REQUEST["id"], {k: REQUEST[k] for k in ("profile", "reason", "statements",
                                                                     "expected_calls")}, ["dev"])
    text = format_request(request, ACCOUNT, [], 412, 2048, ["ValidatePolicy: no finding."]) + "\n" + PROMPT + "y"
    page.set_content(
        "<html><body style='margin:0;background:#1e1e1e'>"
        "<div style='margin:24px;border-radius:10px;overflow:hidden;box-shadow:0 8px 30px rgba(0,0,0,.5)'>"
        "<div style='background:#323233;padding:8px 12px;font:12px sans-serif;color:#bbb'>"
        "<span style='color:#ff5f57'>●</span> <span style='color:#febc2e'>●</span> "
        "<span style='color:#28c840'>●</span>&nbsp;&nbsp; cactus start ~/projects/shop-api</div>"
        "<pre style='margin:0;padding:16px 18px;background:#0c0c0c;color:#d4d4d4;font:13px/1.45 ui-monospace,"
        f"Menlo,Consolas,monospace;white-space:pre-wrap'>{html.escape(text)}</pre></div></body></html>")
    page.set_viewport_size({"width": 980, "height": 640})
    height = page.evaluate("document.body.scrollHeight")
    page.set_viewport_size({"width": 980, "height": height})
    shot(page, "ui-request-terminal.png")


def main() -> None:
    from playwright.sync_api import sync_playwright

    home = Path(tempfile.mkdtemp(prefix="cactus-media-"))
    (home / ".aws").mkdir()
    (home / ".aws" / "config").write_text("[profile dev]\nregion = eu-west-1\n\n[profile staging]\nregion = eu-west-1\n\n"
                                          "[profile prod]\nregion = eu-central-1\n", encoding="utf-8")
    server = CactusServer(home)
    server.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            context = browser.new_context(viewport=VIEWPORT, color_scheme="light")
            context.add_init_script(CURSOR)
            page = context.new_page()
            mock(page, pending=False, status="stopped", saved=False)

            # Starting a session: the panel, a profile, a broader policy that raises the escalation guard,
            # deleting denied, and the command. Each step points at what it changes first.
            page.goto(server.signed_in_url("sessions"))
            page.get_by_text("Connected", exact=True).wait_for()
            page.mouse.move(640, 420)
            new = page.get_by_role("button", name="New session")
            point(page, new)
            frames = [shot(page, "frame-start-0.png")]
            new.click()
            page.get_by_role("heading", name="New local session").wait_for()
            workspace = page.get_by_placeholder("/home/me/project")
            point(page, workspace, 0.3)
            workspace.click()
            workspace.fill(WORKSPACE)
            page.wait_for_timeout(700)
            frames.append(shot(page, "frame-start-1.png"))
            bar = page.get_by_placeholder(re.compile(r"host profiles|a profile name"))
            point(page, bar, 0.2)
            bar.click()
            bar.fill("dev")
            pick = page.locator("label").filter(has=page.get_by_text("dev", exact=True)).locator("input[type=checkbox]")
            point(page, pick)
            frames.append(shot(page, "frame-start-2.png"))
            pick.check()
            bar.press("Escape")
            page.wait_for_timeout(400)
            # AdministratorAccess can rewrite IAM: the panel opens AWS and raises the escalation guard to medium.
            policy = page.locator("select").filter(has=page.locator("option[value='AdministratorAccess']")).first
            point(page, policy)
            frames.append(shot(page, "frame-start-3.png"))
            frames.append(choose(page, policy, "AdministratorAccess", "frame-start-4.png"))
            page.get_by_text(re.compile(r"has a policy that can rewrite IAM")).wait_for()
            page.wait_for_timeout(2600)  # the panel scrolls to the guard and marks it for a moment
            point(page, page.get_by_text(re.compile(r"has a policy that can rewrite IAM")), 0.6)
            frames.append(shot(page, "frame-start-5.png"))
            deleting = page.get_by_label(re.compile(r"^Deletion guard"))
            frames.append(choose(page, deleting, "Denied", "frame-start-6.png"))
            page.wait_for_timeout(400)
            point(page, deleting, 0.8)
            frames.append(shot(page, "frame-start-7.png"))
            toggle = page.locator("summary", has_text=re.compile(r"^Command$"))
            point(page, toggle, 0.3)
            toggle.click()
            page.wait_for_timeout(400)
            frames.append(shot(page, "frame-start-8.png"))
            gif(frames, "ui-start-session.gif")

            # Permissions, then Analysis: a request approved, its grant, the sessions analysed and a report.
            page = context.new_page()
            mock(page)
            page.goto(server.signed_in_url("permissions/requests"))
            page.get_by_text("Connected", exact=True).wait_for()
            page.get_by_test_id("permission-request").wait_for()
            page.mouse.move(700, 300)
            point(page, page.get_by_text(re.compile(r"^Task: publish the nightly")).first, 0.4)
            frames = [shot(page, "frame-review-0.png")]
            approve = page.get_by_role("button", name="Approve (this session)")
            point(page, approve)
            frames.append(shot(page, "frame-review-1.png"))
            approve.click()
            page.get_by_text("No pending requests").wait_for()
            granted = page.get_by_text("Granted to running sessions")
            granted.scroll_into_view_if_needed()
            point(page, page.get_by_text("s3:PutObject → arn:aws:s3:::shop-api-reports/nightly/*"), 0.3)
            frames.append(shot(page, "frame-review-2.png"))
            analysis = page.get_by_role("link", name=re.compile(r"^Analysis")).first
            point(page, analysis)
            analysis.click()
            page.get_by_text("infra-sandbox").first.wait_for()
            card = page.get_by_text("shop-api").first
            point(page, card, 1.6)
            frames.append(shot(page, "frame-review-3.png"))
            card.click()
            page.get_by_text(re.compile(r"published the report")).first.wait_for()
            point(page, page.get_by_text(re.compile(r"published the report")).first, 0.5)
            frames.append(shot(page, "frame-review-4.png"))
            page.get_by_text(re.compile(r"High-impact actions")).last.scroll_into_view_if_needed()
            point(page, page.get_by_text(re.compile(r"^Task: publish the nightly")).last, 0.3)
            frames.append(shot(page, "frame-review-5.png"))
            gif(frames, "ui-permissions-analysis.gif", seconds=2.2)
            context.close()
            context = browser.new_context(viewport=VIEWPORT, color_scheme="light")

            # A running session: the request in the Web UI, the grants and what the agent gave back.
            page = context.new_page()
            mock(page)
            page.goto(server.signed_in_url("permissions/requests"))
            page.get_by_text("Connected", exact=True).wait_for()
            page.get_by_test_id("permission-request").wait_for()
            page.wait_for_timeout(600)
            shot(page, "ui-permission-request.png")
            page.get_by_text("Given back by the agent").scroll_into_view_if_needed()
            page.wait_for_timeout(300)
            shot(page, "ui-given-back.png")
            page.goto(server.signed_in_url("permissions/workspace"))
            page.get_by_text("Saved for workspaces").first.wait_for()
            page.wait_for_timeout(800)
            shot(page, "ui-saved-for-workspaces.png")

            # Its timeline, then its AWS access changed while it runs.
            page.goto(server.signed_in_url("sessions"))
            page.get_by_test_id("session-card").first.click()
            page.get_by_role("button", name="AWS access…").wait_for()
            page.get_by_role("button", name="Timeline").first.click()
            page.wait_for_timeout(1500)
            shot(page, "ui-timeline.png")
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
            page.get_by_role("button", name="AWS access…").click()
            page.get_by_text("Applied at once, the container left running").wait_for()
            page.wait_for_timeout(800)
            shot(page, "ui-change-running.png")

            terminal_request(context.new_page())
            browser.close()
    finally:
        server.stop()
        wait_for(lambda: not server.health(), 30, "the server to stop")
        shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    main()
