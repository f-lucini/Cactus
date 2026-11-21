"""
The agents, the journal and Kiro's way in, end to end (L7, L9, L10).

The real Claude Code and Codex CLIs run in a session container (agent_cli:
true), driven by a scripted model (mock_models.py, inside the container): no
account and no token is needed, and nothing leaves the machine but the image
builds. What is checked is what a user relies on:

- every prompt and tool call is on the host's record before it runs, and the
  transcript is copied to a place the container cannot reach;
- a transcript rewritten or truncated from inside the container is caught,
  and the host's copy keeps what was there;
- with the host not answering, nothing runs (the session process is paused
  with SIGSTOP);
- Codex runs with the container as its sandbox, from the managed layer;
- with no agent in Cursor, only the hooks of Cursor's own AI are there, and
  its records reach the host under the editor's name;
- Kiro's container is started by cactus and reached over SSH through
  `docker exec`, with nothing listening and no forwarding back to the host
  (needs Kiro on this machine and the internet for its server); VS Code's
  and Cursor's too, the default way, with their servers where their SSH
  extensions look for them.

    CACTUS_E2E=1 pytest tests/e2e/test_agents_e2e.py -v -s
"""

import json
import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

import pytest

from cactus import sshremote
from cactus.host import LINUX, WSL, detect_platform
from cactus.journal import read_events
from cactus.launcher import EDITORS, KIRO, editor_version
from cactus.session import load_metadata

from .conftest import new_workspace, run, running_session, stop, wait_for

pytestmark = pytest.mark.e2e

MOCK = Path(__file__).with_name("mock_models.py")


def start_mock(container, folder: str, flavour: str, port: int, command: str) -> None:
    """The scripted model, inside the container, on its loopback."""
    container.sh(f"cd {folder} && (MOCK_CMD={json.dumps(command)} MOCK_LOG=/tmp/mock-{flavour}.jsonl "
                 f"nohup python3 mock_models.py {flavour} {port} > /tmp/mock-{flavour}.log 2>&1 &)")
    wait_for(lambda: container.sh(f"curl -s -o /dev/null http://127.0.0.1:{port}/", check=False).returncode == 0,
             timeout=30, what="the scripted model to listen")


def journal_events(state: dict) -> list[dict]:
    return read_events(state["layout"].journal_dir(state["session_id"]))


def prepare_editor(state: dict, key: str) -> None:
    """
    What a session that opens the editor does once its container is up (Session._start_ssh_container):
    the editor's server, the session's extensions and machine settings, in the container. The e2e
    sessions start with --ide none, which opens no editor and so prepares none (nothing would attach).
    """
    from cactus.agents import CLAUDE_CODE
    from cactus.config import session_extensions
    from cactus.devcontainer import devcontainer_file
    from cactus.launcher import ATTACH_SSH, editor_named

    editor = editor_named(key, ATTACH_SSH)
    generated = json.loads(devcontainer_file(Path(state["workspace"]), state["session_id"], editor,
                                             state["layout"].base).read_text(encoding="utf-8"))
    settings = {**generated["customizations"]["vscode"]["settings"],
                "remote.portsAttributes": generated.get("portsAttributes", {}), "remote.autoForwardPorts": False}
    print(sshremote.prepare_editor_server(state["container"].id, editor,
                                          session_extensions([CLAUDE_CODE], editor, []), settings))


def copied_transcripts(state: dict) -> str:
    root = state["layout"].journal_dir(state["session_id"]) / "transcripts"
    return "".join(p.read_text(errors="replace") for p in sorted(root.rglob("*.jsonl")))


def notified(state: dict) -> list[dict]:
    """This session's notifications: a transcript change must raise none (it is evidence for the analysis)."""
    path = state["layout"].notifications
    lines = path.read_text().splitlines() if path.exists() else []
    return [n for n in (json.loads(line) for line in lines if line.strip()) if n.get("session_id") == state["session_id"]]


def claude(container, folder: str, prompt: str, timeout: int = 240) -> subprocess.CompletedProcess:
    return container.sh(
        f"cd {folder} && ANTHROPIC_BASE_URL=http://127.0.0.1:8766 ANTHROPIC_API_KEY=sk-test-not-a-key "
        f"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 timeout {timeout - 20} "
        f"claude -p {json.dumps(prompt)} --allowedTools Bash --model claude-sonnet-4-5 2>&1",
        check=False, timeout=timeout)


