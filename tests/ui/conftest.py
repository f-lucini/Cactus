"""
Browser tests of the Web UI: the real server, started with `cactus-ui` as a
user would, driven by a real headless Chromium through Playwright's sync API.
Opt in, like the end-to-end tests:

    pip install -e '.[dev,ui]' 'playwright>=1.65.2'
    python -m playwright install --with-deps chromium
    (cd ui/web && npm ci && npm run build)
    CACTUS_UI_TESTS=1 pytest tests/ui -m ui -v -rs                  # all this machine can run
    CACTUS_UI_TESTS=1 pytest tests/ui -m "ui and not e2e" -v -rs    # without Docker

Markers (pyproject.toml): `ui` on every test here; `e2e` on the ones that
start a real session, which needs Docker; `aws` on the one that also needs
`aws sso login` on CACTUS_E2E_PROFILE, allowed sts:GetScopedCredentials, as
in tests/e2e. What this machine lacks is skipped with a reason, never failed.

The server runs with HOME (USERPROFILE on Windows) pointed at a throwaway
directory: every path it uses derives from the home directory, so its
~/.cactus (config, token, sessions, notifications) and ~/.aws (three made-up
profiles) are the tests' own and the user's are never read or written. Only
the permission-request test needs the real AWS login: it runs a second
server on the real home, as tests/e2e does, with a session config file of its
own, and removes what its session leaves there.

A failed test leaves a screenshot of each of its pages and their console
under CACTUS_UI_ARTIFACTS (default: ui-artifacts in pytest's base temp
directory), next to the servers' logs, for the test machines to upload.
"""

import json
import os
import re
import shutil
import site
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import pytest
import yaml

from cactus.config import Layout

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_BUILD = REPO_ROOT / "ui" / "web" / "dist" / "index.html"

# Generous: the test machines are small VMs, and a first page load there can
# take seconds. Waits that are longer by nature (an image build) say so.
TIMEOUT_MS = 30_000
VIEWPORT = {"width": 1440, "height": 900}

# The isolated home's ~/.aws/config: profiles to pick, no credentials.
HOST_PROFILES = {"default": "eu-west-1", "ui-dev": "eu-south-1", "ui-prod": "us-east-1"}

CONNECTED = "Connected"
SIGNED_OUT = "Open Cactus from its shortcut"


# --- plumbing ----------------------------------------------------------------


def wait_for(predicate: Callable[[], Any], timeout: float, what: str, interval: float = 1.0) -> Any:
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


# No proxy: an HTTP(S)_PROXY on the test machine must not carry loopback calls away.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http(method: str, url: str, body: Any = None, headers: Optional[dict] = None,
         timeout: float = 30) -> tuple[int, Any]:
    """One request, as a program (not a browser) sends it: (status, JSON or text)."""
    data = json.dumps(body).encode() if body is not None else (b"" if method in ("POST", "PUT") else None)
    request = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    try:
        return status, json.loads(raw or b"null")
    except ValueError:
        return status, raw.decode("utf-8", "replace")


def free_ports(count: int) -> list[int]:
    """Ports nothing listens on now, held together so they differ."""
    sockets = [socket.socket(socket.AF_INET, socket.SOCK_STREAM) for _ in range(count)]
    try:
        for s in sockets:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in sockets]
    finally:
        for s in sockets:
            s.close()


def isolated_home(tmp_path_factory, name: str = "ui-home") -> Path:
    """A home directory of the tests' own, with host profiles to pick from and nothing else."""
    home = tmp_path_factory.mktemp(name)
    (home / ".aws").mkdir()
    sections = [f"[{profile if profile == 'default' else 'profile ' + profile}]\nregion = {region}\n"
                for profile, region in HOST_PROFILES.items()]
    (home / ".aws" / "config").write_text("\n".join(sections), encoding="utf-8")
    return home