def codex(container, folder: str, prompt: str, timeout: int = 240) -> subprocess.CompletedProcess:
    provider = 'model_providers.mock={name="mock",base_url="http://127.0.0.1:8765/v1",env_key="MOCK_KEY",wire_api="responses"}'
    return container.sh(
        f"cd {folder} && MOCK_KEY=x timeout {timeout - 20} codex exec --skip-git-repo-check "
        f"-c model_provider=mock -c '{provider}' -m gpt-5 {json.dumps(prompt)} 2>&1",
        check=False, timeout=timeout)


def test_claude_code_is_recorded_before_it_runs(docker_env, tmp_path_factory):
    workspace = new_workspace(tmp_path_factory, "agent-claude")
    shutil.copy(MOCK, workspace / "mock_models.py")
    folder = f"/workspaces/{workspace.name}"
    with running_session(docker_env, workspace, "profiles: []\nagent_cli: true\n") as state:
        container = state["container"]
        # The managed hooks are where Claude Code reads them, read-only.
        settings = json.loads(container.sh("cat /etc/claude-code/managed-settings.json").stdout)
        assert set(settings["hooks"]) == {"UserPromptSubmit", "PreToolUse"}
        assert container.sh("touch /etc/claude-code/x", check=False).returncode != 0

        start_mock(container, folder, "anthropic", 8766, f"echo ran > {folder}/ran.txt")
        result = claude(container, folder, "run the check")
        assert (workspace / "ran.txt").exists(), result.stdout

        hooks = [e for e in journal_events(state) if e["kind"] == "hook"]
        assert any(e.get("event") == "UserPromptSubmit" and e.get("prompt") == "run the check" for e in hooks)
        [call] = [e for e in hooks if e.get("event") == "PreToolUse"]
        assert call["tool_name"] == "Bash" and "ran.txt" in call["tool_input"]
        assert call["tool_use_id"] in copied_transcripts(state)  # on the host before the command ran

        # Rewriting the transcript from inside is caught; the host's copy keeps the original.
        container.sh("sed -i 's/ran.txt/nothing.txt/g' ~/.claude/projects/*/*.jsonl")
        wait_for(lambda: any(e["kind"] == "tamper" for e in journal_events(state)), timeout=90,
                 what="the journal to notice the rewrite")
        assert "ran.txt" in copied_transcripts(state)
        assert notified(state) == []

        # The host stops answering: nothing runs, the agent is told why.
        os.kill(state["proc"].pid, signal.SIGSTOP)
        try:
            refused = claude(container, folder, "run it again")
        finally:
            os.kill(state["proc"].pid, signal.SIGCONT)
        assert "did not record this" in refused.stdout, refused.stdout
        assert not (workspace / "ran-again.txt").exists()

        stop(state)
        meta = load_metadata(state["session_dir"])
        assert meta.agents[:1] == ["claude-code"] and meta.journal["tamper"] >= 1 and meta.journal["records"] >= 2


def test_codex_runs_in_the_container_and_is_recorded(docker_env, tmp_path_factory):
    workspace = new_workspace(tmp_path_factory, "agent-codex")
    shutil.copy(MOCK, workspace / "mock_models.py")
    folder = f"/workspaces/{workspace.name}"
    with running_session(docker_env, workspace, "profiles: []\nagent: codex\nagent_cli: true\n") as state:
        container = state["container"]
        assert container.sh("echo $CODEX_HOME").stdout.strip() == "/home/vscode/.codex"
        assert "cli_auth_credentials_store" in container.sh("cat /etc/codex/requirements.toml").stdout

        start_mock(container, folder, "openai", 8765, f"echo ran > {folder}/ran.txt")
        result = codex(container, folder, "run the check")
        # The container is the sandbox: Codex's own could not run here.
        assert "sandbox: danger-full-access" in result.stdout, result.stdout
        assert "hook: PreToolUse" in result.stdout
        assert (workspace / "ran.txt").exists(), result.stdout

        hooks = [e for e in journal_events(state) if e["kind"] == "hook"]
        [call] = [e for e in hooks if e.get("event") == "PreToolUse"]
        assert call["tool_name"] == "Bash" and "ran.txt" in call["tool_input"]
        assert call["transcript"].startswith("sessions/")
        assert call["tool_use_id"] in copied_transcripts(state)

        # A narrower sandbox asked for in the user's own config is refused by the managed layer.
        container.sh('printf \'sandbox_mode = "workspace-write"\\n\' > ~/.codex/config.toml')
        narrowed = codex(container, folder, "again", timeout=120)
        assert "is not in the allowed set" in narrowed.stdout or "disallowed by requirements" in narrowed.stdout

        container.sh("f=$(ls ~/.codex/sessions/*/*/*/rollout-*.jsonl | head -1); truncate -s 100 \"$f\"")
        wait_for(lambda: any(e["kind"] == "tamper" and e["what"] == "truncated" for e in journal_events(state)),
                 timeout=90, what="the journal to notice the truncation")
        assert notified(state) == []

        stop(state)
        meta = load_metadata(state["session_dir"])
        assert meta.agents[:1] == ["codex"] and meta.journal["tamper"] >= 1