class CactusServer:
    """One `cactus-ui` server: its home, its two ports, and the calls the tests make to it."""

    def __init__(self, home: Path, isolated: bool = True):
        self.home = home
        self.isolated = isolated
        self.api_port, self.ui_port = free_ports(2)

    @property
    def api_url(self) -> str:
        return f"http://127.0.0.1:{self.api_port}"

    @property
    def ui_url(self) -> str:
        return f"http://127.0.0.1:{self.ui_port}"

    @property
    def layout(self) -> Layout:
        return Layout(self.home / ".cactus")

    @property
    def config_file(self) -> Path:
        return self.home / ".cactus" / "cactus.yaml"

    def env(self) -> dict[str, str]:
        env = dict(os.environ)
        for key in ("CACTUS_UI_PORT", "CACTUS_DEV_ORIGIN"):
            env.pop(key, None)
        if self.isolated:
            # What lives under the real home and the server still needs: packages
            # installed with `pip install --user`, and Docker's client config
            # (its contexts: colima's socket, say).
            env.setdefault("PYTHONUSERBASE", site.getuserbase())
            real_docker = Path.home() / ".docker"
            if "DOCKER_CONFIG" not in env and real_docker.is_dir():
                env["DOCKER_CONFIG"] = str(real_docker)
            # Path.home() reads HOME on Linux and macOS, USERPROFILE on Windows.
            env.update(HOME=str(self.home), USERPROFILE=str(self.home))
            for key in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"):
                env.pop(key, None)
        return env

    def launcher(self, *args: str, timeout: float = 240) -> subprocess.CompletedProcess:
        """`cactus-ui --port <api port> ...`, as the user runs it."""
        return subprocess.run([sys.executable, "-m", "api.launcher", "--port", str(self.api_port), *args],
                              cwd=REPO_ROOT, env=self.env(), capture_output=True, text=True, timeout=timeout)

    def start(self) -> None:
        result = None
        for _ in range(3):  # a port the previous server of this test just let go of may need a moment
            result = self.launcher("--ui-port", str(self.ui_port), "--no-browser", "--no-auto-shortcut")
            if result.returncode == 0:
                break
            time.sleep(5)
        assert result.returncode == 0, f"cactus-ui did not start:\n{result.stdout}\n{result.stderr}\n{self.log()}"
        wait_for(lambda: self.health().get("status") == "ok", 60, "the server's health check")
        status, ui = self.api("GET", "/ui")
        assert status == 200 and ui.get("url") == self.ui_url, (status, ui)

    def stop(self) -> None:
        """`cactus-ui --stop`: the server stops the sessions it runs on its way out."""
        try:
            self.launcher("--stop")
        except subprocess.TimeoutExpired:
            pass
        wait_for(lambda: not self.health(), 60, "the server to stop")

    def health(self) -> dict:
        try:
            status, body = http("GET", f"{self.api_url}/api/health", timeout=5)
        except OSError:
            return {}
        return body if status == 200 and isinstance(body, dict) else {}

    def token(self) -> str:
        return (self.home / ".cactus" / "api-token").read_text(encoding="ascii").strip()

    def api(self, method: str, path: str, body: Any = None, token: Any = True,
            headers: Optional[dict] = None) -> tuple[int, Any]:
        """A call on the API port: with the server's token, another one (a string) or none (None/False)."""
        token = self.token() if token is True else token
        auth = {"Authorization": f"Bearer {token}"} if token else {}
        return http(method, f"{self.api_url}/api{path}", body, {**auth, **(headers or {})})

    def signed_in_url(self, route: str = "") -> str:
        """What the launcher opens (api.launcher.signed_in_url), with a fresh one-time code, on `route`."""
        from api.auth import mint_login_code
        return f"{self.ui_url}/#/{route}?login={mint_login_code(self.token())}"

    def session_status(self, session_id: str) -> Optional[str]:
        status, detail = self.api("GET", f"/sessions/{session_id}")
        return detail.get("status") if status == 200 else None

    def log(self) -> str:
        try:
            return (self.home / ".cactus" / "api.log").read_text(encoding="utf-8", errors="replace")[-4000:]
        except OSError:
            return ""

    def save_log(self, target: Path) -> None:
        try:
            shutil.copyfile(self.home / ".cactus" / "api.log", target)
        except OSError:
            pass