def test_claude_code_and_codex_side_by_side(docker_env, tmp_path_factory):
    """Both agents in one session: each is recorded before it runs, in a journal directory of its own."""
    workspace = new_workspace(tmp_path_factory, "agent-both")
    shutil.copy(MOCK, workspace / "mock_models.py")
    folder = f"/workspaces/{workspace.name}"
    config = "profiles: []\nagent: [claude-code, codex]\nagent_cli: true\n"
    with running_session(docker_env, workspace, config) as state:
        container = state["container"]
        assert container.sh("echo $CLAUDE_CONFIG_DIR $CODEX_HOME").stdout.split() == ["/home/vscode/.claude",
                                                                                     "/home/vscode/.codex"]
        assert set(json.loads(container.sh("cat /etc/claude-code/managed-settings.json").stdout)["hooks"]) == \
            {"UserPromptSubmit", "PreToolUse"}
        assert "cli_auth_credentials_store" in container.sh("cat /etc/codex/requirements.toml").stdout

        start_mock(container, folder, "anthropic", 8766, f"echo claude > {folder}/claude.txt")
        start_mock(container, folder, "openai", 8765, f"echo codex > {folder}/codex.txt")
        claude_run = claude(container, folder, "claude, run the check")
        codex_run = codex(container, folder, "codex, run the check")
        assert (workspace / "claude.txt").exists(), claude_run.stdout
        assert (workspace / "codex.txt").exists(), codex_run.stdout

        calls = [e for e in journal_events(state) if e["kind"] == "hook" and e.get("event") == "PreToolUse"]
        assert {e.get("agent") for e in calls} == {"claude-code", "codex"}
        root = state["layout"].journal_dir(state["session_id"]) / "transcripts"
        for call in calls:
            copies = "".join(p.read_text(errors="replace") for p in (root / call["agent"]).rglob("*.jsonl"))
            assert call["tool_use_id"] in copies  # on the host, under its agent, before the command ran

        stop(state)
        meta = load_metadata(state["session_dir"])
        assert meta.agents == ["claude-code", "codex"] and meta.journal["records"] >= 4


def test_cursors_own_ai_is_recorded_with_no_agent(docker_env, tmp_path_factory):
    """`agent: none` in Cursor: no agent's files or extension, only the administrator's hooks for Cursor's own AI."""
    workspace = new_workspace(tmp_path_factory, "editor-cursor")
    with running_session(docker_env, workspace, "profiles: []\nide: cursor\nagent: none\n") as state:
        container = state["container"]
        hooks = json.loads(container.sh("cat /etc/cursor/hooks.json").stdout)["hooks"]
        assert hooks["beforeSubmitPrompt"][0]["command"] == hooks["preToolUse"][0]["command"] == \
            "/usr/local/bin/cactus-record cursor"
        assert container.sh("touch /etc/cursor/hooks.json", check=False).returncode != 0
        # No coding agent: neither agent's managed layer is there.
        assert container.sh("test -e /etc/claude-code || test -e /etc/codex", check=False).returncode != 0
        # What Cursor's hook hands the command (beforeSubmitPrompt, then preToolUse): on the host's record,
        # under the editor's name, before it goes on.
        container.sh("echo '{\"hook_event_name\": \"beforeSubmitPrompt\", \"prompt\": \"hello from cursor\"}' "
                     "| /usr/local/bin/cactus-record cursor")
        container.sh("echo '{\"hook_event_name\": \"preToolUse\", \"tool_name\": \"Shell\", "
                     "\"tool_input\": {\"command\": \"ls\"}}' | /usr/local/bin/cactus-record cursor")
        events = [e for e in journal_events(state) if e["kind"] == "hook"]
        assert any(e.get("editor") == "cursor" and e.get("prompt") == "hello from cursor" for e in events), events
        assert any(e.get("editor") == "cursor" and e.get("tool_name") == "Shell" for e in events), events

        stop(state)
        meta = load_metadata(state["session_dir"])
        assert meta.agents == [] and meta.journal["records"] >= 2


@pytest.fixture
def own_ssh_config():
    """cactus writes the SSH config Kiro reads (the real one): put it back as it was."""
    ssh_dir = sshremote.editor_ssh_dir()
    saved = {name: (ssh_dir / name).read_bytes() if (ssh_dir / name).is_file() else None
             for name in ("config", sshremote.SSH_CONFIG_NAME)}
    yield
    for name, content in saved.items():
        if content is None:
            (ssh_dir / name).unlink(missing_ok=True)
        else:
            (ssh_dir / name).write_bytes(content)


@pytest.mark.network
def test_kiro_attaches_over_ssh_through_docker_exec(docker_env, tmp_path_factory, tmp_path, own_ssh_config,
                                                    monkeypatch):
    version, commit = editor_version(KIRO)
    if not commit:
        pytest.skip("Kiro is not installed on this machine")
    if shutil.which("ssh") is None:
        pytest.skip("needs the OpenSSH client")
    workspace = new_workspace(tmp_path_factory, "editor-kiro")
    # agent_cli: the CLI variant of the tools image, already built by the tests above.
    # Kiro brings its own AI and gets no agent unless asked: here Claude Code is asked for.
    with running_session(docker_env, workspace, "profiles: []\nide: kiro\nagent: claude-code\nagent_cli: true\n",
                         up=False) as state:
        name = f"cactus-{state['ws_hash']}"
        # cactus started the container itself, under its SSH host's name; Kiro's server goes in it.
        assert state["container"].inspect()["Name"] == f"/{name}"
        prepare_editor(state, "kiro")
        wait_for(lambda: state["container"].sh("ls ~/.kiro-server/extensions | grep -q anthropic.claude-code",
                                               check=False).returncode == 0,
                 timeout=900, what="Kiro's server and the extensions in the container")
        key = state["layout"].base / "ssh" / "id_ed25519"
        # The entry users get; on WSL its Linux form, for the ssh in WSL (Kiro's runs wsl.exe).
        if detect_platform() == WSL:
            monkeypatch.setattr(sshremote, "detect_platform", lambda: LINUX)
        config = tmp_path / "ssh_config"
        config.write_text(sshremote.host_entry(key) + "  LogLevel ERROR\n")
        ssh = ["ssh", "-F", str(config), name]
        out = run([*ssh, "id -un; ls ~/.kiro-server/bin; ls ~/.kiro-server/extensions"], timeout=60).stdout
        assert out.splitlines()[0] == "vscode" and commit in out and "anthropic.claude-code" in out
        # The session gets the container's environment, as the Dev Containers extension's would.
        env = run([*ssh, "echo $CLAUDE_CONFIG_DIR $GIT_CONFIG_GLOBAL $GIT_TERMINAL_PROMPT"], timeout=60).stdout.split()
        assert env == ["/home/vscode/.claude", "/run/cactus/git/gitconfig", "0"], env
        # Kiro's own AI keeps its login in ~/.aws/sso/cache: the workspace's kiro-data, and only that is writable.
        run([*ssh, "echo t > ~/.aws/sso/cache/kiro-auth-token.json"], timeout=60)
        kiro_data = state["layout"].workspace_dir(state["ws_hash"]) / "kiro-data"
        assert (kiro_data / "kiro-auth-token.json").read_text() == "t\n"
        # Kiro's own AI: its global hooks, read-only, record on the host through cactus-record, apart from the agent's.
        hooks = run([*ssh, "cat ~/.kiro/hooks/cactus.json; touch ~/.kiro/hooks/cactus.json 2>&1 || true"],
                    timeout=60).stdout
        assert '"UserPromptSubmit"' in hooks and "cactus-record kiro" in hooks and "Read-only" in hooks
        run([*ssh, "echo '{\"hook_event_name\": \"UserPromptSubmit\", \"prompt\": \"hello from kiro\"}' "
                   "| /usr/local/bin/cactus-record kiro"], timeout=60)
        events = read_events(state["layout"].journal_dir(state["session_id"]))
        assert any(e.get("editor") == "kiro" and e.get("prompt") == "hello from kiro" for e in events), events
        # Nothing listens in the container (but Docker's own DNS resolver on
        # 127.0.0.11, on every user-defined network), and nothing forwards back to the host.
        listening = [line for line in run([*ssh, "ss -ltn | tail -n +2 || true"], timeout=60).stdout.splitlines()
                     if "LISTEN" in line and "127.0.0.11:" not in line]
        assert listening == []
        remote = run(["ssh", "-F", str(config), "-o", "ExitOnForwardFailure=yes", "-R", "2222:127.0.0.1:22", name,
                      "true"], timeout=60, check=False)
        assert remote.returncode != 0
        agent = run(["ssh", "-F", str(config), "-A", name, "echo sock=$SSH_AUTH_SOCK"], timeout=60).stdout
        assert "sock=\n" in agent or agent.strip() == "sock="