@contextmanager
def serve(home: Path, artifacts: Path, name: str, isolated: bool = True) -> Iterator[CactusServer]:
    """A server for the duration of the block; its log is kept with the artifacts."""
    server = CactusServer(home, isolated=isolated)
    try:
        server.start()
        yield server
    finally:
        try:
            server.stop()
        finally:
            server.save_log(artifacts / f"{name}-api.log")


class BrowserWatch:
    """
    What went wrong in a test's pages: console errors, uncaught exceptions,
    failed requests and HTTP errors. A page that works produces none; a test
    that provokes one on purpose (a 400 from a validation) names it with
    allow(), by a pattern on the URL or the message.
    """

    def __init__(self) -> None:
        self.problems: list[str] = []
        self.console: list[str] = []
        # Chromium reports a resize observed late (the sidebar's logo follows its
        # title's height) as an error; the browser itself calls it benign.
        self._allowed: list[re.Pattern] = [re.compile(r"ResizeObserver loop")]

    def attach(self, page) -> None:
        page.on("console", self._on_console)
        page.on("pageerror", lambda error: self.problems.append(f"uncaught exception: {error}"))
        page.on("requestfailed", self._on_request_failed)
        page.on("response", self._on_response)

    def allow(self, *patterns: str) -> None:
        self._allowed += [re.compile(p) for p in patterns]

    def unexpected(self) -> list[str]:
        return [p for p in self.problems if not any(a.search(p) for a in self._allowed)]

    def assert_clean(self) -> None:
        problems = self.unexpected()
        assert not problems, "the page reported problems:\n  " + "\n  ".join(problems)

    def _on_console(self, message) -> None:
        # A failed fetch is logged by the browser with the resource's URL as the location.
        where = (message.location or {}).get("url", "")
        self.console.append(f"[{message.type}] {message.text} ({where})")
        if message.type == "error":
            self.problems.append(f"console error: {message.text} [{where}]")

    def _on_request_failed(self, request) -> None:
        failure = request.failure or ""
        if "ERR_ABORTED" not in failure:  # a navigation cancels what the page had in flight
            self.problems.append(f"request failed: {request.method} {request.url} ({failure})")

    def _on_response(self, response) -> None:
        if response.status >= 400:
            self.problems.append(f"HTTP {response.status} {response.request.method} {response.url}")


# --- page helpers ------------------------------------------------------------


def field(page, label: str):
    """
    The form or settings field whose <label> reads `label`, as its whole block
    (label, controls, hint), for what is next to its control (a Browse…
    button). The control itself is get_by_label(label, exact=True); a field
    of several controls is get_by_role("group", name=label).
    """
    assert '"' not in label
    return page.locator(f'xpath=//label[normalize-space(.)="{label}"]/..')


def option_labels(select) -> list[str]:
    return [text.strip() for text in select.locator("option").all_text_contents()]


def open_session_form(page, expect) -> None:
    page.get_by_role("button", name="New session").click()
    expect(page.get_by_role("heading", name="New local session")).to_be_visible()


def open_advanced(page):
    """The form's equivalent command, in its fold at the bottom: opened."""
    toggle = page.locator("summary", has_text=re.compile(r"^Command$"))
    if toggle.locator("xpath=..").get_attribute("open") is None:
        toggle.click()
    return toggle.locator("xpath=..").locator("pre")


def launch_tab(page, name: str) -> None:
    """Show one tab of the form's options (AWS, Network, Git, Analysis and budget, More), or unfold Container."""
    if name == "Container":
        fold = page.get_by_role("button", name=re.compile(r"^Container"))
        if fold.get_attribute("aria-expanded") != "true":
            fold.click()
        return
    page.get_by_role("tablist", name="Options").get_by_role("tab", name=re.compile(rf"^{re.escape(name)}")).click()


def session_chip(page, label: str):
    """A chip of the form's summary line (Agents, Editor, Attach with, Configuration...): its button."""
    return page.get_by_role("group", name="This session").get_by_role("button", name=re.compile(rf"^{re.escape(label)}"))


def choose_chip(page, label: str, option: str) -> None:
    """Open a chip's list and pick the option whose name starts with `option`."""
    session_chip(page, label).click()
    page.get_by_role("listbox", name=label).get_by_role("option", name=re.compile(rf"^\W*{re.escape(option)}")).click()


def pick_profile(page, name: str) -> None:
    """Tick a host profile in the profile picker, as a user searching for it."""
    bar = page.get_by_placeholder(re.compile(r"host profiles|a profile name"))
    bar.fill(name)
    # A checkbox's label: "A remote instance (profile <name>)" is a radio that names a profile too.
    page.locator("label").filter(has=page.get_by_text(name, exact=True)) \
        .locator("input[type=checkbox]").check()
    bar.press("Escape")


def write_config(server: CactusServer, data: dict) -> None:
    server.config_file.parent.mkdir(parents=True, exist_ok=True)
    server.config_file.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def read_json(path: Path) -> Optional[Any]:
    """The JSON in `path`, or None while it is missing or half-written."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_session(server: CactusServer, workspace: str, profiles: tuple[str, ...] = (),
                  access_keys: tuple[str, ...] = (), report: Optional[str] = None) -> str:
    """A finished session's record as a session leaves it on disk (meta.json, report.md); returns its id."""
    from cactus.session import SessionMetadata, generate_session_id, save_metadata, start_options

    session_id = generate_session_id()
    end = datetime.now(timezone.utc)
    meta = SessionMetadata(
        session_id=session_id,
        start_time=(end - timedelta(hours=1)).isoformat(),
        end_time=end.isoformat(),
        profiles=list(profiles),
        accounts=["123456789012"] * len(profiles),
        access_key_ids=list(access_keys),
        workspace_path=workspace,
        agents=["claude-code"],
        start_options=start_options(workspace, permissions=list(profiles) or None,
                                    no_aws=None if profiles else True, launch_ide=False),
    )
    session_dir = server.layout.session_dir(session_id)
    save_metadata(meta, session_dir)
    if report is not None:
        (session_dir / "report.md").write_text(report, encoding="utf-8")
    return session_id


def docker_cleanup(ws_hash: str) -> None:
    """What a session on `ws_hash` may leave in Docker, removed (as tests/e2e's running_session does)."""
    from cactus.devcontainer import network_name
    from cactus.egress import outbound_network, proxy_name

    containers = subprocess.run(["docker", "ps", "-aq", "--filter", f"label=cactus.workspace={ws_hash}"],
                                capture_output=True, text=True, timeout=60).stdout.split()
    for command in (["rm", "-f", *containers, proxy_name(ws_hash)],
                    ["network", "rm", outbound_network(ws_hash)], ["network", "rm", network_name(ws_hash)]):
        subprocess.run(["docker", *command], capture_output=True, timeout=120)


# --- fixtures ----------------------------------------------------------------


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Each phase's report on the item, so the page fixture knows a test failed (and takes a screenshot)."""
    outcome = yield
    report = outcome.get_result()
    setattr(item, f"rep_{report.when}", report)


@pytest.fixture(scope="session")
def ui_enabled() -> None:
    if os.environ.get("CACTUS_UI_TESTS") != "1":
        pytest.skip("set CACTUS_UI_TESTS=1 to run the Web UI's browser tests")
    if not WEB_BUILD.is_file():
        pytest.skip("the Web UI is not built: cd ui/web && npm ci && npm run build")


@pytest.fixture(scope="session")
def artifacts(tmp_path_factory) -> Path:
    path = Path(os.environ.get("CACTUS_UI_ARTIFACTS") or tmp_path_factory.getbasetemp() / "ui-artifacts")
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture(scope="session")
def server(ui_enabled, tmp_path_factory, artifacts) -> Iterator[CactusServer]:
    """The server most tests share, on an isolated home. Tests put back what they change there."""
    with serve(isolated_home(tmp_path_factory), artifacts, "server") as started:
        yield started


@pytest.fixture
def fresh_server(ui_enabled, tmp_path_factory, artifacts, request) -> Iterator[Callable[[], CactusServer]]:
    """A server of the test's own (one it may stop and start), on a home of its own."""
    with ExitStack() as stack:
        yield lambda: stack.enter_context(
            serve(isolated_home(tmp_path_factory, "ui-own-home"), artifacts, f"own-{request.node.name}"))