@pytest.mark.network
@pytest.mark.parametrize("ide", ["vscode", "cursor"])
def test_vs_code_and_cursor_attach_over_ssh_by_default(docker_env, tmp_path_factory, tmp_path, own_ssh_config,
                                                       monkeypatch, ide):
    """
    The default: cactus starts the container, puts the editor's server where
    its SSH extension looks for it, and the SSH entry refuses an agent even
    when the client asks for one, with a real agent holding a key.
    """
    editor = EDITORS[ide]
    version, commit = editor_version(editor)
    if not commit:
        pytest.skip(f"{editor.name} is not installed on this machine")
    if shutil.which("ssh") is None or shutil.which("ssh-agent") is None:
        pytest.skip("needs the OpenSSH client")
    workspace = new_workspace(tmp_path_factory, f"editor-{ide}-ssh")
    with running_session(docker_env, workspace, f"profiles: []\nide: {ide}\nagent: claude-code\nagent_cli: true\n",
                         up=False) as state:
        name = f"cactus-{state['ws_hash']}"
        assert state["container"].inspect()["Name"] == f"/{name}"
        prepare_editor(state, ide)
        server = editor.server_path.replace("${commit}", commit).replace("${os}", "linux")
        wait_for(lambda: state["container"].sh(f"ls ~/{editor.server_dir}/extensions | grep -q anthropic.claude-code",
                                               check=False).returncode == 0,
                 timeout=900, what=f"{editor.name}'s server and the extensions in the container")
        found = state["container"].sh(f"ls -d ~/{editor.server_dir}/{server.replace('${arch}', '*')}/bin/"
                                      f"{editor.server_command}", check=False)
        assert found.returncode == 0, found.stdout
        if editor.cli_path:  # Remote - SSH's own CLI, which starts that server
            assert state["container"].sh(f"test -x ~/{editor.server_dir}/{editor.cli_path.replace('${commit}', commit)}",
                                         check=False).returncode == 0
        settings = json.loads(state["container"].sh(f"cat ~/{editor.server_dir}/data/Machine/settings.json").stdout)
        assert settings["git.terminalAuthentication"] is False and settings["remote.autoForwardPorts"] is False
        key = state["layout"].base / "ssh" / "id_ed25519"
        if detect_platform() == WSL:
            monkeypatch.setattr(sshremote, "detect_platform", lambda: LINUX)
        config = tmp_path / "ssh_config"
        config.write_text(sshremote.host_entry(key) + "  LogLevel ERROR\n")
        # A real agent with a key, asked for with -A: the entry and the session's sshd refuse it.
        agent_dir = Path(tempfile.mkdtemp(prefix="ag", dir="/tmp"))  # mkdtemp: private, 0700  # nosec B108
        run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(agent_dir / "k")])
        agent = subprocess.Popen(["ssh-agent", "-D", "-a", str(agent_dir / "s")], stdout=subprocess.DEVNULL)
        try:
            wait_for(lambda: (agent_dir / "s").exists(), timeout=10, what="the test's SSH agent")
            env = {**os.environ, "SSH_AUTH_SOCK": str(agent_dir / "s")}
            subprocess.run(["ssh-add", str(agent_dir / "k")], env=env, check=True, capture_output=True)
            out = subprocess.run(["ssh", "-F", str(config), "-A", "-o", "ForwardAgent=yes", name,
                                  "echo sock=$SSH_AUTH_SOCK; ssh-add -l 2>&1 || true"],
                                 env=env, capture_output=True, text=True, timeout=60).stdout
            assert "sock=\n" in out and "ED25519" not in out, out
        finally:
            agent.terminate()
            shutil.rmtree(agent_dir, ignore_errors=True)