@pytest.fixture(scope="session")
def docker(ui_enabled) -> None:
    """Docker, for the tests that start a session (image build, network)."""
    if shutil.which("docker") is None:
        pytest.skip("Docker is not installed: starting a session needs it")
    if subprocess.run(["docker", "info"], capture_output=True, timeout=120).returncode != 0:
        pytest.skip("Docker is not reachable: starting a session needs it")


@pytest.fixture(scope="session")
def browser(ui_enabled):
    sync_api = pytest.importorskip("playwright.sync_api", reason="Playwright is not installed: pip install playwright")
    playwright = sync_api.sync_playwright().start()
    try:
        chromium = playwright.chromium.launch()
    except sync_api.Error as e:
        playwright.stop()
        pytest.skip(f"Playwright's Chromium does not start ({str(e).strip().splitlines()[0]}): "
                    "python -m playwright install --with-deps chromium")
    yield chromium
    chromium.close()
    playwright.stop()


@pytest.fixture(scope="session")
def expect(browser):
    """Playwright's expect, waiting as long as a slow machine needs."""
    from playwright.sync_api import expect as playwright_expect
    playwright_expect.set_options(timeout=TIMEOUT_MS)
    return playwright_expect


@pytest.fixture
def watch() -> BrowserWatch:
    return BrowserWatch()


@pytest.fixture
def new_page(browser, watch, request, artifacts) -> Iterator[Callable[[], Any]]:
    """
    Pages in fresh browser profiles (nothing kept from another test), all
    watched. A failed test leaves their screenshots and console; a passing one
    fails here if a page reported a problem it did not allow.
    """
    contexts = []

    def make():
        context = browser.new_context(viewport=VIEWPORT)
        context.set_default_timeout(TIMEOUT_MS)
        contexts.append(context)
        page = context.new_page()
        watch.attach(page)
        return page

    yield make
    failed = any(getattr(getattr(request.node, f"rep_{when}", None), "failed", False) for when in ("setup", "call"))
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", request.node.nodeid)[-150:]
    for i, context in enumerate(contexts):
        if failed:
            for j, page in enumerate(context.pages):
                try:
                    page.screenshot(path=str(artifacts / f"{name}-{i}{j}.png"), full_page=True)
                except Exception:  # a closed or crashed page: the console below still says why
                    pass
        context.close()
    if failed:
        (artifacts / f"{name}.console.txt").write_text(
            "\n".join(watch.console + ["", "problems:"] + watch.problems), encoding="utf-8")
    else:
        watch.assert_clean()


@pytest.fixture
def page(new_page):
    return new_page()


@pytest.fixture
def sign_in(request, expect) -> Callable[..., Any]:
    """
    Open the Web UI as the launcher does (a one-time code in the address), on
    `route`, and wait for the websocket. The shared server unless `via` names
    another (asked for only then, so a test on its own server does not start it).
    """
    def open_signed_in(page, route: str = "", via: Optional[CactusServer] = None):
        page.goto((via or request.getfixturevalue("server")).signed_in_url(route))
        expect(page.get_by_text(CONNECTED, exact=True)).to_be_visible()
        return page
    return open_signed_in


@pytest.fixture
def keep_files() -> Iterator[Callable[..., None]]:
    """Files a test changes on a shared server's home, put back as they were (or removed) afterwards."""
    saved: dict[Path, Optional[bytes]] = {}

    def keep(*paths: Path) -> None:
        for path in paths:
            saved.setdefault(path, path.read_bytes() if path.is_file() else None)

    yield keep
    for path, content in saved.items():
        if content is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(content)


@pytest.fixture
def finished_session(server) -> Iterator[Callable[..., str]]:
    """Finished sessions' records on the shared server, removed afterwards."""
    made: list[str] = []

    def make(**kwargs: Any) -> str:
        made.append(write_session(server, **kwargs))
        return made[-1]

    yield make
    for session_id in made:
        shutil.rmtree(server.layout.session_dir(session_id), ignore_errors=True)


@pytest.fixture
def session_form(page, sign_in, expect):
    """The sessions page with the New session form open, the host profiles loaded."""
    sign_in(page)
    open_session_form(page, expect)
    expect(page.get_by_placeholder(re.compile(r"^Search \d+ host profiles"))).to_be_visible()
    return page
