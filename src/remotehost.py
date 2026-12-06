"""
Remote sessions, the instance's side (remote.py is the computer's).

`python -m cactus.remotehost run <bundle.json>` runs one session on the
instance, as a systemd unit, from start to shutdown:

1. the session's profiles as AWS profiles of the instance's host whose
   credential_process reads the source credentials sent to /run/cactus (the
   memory-only copy, the AWS config file with them: never mounted in the
   container, and nothing written in the home directory). With
   `remote.mobile_signin`, before those end the user is asked for a sign-in
   on the mobile device, in the companion (companion.py), and the profiles
   then ask its token instead, renewed while it lasts. Then the folder
   checked out from its snapshot, the saved grants and hosts of the
   workspace, the agent's login;
2. the same `Session` a computer runs, with no editor: its policies, checks,
   egress proxy, journal, rotation and monitoring; the container started
   with the Dev Containers CLI;
3. the agent's CLI in the container for each turn: the task first, then
   every message the user sends from the channel (`claude -p --resume`,
   `codex exec resume`). At the end of a turn the channel gets the agent's
   last message (`channel.agent_replies`) or only that it finished. The
   agent ends its final message with `CACTUS: DONE` when the whole task is
   done (context.remote_turn_lines);
4. permission requests on the channel, by risk: low (no warning, and the
   checks, when on, found nothing) with a button; high only with a code from the
   authenticator app (`channel.totp`), sent in reply to the request's message
   or as `/approve r<n> <code>`, never by a button and never without the code
   (requestchat.py, shared with local sessions' chats).
   Without a channel nobody can answer, and a request
   gets the answer a session with no terminal gets;
5. the session ends at /stop, after `remote.idle_minutes` with no new input
   (`remote.done_minutes` after the agent said the task is done: at once
   without a channel), or at `remote.max_hours` (also when its credentials end, with
   `remote.end_with_credentials`); then the folder is committed on top of
   its snapshot, the secrets are deleted, the channel told, and the
   instance shuts down (it stops: `cactus stop <workspace>` brings the work back),
   except when the computer stopped it, which stops it once the work is back.

"""

import json
import os
import posixpath
import queue
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .agents import CLAUDE_CODE, CLAUDE_EFFORTS, CODEX_EFFORTS, KIRO_EFFORTS
from .channel import (CHAT_RULES, MAX_PARTS, Buttons, ChannelError, ChannelStore, Event, Messenger, connect,
                      looks_like_signin_secret, masked, message, part_messages, untrusted, untrusted_parts)
from .companion import REPLY_PREFIX
from .context import DONE_MARKER
from .journal import ASK_SECONDS, EDIT_TOOLS, written_files
from .config import DEFAULT_REMOTE_DONE_MINUTES, Config, Layout
from .devcontainer import PERM_COMMAND
from .credentials import atomic_write
from .remotelive import RETURN_DIR, LiveControl
from .requestchat import CODE, Pending, RequestAnswers
from .remote import END_MARGIN, HISTORY_BRANCH, PACKAGE_DIR, PYTHON, RESULT_BRANCH, SNAPSHOT_BRANCH, decode

CONTAINER_USER = "vscode"
WARN_BEFORE_END = timedelta(minutes=30)
# Before the time limit (remote.max_hours), which stops the agent even mid-turn: said this long ahead.
WARN_BEFORE_LIMIT = timedelta(minutes=10)
# A turn cut by the session's end (run_turn's timeout): what it says, so it is not offered a reply.
CUT_BY_END = "the turn did not finish before the session's end"
TICK_SECONDS = 1.0
MAX_QUEUED_INPUTS = 3
MAX_REPLY_CHARS = 200_000
# After the agent said the task is done (DONE_MARKER) the session waits remote.done_minutes for a reply, when it
# has a channel to reply on (without one it ends at once); after any other turn, remote.idle_minutes.
DONE_REASON = "the agent finished the task"
# The last thing the chat says: it is not read any more, and where the session goes on.
CHAT_CLOSED = "This chat no longer reads your messages."
CONTINUE_HINT = ("To carry the session on, use Continue on your computer (its card in Sessions › Remote, or "
                 "cactus start --continue); Bring back takes its work home.")
# Signing in on the mobile device: how long before the computer's credentials end it is asked for, how
# often the sign-in is checked, and how often it is asked again when there is none.
SIGN_IN_LEAD = timedelta(minutes=20)
SIGN_IN_CHECK_SECONDS = 60
SIGN_IN_ASK_AGAIN_SECONDS = 30 * 60
VOICE_CONFIRM_SECONDS = 15 * 60
PROFILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")
ACCOUNT_ID = re.compile(r"^\d{12}$")
# The mobile sign-in's Identity Center role (its permission set's), as written into the instance's AWS config.
ROLE_NAME = re.compile(r"^[\w+=,.@-]{1,64}$")

# remote.agent_permissions: ask. The tools not asked about: they read, edit the folder's files (what `edits`
# lets through anyway; EDIT_TOOLS below for the files that are asked about), plan or follow a subagent, whose
# own calls come through here too.
SAFE_TOOLS = {"Read", "Glob", "Grep", "LS", "NotebookRead", "Edit", "MultiEdit", "Write", "NotebookEdit",
              "TodoWrite", "TodoRead", "Task", "Agent", "ExitPlanMode", "BashOutput", "KillShell",
              "apply_patch", "update_plan", "view_image"}
# The tools among them that write files (journal.EDIT_TOOLS) are asked about after all when they write
# outside the folder (the agent's home among it, where Codex reads a config that can run commands) or the
# agent's settings in it, or through a symbolic link in it: all can run commands later, outside any tool
# call, so nobody would be asked about them. "Always" is never offered for those.
SETTINGS_NAMES = {".codex", ".claude", ".git", ".mcp.json", ".vscode", ".devcontainer"}
# The shell tools, whose command is what the user is shown. "Always" allows the tool (every command) for the
# rest of the session: asking about each exact command again was more than anyone answers on a phone.
SHELL_TOOLS = {"Bash", "shell", "exec_command", "local_shell", "container.exec"}
# What the hook prints when the user allowed a call: Claude Code's decision, which skips its own prompt (a
# prompt nobody can answer is a refusal). Codex never asks in the container: it needs nothing.
CLAUDE_ALLOW = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                                  "permissionDecisionReason": "the user allowed it on their mobile "
                                                                              "device"}})
# What a tool call can take to be shown on the phone, over channel.MAX_PARTS messages: the agent is told
# (context.phone_ask_lines), and a longer call is refused at once with how to split it.
ASK_SHOWN_CHARS = 14_000
ASK_ID = re.compile(r"^t(\d{1,6})$")
# Before a voice message's text, once the user confirmed it.
VOICE_NOTE = ("(Dictated by voice and transcribed automatically: a word may be misheard, a name or a technical term "
              "above all. Read it for what was meant; if a step depends on a word that looks wrong, ask first.)")

HELP = ("Text: the agent's next instruction.\n"
        "/status, /stop (end it), /revoke (its AWS access, for good), /signin\n"
        "/resume [HH:MM | +2h | now | off]: when the agent resumes after its usage limit\n"
        "Request r1: its buttons; high risk: reply to it with a code from your authenticator app "
        "(or /approve r1 <code>, /deny r1)\n"
        "Tool call t1: its buttons (or /allow t1, /always t1, /deny t1)\n"
        "Voice (channel.voice): /y sends its text\n\n"
        + CHAT_RULES)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def zone_of(name: Any) -> Any:
    """
    The computer's time zone, as the bundle names it (an IANA name, else a
    UTC offset like +02:00), so the times on the mobile device are the
    user's; UTC when it names none this instance knows.
    """
    from zoneinfo import ZoneInfo

    text = str(name or "")
    offset = re.fullmatch(r"([+-])(\d{2}):(\d{2})", text)
    if offset:
        minutes = int(offset.group(2)) * 60 + int(offset.group(3))
        return timezone(timedelta(minutes=minutes if offset.group(1) == "+" else -minutes))
    if re.fullmatch(r"[A-Za-z0-9_+-]{1,32}(/[A-Za-z0-9_+-]{1,32}){0,2}", text):
        try:
            return ZoneInfo(text)
        except (KeyError, ValueError, OSError):  # no such zone here, or no tzdata (ZoneInfoNotFoundError: a KeyError)
            pass
    return timezone.utc


def _hhmm(moment: datetime, zone: Any = timezone.utc) -> str:
    local = moment.astimezone(zone)
    return local.strftime("%H:%M ") + (local.tzname() or "UTC")


# --- the agent's CLI ----------------------------------------------------------------


@dataclass
class Turn:
    """One run of the agent's CLI, and what it said last (`done`: it ended with DONE_MARKER, taken out of `reply`)."""

    ok: bool
    reply: str = ""
    thread_id: Optional[str] = None
    detail: str = ""
    seconds: float = 0.0
    done: bool = False


# What may wrap the marker's line: Markdown emphasis or code, a quote, and the terminal's colours (Kiro's CLI
# prints plain text); and what may follow it: a code fence closing, Kiro's footer with the turn's credits.
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_FENCE = re.compile(r"^(`{3,}|~{3,})\w*$")
_KIRO_FOOTER = re.compile(r"^▸\s*(Credits|Time)\b")


def split_done(text: str) -> tuple[str, bool]:
    """
    The agent's reply without the done marker, and whether its last line
    was the marker (context.remote_turn_lines). Only the last line counts:
    the marker quoted in the middle of a reply ends nothing.
    """
    lines = text.rstrip().splitlines()
    end, fence = len(lines), None
    while end:
        bare = _ANSI.sub("", lines[end - 1]).strip()
        if not bare or _KIRO_FOOTER.match(bare):
            end -= 1
        elif _FENCE.match(bare) and fence is None:
            end -= 1
            fence = end
        else:
            break
    if not end or _ANSI.sub("", lines[end - 1]).strip().lstrip(">").strip(" `*_") != DONE_MARKER:
        return text, False
    start, after = end - 1, lines[end:]
    if fence is not None and start and _FENCE.match(_ANSI.sub("", lines[start - 1]).strip()):
        start -= 1  # a code block of the marker alone: gone with it
        after = [line for i, line in enumerate(after, end) if i != fence]
    return "\n".join(lines[:start] + after).rstrip(), True


def agent_command(agent: str, container: str, workdir: str, thread_id: Optional[str], permissions: str,
                  choice: Any = None, text: str = "") -> list[str]:
    """
    `docker exec` of the agent's CLI as the container's user, with the
    model and effort of `models:` (`choice`). The text goes on stdin, except
    for Cursor's CLI, which takes it as its last argument.

    - Claude Code: file edits without asking (`edits`, plus cactus-perm), or
      every tool (`all`).
    - Codex: full access in the container, as in a local session (its
      requirements, agents.py); it never asks, so `edits` is refused for
      it before the start (remote.py): `ask` holds its calls through the
      hooks, `all` does not.
    - Kiro's CLI: read and write tools trusted (`edits`), or every tool;
      resumes the last conversation of the folder.
    - Cursor's CLI: proposes changes (`edits`), or applies them and runs
      commands (`all`, its --force); effort comes with the model's variant.
    An API key (Kiro's, Cursor's) reaches the CLI from the environment of
    `docker exec` (`-e NAME` with no value), never its command line.
    """
    model = getattr(choice, "model", None)
    effort = getattr(choice, "effort", None)
    command = ["docker", "exec", "-i", "-u", CONTAINER_USER, "-w", workdir, "-e", f"HOME=/home/{CONTAINER_USER}"]
    if agent == "kiro":
        command += ["-e", "KIRO_API_KEY", container, f"/home/{CONTAINER_USER}/.local/bin/kiro-cli", "chat",
                    "--no-interactive", "--trust-all-tools" if permissions == "all" else "--trust-tools=read,write"]
        command += (["--model", model] if model else []) + (["--effort", effort] if effort in KIRO_EFFORTS else [])
        return command + (["--resume"] if thread_id else [])
    if agent == "cursor":
        command += ["-e", "CURSOR_API_KEY", container, f"/home/{CONTAINER_USER}/.local/bin/agent", "-p",
                    "--output-format", "json", "--trust", "--workspace", workdir]
        command += (["--force"] if permissions == "all" else []) + (["--model", model] if model else [])
        command += ["--resume", thread_id] if thread_id else []
        return command + [(" " + text) if text.startswith("-") else text]  # never read as an option
    command.append(container)
    if agent == "claude-code":
        command += ["claude", "-p", "--output-format", "json",
                    "--permission-mode", "bypassPermissions" if permissions == "all" else "acceptEdits"]
        if permissions != "all":
            command += ["--allowedTools", f"Bash({PERM_COMMAND}:*)"]  # asking for access needs no prompt
        # A level an agent does not take (Codex's minimal, Kiro's none) is left out rather than fail the run.
        command += (["--model", model] if model else []) + (["--effort", effort] if effort in CLAUDE_EFFORTS else [])
        if thread_id:
            command += ["--resume", thread_id]
        return command
    command += ["codex", "exec", "--json", "--skip-git-repo-check", "-c", 'approval_policy="never"']
    command += (["-m", model] if model else []) + (["-c", f'model_reasoning_effort="{effort}"']
                                                   if effort in CODEX_EFFORTS else [])
    if thread_id:
        command += ["resume", thread_id]
    return command + ["-"]


def parse_claude(stdout: str) -> Turn:
    """`claude -p --output-format json`: one JSON object, the last line that parses."""
    for line in reversed(stdout.strip().splitlines()):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("type") == "result":
            reply, done = split_done(str(data.get("result") or ""))
            return Turn(ok=not data.get("is_error") and data.get("subtype") == "success",
                        reply=reply[:MAX_REPLY_CHARS], done=done,
                        thread_id=data.get("session_id") if isinstance(data.get("session_id"), str) else None,
                        detail=str(data.get("subtype") or ""))
    return Turn(ok=False, detail="no result from Claude Code")


def parse_codex(stdout: str) -> Turn:
    """`codex exec --json`: its events, one per line; the thread id and the last agent message."""
    turn = Turn(ok=False, detail="no message from Codex")
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "thread.started" and isinstance(event.get("thread_id"), str):
            turn.thread_id = event["thread_id"]
        elif kind == "item.completed":
            item = event.get("item") or {}
            if item.get("type") in ("agent_message", "assistant_message") and isinstance(item.get("text"), str):
                reply, turn.done = split_done(item["text"])
                turn.reply, turn.ok, turn.detail = reply[:MAX_REPLY_CHARS], True, ""
        elif kind in ("turn.failed", "error"):
            turn.ok, turn.detail = False, str(event.get("message") or (event.get("error") or {}).get("message")
                                              or kind)[:500]
    return turn


def take_branches(repo: Any, source: Path, prefix: str) -> list[str]:
    """
    A repository's branches (`source`, its `.git`, the agent's writing) fetched into repo.git under `prefix`:
    git only reads objects from it (no hook of its runs on a fetch, nor its fsmonitor) and checks them
    (transfer.fsckObjects). The names taken, at most MAX_HISTORY_BRANCHES, each a plain branch name.
    """
    from .shadow import BRANCH_NAME, MAX_HISTORY_BRANCHES

    safe = ["-c", f"safe.directory={source}", "-c", "protocol.file.allow=always"]
    listed = repo.git(*safe, "ls-remote", "--heads", "--", str(source)).decode("utf-8", errors="replace")
    names = []
    for line in listed.splitlines():
        _commit, _, ref = line.partition("\t")
        name = ref.removeprefix("refs/heads/")
        if ref.startswith("refs/heads/") and BRANCH_NAME.match(name):
            names.append(name)
    names = names[:MAX_HISTORY_BRANCHES]
    if names:
        repo.git(*safe, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--", str(source),
                 *(f"+refs/heads/{name}:{prefix}{name}" for name in names))
    return names


def _small_text(path: Path, limit: int = 64 * 1024) -> str:
    """A small file the container wrote, as text: never through a link, never past `limit` bytes."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        return os.read(fd, limit).decode("utf-8", errors="replace")
    finally:
        os.close(fd)


def _origin_url(config: Path) -> Optional[str]:
    """
    `remote.origin.url` of a repository the agent made, read from its config file alone (no include followed,
    no other config read), or None.
    """
    try:
        if config.is_symlink() or not config.is_file() or config.stat().st_size > 64 * 1024:
            return None
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
        result = subprocess.run(["git", "config", "--file", str(config), "--get", "remote.origin.url"],
                                capture_output=True, timeout=30, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    url = result.stdout.decode("utf-8", errors="replace").strip()
    return url[:500] if result.returncode == 0 and url else None


def run_turn(agent: str, command: list[str], text: str, timeout: float,
             run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
             env: Optional[dict[str, str]] = None) -> Turn:
    started = time.monotonic()
    try:
        result = run(command, input=b"" if agent == "cursor" else text.encode("utf-8"), capture_output=True,
                     timeout=max(60.0, timeout), env=env)
    except subprocess.TimeoutExpired:
        return Turn(ok=False, detail=CUT_BY_END, seconds=time.monotonic() - started)
    except OSError as e:
        return Turn(ok=False, detail=str(e), seconds=time.monotonic() - started)
    stdout = result.stdout.decode("utf-8", errors="replace")
    if agent in ("claude-code", "cursor"):  # Cursor's CLI prints the same result object
        turn = parse_claude(stdout)
    elif agent == "kiro":  # plain text, and the folder's last conversation to resume
        reply, done = split_done(stdout.strip())
        turn = Turn(ok=result.returncode == 0, reply=reply[-MAX_REPLY_CHARS:], thread_id="last", done=done,
                    detail="" if result.returncode == 0 else f"exit {result.returncode}")
    else:
        turn = parse_codex(stdout)
    if not turn.ok and not turn.reply and result.returncode != 0:
        turn.detail = (turn.detail + ": " if turn.detail else "") + \
            result.stderr.decode("utf-8", errors="replace").strip()[-500:]
    turn.seconds = time.monotonic() - started
    return turn


# --- requests on the channel ------------------------------------------------------------


@dataclass
class ToolAsk:
    """A tool call the agent asks to make, held by the journal until the user answers on the mobile device."""

    number: int
    record_id: str
    tool: str
    shown: str
    always: str  # what "always" allows: the tool
    since: float = 0.0
    message_id: Optional[str] = None


def tool_detail(event: dict[str, Any]) -> tuple[str, str]:
    """What a tool call shows the user (a shell tool's command), and what "always" allows: the tool."""
    tool = str(event.get("tool_name", ""))
    raw = str(event.get("tool_input", ""))
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    command = data.get("command") if isinstance(data, dict) else None
    if isinstance(command, list):
        command = " ".join(str(part) for part in command)
    if tool in SHELL_TOOLS and isinstance(command, str):
        return command, tool
    return raw, tool


def edit_targets(event: dict[str, Any]) -> Optional[list[str]]:
    """The files a file-writing tool call writes, as its input names them; None when that cannot be told."""
    tool = str(event.get("tool_name", ""))
    if event.get("tool_input_clipped"):
        # The journal kept them uncut when it clipped the input (a long file's content).
        kept = event.get("tool_input_targets")
        return list(kept) if isinstance(kept, list) and kept and all(isinstance(t, str) for t in kept) else None
    try:
        data = json.loads(str(event.get("tool_input", "")))
    except (ValueError, RecursionError):
        return None
    return written_files(tool, data)


def writes_beyond(path: str, folder: str) -> bool:
    """
    Whether a file a tool writes is outside `folder` (the container's) or
    among the agent's settings in it, as its path reads. A `..` in it is
    asked about too: through a link on the way it can lead anywhere.
    """
    if path.startswith("~") or "\0" in path or ".." in path.split("/"):
        return True
    full = posixpath.normpath(posixpath.join(folder, path))
    if not full.startswith(folder.rstrip("/") + "/"):
        return True
    return any(part in SETTINGS_NAMES for part in full[len(folder.rstrip("/")) + 1:].split("/"))


# Claude Code's memory of the project (its auto memory: MEMORY.md and the notes it links), kept in its home for
# the next conversations here. Markdown the agent reads, as it reads the folder's own files (CLAUDE.md among
# them), and no setting: nothing in it runs or changes what the agent may do. So it is written without asking,
# as the folder is; the rest of the home (settings, hooks, commands, skills, transcripts) is still asked about.
CLAUDE_MEMORY = re.compile(r"^" + re.escape(CLAUDE_CODE.home)
                           + r"/projects/[A-Za-z0-9_-][A-Za-z0-9._-]{0,199}/memory/[A-Za-z0-9_-][A-Za-z0-9._-]{0,119}\.md$")


def claude_memory_file(path: str) -> bool:
    """Whether a file a tool writes is one of Claude Code's memory notes, as its path reads (no `.`, `..`, `//`)."""
    return bool(CLAUDE_MEMORY.match(path)) and posixpath.normpath(path) == path


def through_link(path: str, folder: str, host_folder: Path) -> bool:
    """
    Whether a file a tool writes in `folder` (the container's, which is
    `host_folder` here) is reached through a link: a symbolic one, which the
    repository can hold or an earlier command made, and which can point
    anywhere, the agent's settings or home included; or a file with another
    name too (a hard link), which an earlier command can make to the agent's
    settings in the folder. What does not exist yet is no link.
    """
    current = host_folder
    parts = posixpath.normpath(posixpath.join(folder, path))[len(folder.rstrip("/")) + 1:].split("/")
    for number, part in enumerate(parts, 1):
        current = current / part
        try:
            found = os.lstat(current)
            if stat.S_ISLNK(found.st_mode) or (number == len(parts) and not stat.S_ISDIR(found.st_mode)
                                               and found.st_nlink > 1):
                return True
        except FileNotFoundError:
            return False
        except OSError:
            return True  # cannot tell
    return False


def tool_label(tool: str) -> str:
    """A tool's name on a button: the container chose it, so letters, digits and _.:- only."""
    return re.sub(r"[^\w.:-]", "", tool)[:30] or "this tool"


def _attempt(action: Callable[[], Any]) -> Any:
    """
    One step of a session's end, whose failure is printed and stops none
    of the steps after it (the secrets wiped, the state, the shutdown).
    None when it failed.
    """
    try:
        return action()
    except Exception:
        traceback.print_exc()
        return None


# --- the host ------------------------------------------------------------------


class RemoteHost(LiveControl, RequestAnswers):
    """One remote session on its instance; the computer sees and changes it through LiveControl (remotelive.py)."""

    def __init__(self, bundle_path: Path, layout: Optional[Layout] = None,
                 run: Callable[..., subprocess.CompletedProcess] = subprocess.run):
        data = json.loads(bundle_path.read_text(encoding="utf-8"))
        self.data = data
        self.id: str = data["id"]
        self.root = Path(data["root"])
        self.secrets = Path(data["secrets"])
        self.config: Config = decode(Config, data["config"])
        self.workspace = self.root / "work" / data["workspace_name"]
        self.ends_by = datetime.fromisoformat(data["ends_by"])
        self.idle = timedelta(minutes=int(data["idle_minutes"]))
        self.done = timedelta(minutes=int(data.get("done_minutes") or DEFAULT_REMOTE_DONE_MINUTES))
        self.permissions = str(data.get("agent_permissions", "edits"))
        self.zone = zone_of(data.get("timezone"))
        # Claude Code or Codex, or the editor's own AI as its CLI (Kiro's, Cursor's): remote.py chose.
        self.agent: str = data.get("agent") or (self.config.agents[0] if self.config.agents else "claude-code")
        self.native = self.agent in ("kiro", "cursor")
        self.layout = layout or Layout()
        self._run = run
        self.session: Any = None
        self.container: Optional[str] = None
        self.thread_id: Optional[str] = None
        self.events: "queue.SimpleQueue[tuple[str, Any]]" = queue.SimpleQueue()
        self.inputs: list[str] = []
        self.busy = False
        self.turns = 0
        self.idle_since: Optional[datetime] = None
        # When the session ends after the agent said the task is done (DONE_MARKER), unless the user replies.
        self.done_by: Optional[datetime] = None
        self.sent: dict[str, Pending] = {}
        self._request_count = 0
        self.buttons = Buttons()
        self.store = ChannelStore(self.secrets / "channel")
        self.messenger: Optional[Messenger] = None
        self._stop_polling = threading.Event()
        self.warned_end = False
        self.warned_limit = False
        self.said_ended = False
        self.finished = False
        self.last_reply = ""
        # Whether the chat was shown the agent's reply to its last turn: if not, the session's end shows its last
        # message (channel.agent_replies), so the user can go on from what it said.
        self.reply_shown = True
        self.turn_started: Optional[datetime] = None
        # The repositories the agent made in the folder, taken at the end (take_nested), for state.json.
        self.nested: list[dict[str, Any]] = []
        self._last_sync = 0.0
        # A voice message's text waiting for /y, and until when.
        self.heard: Optional[tuple[str, float]] = None
        # The mobile device's sign-in (companion.py): the token's store, whether it works (checked once a
        # minute), and when it was last asked for.
        self.mobile = bool(data.get("signin"))
        self.signed_in = False
        self.tokens: Any = None
        if self.mobile:
            from .companion import Tokens
            self.tokens = Tokens(self.secrets / "sso")
        self.signin_asked: Optional[float] = None
        self._last_signin_check = 0.0
        self._polling = False
        self.code_failures = 0
        # remote.agent_permissions: ask: the tool calls waiting for an answer, by number, and those allowed
        # for the rest of the session.
        self.asks: dict[int, ToolAsk] = {}
        self.always: set[str] = set()
        self._ask_count = 0
        # The agent's usage limit (limits.py): the last one it reached, when it resumes (resume.remote, or the
        # user's /resume), and the transcripts' scanner, which knows the reset to the second.
        self.limit: Any = None
        self.resume_at: Optional[datetime] = None
        # A template's repositories, cloned at the start: the snapshot they make, and what was cloned.
        self.base: Optional[str] = None
        self.repos: list[dict[str, Any]] = []
        self.limit_scanner: Any = None
        self._last_limit_scan = 0.0

    # --- records ------------------------------------------------------------------

    def write_state(self, status: str, **extra: Any) -> None:
        record = {"status": status, "time": _now().isoformat(timespec="seconds"),
                  "session_id": self.session.session_id if self.session else None,
                  "ends_by": self.ends_by.isoformat(), "turns": self.turns,
                  # What the computer needs to continue it later (remote.continue_session): the conversation,
                  # and the records of every run of it on this instance.
                  "thread_id": self.thread_id, "runs": self.runs(),
                  "limit": self.limit.to_dict() if self.limit else None,
                  "resume_at": self.resume_at.isoformat(timespec="seconds") if self.resume_at else None,
                  **({"base": self.base, "repos": self.repos} if self.base else {}), **extra}
        atomic_write(self.root / "state.json", json.dumps(record, indent=2) + "\n", 0o600)

    def runs(self) -> list[str]:
        """The session ids of this remote session's runs on the instance, the earlier ones first."""
        earlier = [r for r in self.data.get("runs") or [] if isinstance(r, str) and re.match(r"^[\w-]{1,64}$", r)]
        current = [self.session.session_id] if self.session and self.session.session_id not in earlier else []
        return earlier + current

    def log_decision(self, **record: Any) -> None:
        line = json.dumps({"time": _now().isoformat(timespec="seconds"), **record})
        with open(self.root / "decisions.jsonl", "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def send(self, text: str, buttons: Optional[list[tuple[str, str]]] = None) -> Optional[str]:
        """To the mobile device; buttons only where the service has them (every message names its text commands)."""
        if self.messenger is None:
            return None
        try:
            return self.messenger.send(text, buttons if self.messenger.supports_buttons else None)
        except ChannelError as e:
            print(f"channel: {e}", flush=True)
            return None

    def _quietly(self, action: Callable[[], Any]) -> None:
        """A courtesy call to the service (a button cleared, a message deleted): its failure changes nothing."""
        if self.messenger is None:
            return
        try:
            action()
        except ChannelError as e:
            print(f"channel: {e}", flush=True)

    def _hhmm(self, moment: datetime) -> str:
        """A time as the user reads it: their computer's zone."""
        return _hhmm(moment, self.zone)

    @property
    def buttons_shown(self) -> bool:
        """Whether the service shows the buttons: without them, every message names its text commands."""
        return self.messenger is not None and self.messenger.supports_buttons

    @property
    def totp_on(self) -> bool:
        """`channel.totp`, or with it unset, whether the computer sent an authenticator's seed."""
        return self.config.channel.totp_on(self.store.totp_seed() is not None)

    @property
    def container_folder(self) -> str:
        """The folder as the container sees it: where the agent works."""
        return f"/workspaces/{self.workspace.name}"

    @property
    def channel_user(self) -> Optional[str]:
        return self.messenger.pairing.user if self.messenger else None

    # --- setting up ---------------------------------------------------------------

    def source_files(self) -> list[Path]:
        return [self.secrets / "aws" / f"{p}.json" for p in self.data["profiles"] if PROFILE_NAME.match(p)]

    def source_end(self) -> Optional[datetime]:
        """When the session's AWS access ends: never while a mobile sign-in renews it."""
        return None if self.signed_in else self.files_end()

    def files_end(self) -> Optional[datetime]:
        """When the credentials the computer sent end."""
        ends = []
        for path in self.source_files():
            try:
                ends.append(datetime.fromisoformat(json.loads(path.read_text(encoding="utf-8"))["Expiration"]))
            except (OSError, ValueError, KeyError):
                continue
        return min(ends) if ends else None

    def write_aws_config(self) -> None:
        """
        The instance's own profiles: credential_process on the memory-only
        copies of the user's temporary credentials, which the session scopes
        down for the container as it does on the computer.
        """
        lines = []
        for profile in self.data["profiles"]:
            if not PROFILE_NAME.match(profile):
                continue
            lines.append(f"[profile {profile}]")
            sso = (self.data.get("signin") or {}).get("profiles", {}).get(profile) if self.mobile else None
            if (self.secrets / "aws" / f"{profile}.json").is_file():
                command = (f"/usr/bin/env PYTHONPATH={PACKAGE_DIR} {PYTHON} -m cactus.remotehost credentials "
                           f"--dir {self.secrets / 'aws'} {profile}")
                if sso and ACCOUNT_ID.match(str(sso.get("account"))) and ROLE_NAME.match(str(sso.get("role"))):
                    # Once signed in on the mobile device, its token's role credentials; the computer's until then.
                    command += f" --sso {self.secrets / 'sso'} {sso['account']} {sso['role']}"
                lines.append(f"credential_process = {command}")
            region = (self.data.get("regions") or {}).get(profile)
            if region:
                lines.append(f"region = {region}")
            lines.append("")
        # In the memory-only directory, named by the environment for this process and what it runs (the
        # Session's boto3, credential_process): nothing of the host's home is written, or removed at the end.
        config = self.secrets / "aws-config"
        atomic_write(config, "\n".join(lines), 0o600)
        os.environ["AWS_CONFIG_FILE"] = str(config)
        os.environ["AWS_SHARED_CREDENTIALS_FILE"] = str(self.secrets / "aws-credentials-none")

    def checkout(self) -> None:
        """
        The folder from its snapshot, as files only: git's data stays in the
        repository beside it (repo.git, outside the container's reach), which
        commits the folder at the end (`commit_result`). A `.git` in the folder
        would be the agent's to change: the work must not come back through
        anything it can rewrite. With remote.git_history the folder does get
        one (`make_repository`), but the files still come back through
        repo.git, and of that repository only commits are taken.
        """
        from .shadow import ShadowRepo

        self.checkout_read_only()
        if self.workspace.exists():
            return
        self.workspace.parent.mkdir(parents=True, exist_ok=True)
        ShadowRepo(self.root / "repo.git", self.workspace).materialize(f"refs/heads/{SNAPSHOT_BRANCH}", self.workspace)
        repos = (self.data.get("template") or {}).get("repos") or []
        if repos:
            self.clone_repos(repos)
        if self.history_branch():
            self.make_repository()
        self.make_nested_repositories()

    def make_nested_repositories(self) -> None:
        """
        The repositories inside the user's folder that came with their branch's history (remote.nested_history):
        each made a repository at its commit, as make_repository makes the folder's, so the agent commits there
        as at home. Their files are the snapshot's already; their commits go back with the others' (take_nested).
        """
        from .remote import NESTED_HISTORY_BRANCH, NESTED_PATH
        from .shadow import BRANCH_NAME, REMOTE_NAME, REMOTE_URL, SEND_MAX_NESTED_REPOS

        listed = self.data.get("nested_history") or []
        for item in listed[:SEND_MAX_NESTED_REPOS] if isinstance(listed, list) else []:
            if not isinstance(item, dict):
                continue
            path, branch, index = item.get("path"), item.get("branch"), item.get("index")
            if not (isinstance(path, str) and NESTED_PATH.match(path) and isinstance(branch, str)
                    and BRANCH_NAME.match(branch) and isinstance(index, int) and not isinstance(index, bool)):
                continue
            target = self.workspace / path
            if target.is_symlink() or not target.is_dir() or (target / ".git").exists():
                continue
            git = ["git", "-c", "core.hooksPath=/dev/null", "-C", str(target)]
            for command in (["init", "-q", "--initial-branch", branch],
                            ["fetch", "-q", "--no-tags", "--update-head-ok", "--no-write-fetch-head",
                             str(self.root / "repo.git"), f"refs/heads/{NESTED_HISTORY_BRANCH}{index}:refs/heads/{branch}"],
                            ["reset", "-q"]):
                result = self._run([*git, *command], capture_output=True, timeout=1800)
                if result.returncode != 0:
                    detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()[-300:]
                    print(f"nested {path}: its history could not be set up (git {command[0]}): {detail}", flush=True)
                    break
            remotes = item.get("remotes") or {}
            for name, url in list(remotes.items())[:10] if isinstance(remotes, dict) else []:
                if isinstance(name, str) and isinstance(url, str) and REMOTE_NAME.match(name) and REMOTE_URL.match(url):
                    self._run([*git, "remote", "add", name, url], capture_output=True, timeout=60)

    def checkout_read_only(self) -> None:
        """
        read_only_folders: each copy from read-only.git (branch ro-N) into
        read-only/<name>, where the session's config names it and the
        container mounts it read-only. Nothing is ever taken from there: the
        work comes back from repo.git. Kept for a continued run.
        """
        from .remote import READ_ONLY_NAME
        from .shadow import ShadowRepo

        names = self.data.get("read_only") or []
        if not names:
            return
        if not isinstance(names, list) or not all(isinstance(n, str) and READ_ONLY_NAME.match(n) for n in names):
            raise RuntimeError("the bundle's read_only names are not folder names")
        root = self.root / "read-only"  # remote.read_only_root: where the session's config names them
        repo = ShadowRepo(self.root / "read-only.git", root)
        for index, name in enumerate(names):
            target = root / name
            if not target.exists():
                repo.materialize(f"refs/heads/ro-{index}", target)

    def history_branch(self) -> Optional[str]:
        """The folder's branch that came with its history (remote.git_history), None for files only."""
        from .shadow import BRANCH_NAME

        branch = (self.data.get("history") or {}).get("branch")
        return branch if isinstance(branch, str) and BRANCH_NAME.match(branch) else None

    def make_repository(self) -> None:
        """
        remote.git_history: the folder becomes a repository at the commit the
        computer's was on, its branch checked out with the index at that
        commit, so the agent sees the user's uncommitted changes as they are
        there and commits on top. The work still comes back as files through
        repo.git (`commit_result`, which leaves `.git` out); of this repository
        only the agent's commits are taken (`take_commits`).
        """
        from .shadow import REMOTE_NAME, REMOTE_URL

        branch = self.history_branch()
        git = ["git", "-c", "core.hooksPath=/dev/null", "-C", str(self.workspace)]
        for command in (["init", "-q", "--initial-branch", branch],
                        ["fetch", "-q", "--no-tags", "--update-head-ok", "--no-write-fetch-head",
                         str(self.root / "repo.git"), f"refs/heads/{HISTORY_BRANCH}:refs/heads/{branch}"],
                        ["reset", "-q"]):
            result = self._run([*git, *command], capture_output=True, timeout=1800)
            if result.returncode != 0:
                detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()[-500:]
                raise RuntimeError(f"the folder's history could not be set up (git {command[0]}): {detail}")
        remotes = (self.data.get("history") or {}).get("remotes") or {}
        for name, url in list(remotes.items())[:10] if isinstance(remotes, dict) else []:
            if isinstance(name, str) and isinstance(url, str) and REMOTE_NAME.match(name) and REMOTE_URL.match(url):
                self._run([*git, "remote", "add", name, url], capture_output=True, timeout=60)

    def take_commits(self, repo: Any) -> None:
        """
        The agent's branches, from the folder's repository into repo.git under
        refs/agent/, for the computer to fetch: commits and branch names only.
        That repository is the agent's writing, so git only reads objects from
        it (no hook of its runs on a fetch from it, nor its fsmonitor) and
        checks them; a `.git` that is not a plain directory is not read.
        """
        from .remote import AGENT_REFS

        source = self.workspace / ".git"
        if source.is_symlink() or not source.is_dir():
            print("history: the folder's .git is not a directory any more: no commits taken", flush=True)
            return
        repo.drop_refs(AGENT_REFS)
        take_branches(repo, source, AGENT_REFS)

    def take_nested(self, repo: Any, paths: list[str]) -> list[dict[str, Any]]:
        """
        The repositories the agent made in the folder (a clone), as take_commits takes the folder's own: their
        branches into repo.git under refs/nested/<n>/, commits and branch names only, for the computer to make
        each a repository again at Apply (remote.bring_nested). With each, read as text and checked: the branch
        checked out and the `origin` URL, never anything else of its configuration. A repository whose `.git` is
        not a plain directory, or that is not on a branch, is left as files.
        """
        from .remote import NESTED_REFS
        from .shadow import BRANCH_NAME, MAX_NESTED_REPOS, REMOTE_URL, ShadowError

        repo.drop_refs(NESTED_REFS)
        found: list[dict[str, Any]] = []
        # The user's own first (sent at the start, all of them), then at most MAX_NESTED_REPOS the agent made.
        keep = self.sent_repositories()
        theirs = [p for p in paths if p in keep]
        for path in theirs + [p for p in paths if p not in keep][:MAX_NESTED_REPOS]:
            source = self.workspace / path / ".git"
            if source.is_symlink() or not source.is_dir() or (self.workspace / path).is_symlink():
                continue
            try:
                head = _small_text(source / "HEAD").strip()
                branch = head.removeprefix("ref: refs/heads/") if head.startswith("ref: refs/heads/") else ""
                index = len(found)
                names = take_branches(repo, source, f"{NESTED_REFS}{index}/")
            except (OSError, ShadowError) as e:
                print(f"nested {path}: {e}", flush=True)
                continue
            if not names:
                continue
            url = _origin_url(source / "config")
            found.append({"path": path, "index": index, "branches": names,
                          "branch": branch if BRANCH_NAME.match(branch) and branch in names else names[0],
                          "url": url if url and REMOTE_URL.match(url) else None})
        return found

    def clone_repos(self, repos: list[dict[str, Any]]) -> None:
        """
        A template's repositories into the folder, before anything else runs:
        cloned here by the host's git (no hooks, no submodules, no local or
        file transport, the session's own git.credentials token for the host),
        their files only into the folder, as for any folder: git's data stays
        out of the agent's reach. The folder is then the session's snapshot
        (`base` in state.json, on top of the computer's empty one): what comes
        back is the agent's work on those files, and the computer can lay it
        over its own clones of the same commits.
        """
        from .shadow import ShadowRepo

        cloned = []
        for repo in repos[:20]:
            url, branch, path = str(repo.get("url", "")), repo.get("branch"), str(repo.get("path") or "")
            if not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d{1,5})?/[A-Za-z0-9._~-][A-Za-z0-9._~/-]*", url) or \
                    not (path == "." or re.fullmatch(r"[A-Za-z0-9._][A-Za-z0-9._-]{0,99}", path)) or path == "..":
                raise RuntimeError(f"not a repository a template may name: {url[:200]}")
            if branch is not None and (not re.fullmatch(r"[A-Za-z0-9._][A-Za-z0-9._/-]{0,199}", str(branch))
                                       or ".." in str(branch)):
                raise RuntimeError(f"not a branch: {str(branch)[:100]}")
            scratch = self.root / "clones" / (path if path != "." else "_root")
            shutil.rmtree(scratch, ignore_errors=True)
            scratch.parent.mkdir(parents=True, exist_ok=True)
            print(f"Cloning {url}{f' ({branch})' if branch else ''}...", flush=True)
            command = ["git", *self.git_safety(url), "clone", "-q", "--depth", "1", "--no-recurse-submodules"]
            command += (["--branch", str(branch)] if branch else []) + ["--", url, str(scratch)]
            result = self._run(command, capture_output=True, timeout=1800, env=self.git_env())
            if result.returncode != 0:
                detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()[-500:]
                raise RuntimeError(f"git clone {url} failed: {detail}")
            commit = self._run(["git", "-C", str(scratch), "rev-parse", "HEAD"], capture_output=True,
                               timeout=60).stdout.decode().strip()
            shutil.rmtree(scratch / ".git", ignore_errors=True)
            target = self.workspace if path == "." else self.workspace / path
            target.mkdir(parents=True, exist_ok=True)
            for item in scratch.iterdir():
                destination = target / item.name
                if item.is_dir() and not item.is_symlink():
                    shutil.copytree(item, destination, symlinks=True, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, destination, follow_symlinks=False)
            shutil.rmtree(scratch, ignore_errors=True)
            cloned.append({"url": url, "branch": branch, "path": path, "commit": commit[:40]})
        repo = ShadowRepo(self.root / "repo.git", self.workspace)
        empty = repo.git("rev-parse", f"refs/heads/{SNAPSHOT_BRANCH}").decode().strip()
        base = repo.snapshot(f"refs/heads/{SNAPSHOT_BRANCH}", f"cactus: {self.id}, the template's repositories",
                             parent=empty)
        self.base = base.commit
        self.repos = cloned

    def git_safety(self, url: str) -> list[str]:
        """The host's git for a clone: no hooks or local transports; a token for the host only when one was sent."""
        safety = ["-c", "core.hooksPath=/dev/null", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
                  "-c", "credential.helper="]
        import fnmatch

        host = url.split("/", 3)[2].lower()
        repo = url.split("/", 3)[3].removesuffix(".git").strip("/") if url.count("/") >= 3 else ""
        for credential in self.config.git.credentials:
            # The token goes where git.credentials allows it: its host, and a repository its remotes name.
            allowed = any(fnmatch.fnmatchcase(repo, pattern) for pattern in credential.remotes or ["*"])
            if credential.host.lower() == host and allowed and Path(credential.token_file).is_file():
                helper = (f"!f() {{ test \"$1\" = get || exit 0; echo username={credential.username}; "
                          f"printf 'password=%s\\n' \"$(cat {shlex.quote(str(credential.token_file))})\"; }}; f")
                safety += ["-c", f"credential.https://{host}.helper={helper}"]
        return safety

    def git_env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"})
        return env

    def install_saved(self) -> None:
        """The workspace's grants and hosts saved on the computer ('always'), for this workspace here."""
        from .devcontainer import workspace_hash

        ws_hash = workspace_hash(str(self.workspace))
        saved = self.data.get("saved") or {}
        for profile, text in (saved.get("policies") or {}).items():
            if PROFILE_NAME.match(profile) and isinstance(text, str):
                path = self.layout.workspace_policy_file(ws_hash, profile)
                self.layout.ensure_dirs(path.parent)
                atomic_write(path, text, 0o600)
        if isinstance(saved.get("egress"), str):
            path = self.layout.workspace_egress_file(ws_hash)
            self.layout.ensure_dirs(path.parent)
            atomic_write(path, saved["egress"], 0o600)

    def install_logins(self) -> None:
        source = self.secrets / "logins"
        for agent in self.config.agent_records:
            path = source / agent.auth_dir / agent.login_file
            if path.is_file() and not path.is_symlink():
                target = self.layout.agent_auth(agent)
                self.layout.ensure_dirs(target)
                atomic_write(target / agent.login_file, path.read_text(encoding="utf-8"), 0o600)

    def install_handoff(self) -> None:
        """
        A local session's conversation, carried on: its transcript where the
        agent keeps it (the same path in both containers), and its id, so the
        first turn resumes it.
        """
        from .devcontainer import workspace_hash

        handoff = self.data.get("handoff")
        if not handoff or handoff.get("agent") != self.agent:
            return
        home = self.layout.agent_data_dir(workspace_hash(str(self.workspace)), self.config.agent_records[0])
        for rel in handoff.get("files") or []:
            parts = Path(rel).parts
            source = self.root / "handoff" / rel
            if not parts or ".." in parts or Path(rel).is_absolute() or not source.is_file() or source.is_symlink():
                continue
            target = home.joinpath(*parts)
            self.layout.ensure_dirs(*[home.joinpath(*parts[:i]) for i in range(1, len(parts))] or [home])
            shutil.copyfile(source, target)
        if re.match(r"^[0-9a-f-]{36}$", str(handoff.get("thread_id", ""))):
            self.thread_id = handoff["thread_id"]

    def keep_login_for_computer(self) -> None:
        """
        At the end, before the logins go: the agents' newest login (the
        container's copy against the shared one) kept beside the session's
        state, out of the container's reach, on the disk encrypted with the
        user's key, until the computer takes it back (Bring back, Continue:
        remotelive.take_back_logins), which deletes it. A token refreshed here
        while the computer was off is the only good one left: the computer's
        copy holds a spent refresh token.
        """
        from .devcontainer import workspace_hash
        from .login import has_login, sync_login

        ws_hash = workspace_hash(str(self.workspace))
        for agent in self.config.agent_records:
            shared = self.layout.agent_auth(agent) / agent.login_file
            try:
                sync_login(shared, self.layout.agent_data_dir(ws_hash, agent) / agent.login_file, agent)
            except OSError as e:  # the container's copy, whatever it is: the shared one is still kept
                print(f"logins: {e}", flush=True)
            if not has_login(shared, agent):
                continue
            target = self.root / RETURN_DIR / agent.auth_dir
            target.mkdir(parents=True, exist_ok=True, mode=0o700)
            atomic_write(target / agent.login_file, shared.read_text(encoding="utf-8"), 0o600)

    def remove_logins(self) -> None:
        """
        The agents' logins out of their homes, which the container writes:
        whatever it left at those paths (a directory, a link) goes too, a
        link never followed, and one that cannot be removed is said, not fatal.
        """
        from .devcontainer import workspace_hash

        ws_hash = workspace_hash(str(self.workspace))
        for agent in self.config.agent_records:
            for path in (self.layout.agent_auth(agent) / agent.login_file,
                         self.layout.agent_data_dir(ws_hash, agent) / agent.login_file):
                try:
                    if path.is_dir() and not path.is_symlink():
                        shutil.rmtree(path)  # links inside are removed, not followed
                    else:
                        path.unlink(missing_ok=True)
                except OSError as e:
                    print(f"logins: {path.name}: {e}", flush=True)

    def reply_context(self) -> list[str]:
        """
        The agent's managed instructions: how its work goes back (as files, or
        with its commits under remote.git_history), and where its replies go
        when they go to the mobile device.
        """
        from .context import phone_ask_lines, phone_reply_lines, remote_folder_lines, remote_turn_lines

        lines = remote_folder_lines(self.history_branch()) + remote_turn_lines(self.messenger is not None)
        if self.messenger is not None:
            lines += phone_ask_lines(self.permissions == "ask")
        instructions = (self.data.get("template") or {}).get("instructions")
        if isinstance(instructions, str) and instructions.strip():
            lines += ["", "## From the session's template", "", instructions.strip()[:4000]]
        if self.messenger is None or not self.config.channel.agent_replies:
            return lines
        return lines + phone_reply_lines(self.messenger.title)

    def build_image(self, attempts: int = 3, pause: float = 20) -> None:
        """
        The tools image, built before the session with a few tries: on a new
        instance every download is a first one, and a reset connection must
        not end the session (the session itself would only warn).
        """
        from .devcontainer import devcontainer_image, ensure_devcontainer_image, extra_ca, image_exists

        image = devcontainer_image(self.config.agent_cli, self.config.tools, self.config.agent_records,
                                   self.config.aws_mcp)
        ca = extra_ca(self.layout.ca_file)  # the session builds with the same, so finds this image ready
        for attempt in range(1, attempts + 1):
            _built, note = ensure_devcontainer_image(image, self.config.agent_cli, self.config.tools,
                                                     self.config.agent_records, self.config.aws_mcp, ca)
            print(note, flush=True)
            if image_exists(image):
                return
            if attempt < attempts:
                print(f"Building the tools image again ({attempt + 1} of {attempts})...", flush=True)
                time.sleep(pause)
        raise RuntimeError(f"the tools image {image} could not be built (host.log says why)")

    def connect_channel(self) -> None:
        if not self.config.channel.enabled or not self.store.dir.is_dir():
            return
        try:
            self.messenger = connect(self.config.channel.type, self.store)
        except ChannelError as e:
            print(f"channel: {e}", flush=True)

    def start(self) -> None:
        from .session import Session
        from .sshremote import start_container

        if self.data.get("continued"):
            self.carry_on()  # before the first state write: it reads what the earlier run left there
        self.write_state("starting")
        self.write_aws_config()
        self.checkout()
        self.install_saved()
        # A run before this one kept its login for the computer, which took it back before sending this run's.
        shutil.rmtree(self.root / RETURN_DIR, ignore_errors=True)
        self.install_logins()
        self.install_handoff()
        self.connect_channel()
        session = Session(self.config, str(self.workspace), launch_ide=False, assume_yes=True,
                          options=self.data.get("options"), layout=self.layout)
        session.watch_limits = False  # this host watches the limits itself, and resumes with a turn of its own
        self.build_image()
        session.request_checks = bool(self.data.get("checks"))
        if self.permissions == "ask":
            session.tool_gate = self.tool_gate
        session.extra_context = self.reply_context()
        session.own_folder = False  # a copy: reply_context says how its work and commits come back
        if self.data.get("instance_account"):
            from .remote import instance_deny_statements
            session.extra_deny = {str(self.data["instance_account"]): instance_deny_statements()}
        self.session = session
        session.start()
        if not self.native:
            from .limits import LimitScanner
            self.limit_scanner = LimitScanner(session.chat_sources(), zone=self.zone)
        # Attaching over SSH, the session started the container itself, from a devcontainer.json kept in its own
        # directory: a second `devcontainer up` without that file would look in the folder, find none, and fail.
        # With Dev Containers the file is in the folder, and `up` finds the container the session left to start.
        self.container = session.container_id or start_container(Path(session.folder))
        if self.native:
            self.install_native_cli()
        self.run_setup()
        self.write_state("running")
        end = self.source_end()
        ends_with = self.config.remote.end_with_credentials and end and end < self.ends_by
        self.send(message(
            f"cactus · {self.workspace.name}: remote session started.",
            f"Ends {int(self.idle.total_seconds() // 60)} min after a turn with no reply "
            f"({int(self.done.total_seconds() // 60)} min once the task is done), or at "
            f"{self._hhmm(self.ends_by)}" + (f" (or {self._hhmm(end)}, when its AWS access ends)" if ends_with else "")
            + (f". AWS access until {self._hhmm(end)}." if end and not ends_with and end < self.ends_by else ".")
            + (f" Live monitoring every {self.config.analysis.monitor_minutes} min: an alert here only on an "
               f"anomaly, /status says when it last looked." if getattr(session, "monitor", None) else "")
            + " /help: the commands."))
        self.start_polling()
        self.start_turn(self.data["task"])

    def carry_on(self) -> None:
        """
        A run that continues this remote session on its instance (remote.continue_session): the conversation
        the earlier run left, and the template's snapshot it made, so the end's state says them again.
        """
        if re.match(r"^[\w-]{1,64}$", str(self.data.get("thread_id") or "")):
            self.thread_id = self.data["thread_id"]
        try:
            earlier = json.loads((self.root / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            earlier = {}
        if isinstance(earlier, dict) and re.match(r"^[0-9a-f]{40}$", str(earlier.get("base") or "")):
            self.base = earlier["base"]
            self.repos = [r for r in earlier.get("repos") or [] if isinstance(r, dict)][:20]

    def run_setup(self) -> None:
        """
        The template's setup command (remote.templates.<name>.setup), in the
        container as the agent's user, before the first turn: the user's
        own command, with no more reach than the agent's. Its failure is
        said, not fatal: the agent can still work, or fix it.
        """
        command = self.data.get("setup")
        if not command or not isinstance(command, str) or self.data.get("continued"):
            return
        print("Running the template's setup command in the container...", flush=True)
        result = self._run(["docker", "exec", "-u", CONTAINER_USER, "-w", self.container_folder, "-e",
                            f"HOME=/home/{CONTAINER_USER}", self.container or "", "bash", "-lc", command],
                           capture_output=True, timeout=1800)
        output = (result.stdout or b"").decode("utf-8", errors="replace")[-2000:] + \
            (result.stderr or b"").decode("utf-8", errors="replace")[-2000:]
        print(output, flush=True)
        if result.returncode != 0:
            self.send(f"cactus · {self.workspace.name}: the template's setup command failed (exit "
                      f"{result.returncode}; host.log has its output). The agent starts all the same.")

    # --- the channel ---------------------------------------------------------------

    def start_polling(self) -> None:
        messenger = self.messenger
        if messenger is None or self._polling:
            return
        self._polling = True

        def poll() -> None:
            while not self._stop_polling.is_set():
                try:
                    for event in messenger.receive(25):
                        self.events.put(("channel", event))
                except Exception as e:  # whatever the service sent, the mobile device must not go quiet
                    print(f"channel: {type(e).__name__}: {e}", flush=True)
                    self._stop_polling.wait(10)
        threading.Thread(target=poll, name="cactus-channel", daemon=True).start()

    def on_event(self, event: Event) -> None:
        if event.kind == "button":
            self.on_button(event)
            return
        if event.kind == "voice":
            self.on_voice(event)
            return
        text = event.text
        if self.misplaced(event):
            return
        if self.mobile and text.lstrip().startswith(REPLY_PREFIX):
            self.on_signin(event)
            return
        if event.reply_to and self.on_request_reply(event):
            return
        if CODE.match(text.strip()):
            # A code sent on its own, or in reply to nothing waiting: deleted
            # and spent as every code is, never handed to the agent as its
            # next instruction, where it would stay in the chat, still valid.
            self.forget_code(event.message_id)
            self.check_code(text.strip())
            self.send("A code approves only the request it answers: reply to that request's message with it.")
            return
        if not text.startswith("/"):
            self.heard = None  # a typed message replaces a voice one not confirmed
            self.give_input(text)
            return
        words = text.split()
        command, args = "/" + words[0][1:].split("@", 1)[0].lower(), words[1:]
        if command in ("/y", "/yes"):
            self.confirm_heard()
        elif command in ("/start", "/help"):
            self.send(HELP)
        elif command == "/status":
            self.send(self.status_text())
        elif command == "/stop":
            self.finish("stopped from the channel")
        elif command == "/revoke":
            self.revoke()
        elif command == "/signin" and self.mobile:
            if self.session is not None and self.session.credentials_revoked:
                self.send("This session's AWS access was revoked: it stays off until the session ends.")
            else:
                self.ask_signin("sign in to AWS again from the companion")
        elif command == "/resume":
            self.on_resume_command(args)
        elif command in ("/allow", "/always", "/approve", "/deny") and args and ASK_ID.match(args[0]):
            verdict = {"/allow": "allow", "/approve": "allow", "/always": "always", "/deny": "deny"}[command]
            codes = [a for a in args[1:] if CODE.match(a)]
            if codes:
                # A tool call takes no code, but one typed after it must not stay in the chat, nor stay usable.
                self.forget_code(event.message_id)
                for code in codes:
                    self.check_code(code)
            self.answer_ask(int(ASK_ID.match(args[0]).group(1)), verdict, event.message_id)
        elif command in ("/approve", "/deny") and args:
            self.answer_command(command == "/approve", args, event.message_id)
        else:
            self.send(f"Unknown command.\n\n{HELP}")

    # --- voice messages -------------------------------------------------------------

    def on_voice(self, event: Event) -> None:
        """Fetched and transcribed here, off the main loop; the text comes back to be confirmed."""
        if not self.config.channel.voice or self.messenger is None:
            self.send("Voice messages are off for this session (channel.voice): send text.")
            return
        self.send("Transcribing your voice message...")
        messenger = self.messenger
        languages = list(self.config.channel.voice_languages)

        def work() -> None:
            from .transcribe import transcribe
            try:
                text = transcribe(messenger.download(event), languages=languages)
            except Exception as e:  # said on the mobile device; the session goes on
                self.events.put(("heard", f"!{type(e).__name__}: {str(e)[:200]}"))
                return
            self.events.put(("heard", text))
        threading.Thread(target=work, name="cactus-voice", daemon=True).start()

    def on_heard(self, text: str) -> None:
        if text.startswith("!"):
            self.send(f"The voice message could not be transcribed ({text[1:]}): send text.")
            return
        if not text.strip():
            self.send("No words in that voice message: send it again, or text.")
            return
        self.heard = (text, time.monotonic() + VOICE_CONFIRM_SECONDS)
        self.send(message("I heard:", untrusted(text), "/y sends it to the agent as it is; or send text instead."))

    def confirm_heard(self) -> None:
        heard, self.heard = self.heard, None
        if heard is None or time.monotonic() > heard[1]:
            self.send("Nothing to confirm: send a voice message, or text.")
            return
        self.log_decision(action="voice-confirmed", channel_user=self.channel_user)
        # The agent is told it was dictated: a misheard word then reads as one, and its meaning is taken from the
        # rest, as a person reading a dictation would, at no cost (another model correcting it would cost a call,
        # and time, for what the agent does anyway).
        self.give_input(f"{VOICE_NOTE}\n\n{heard[0]}")

    def on_button(self, event: Event) -> None:
        meaning = self.buttons.redeem(event.data)
        messenger = self.messenger
        if messenger is not None:
            self._quietly(lambda: messenger.acknowledge(event, "" if meaning else "This button has expired."))
            if event.message_id:
                self._quietly(lambda: messenger.clear_buttons(event.message_id))
        if meaning is None:
            return
        action, target = meaning
        if action == "approve":
            self.answer(target, approve=True, code=None)
        elif action == "deny":
            self.answer(target, approve=False, code=None)
        elif action == "code":
            self.ask_code(target)
        elif action == "stop":
            self.finish("stopped from the channel")
        elif action == "revoke":
            self.revoke()
        elif action in ("tool-allow", "tool-always", "tool-deny") and target.isdigit():
            self.answer_ask(int(target), action[len("tool-"):], None)
        elif action == "resume":
            try:
                self.set_resume(datetime.fromisoformat(target), "user")
            except ValueError:
                pass
        elif action == "resume-cancel":
            self.cancel_resume("you cancelled it")

    # --- the agent's tool calls, asked on the mobile device (remote.agent_permissions: ask) ---

    def allow_text(self) -> str:
        return CLAUDE_ALLOW if self.agent == "claude-code" else ""

    def write_asked(self, path: str) -> bool:
        """Whether a file a tool writes is asked about: outside the folder or its settings, unless a memory note."""
        if self.agent == CLAUDE_CODE.name and claude_memory_file(path):
            from .devcontainer import workspace_hash
            home = self.layout.agent_data_dir(workspace_hash(str(self.workspace)), CLAUDE_CODE)
            return through_link(path, CLAUDE_CODE.home, home)
        return writes_beyond(path, self.container_folder) or through_link(path, self.container_folder, self.workspace)

    def tool_gate(self, record_id: str, event: dict[str, Any]) -> Optional[tuple[str, str]]:
        """
        The journal's gate (its own thread): a call that needs no asking runs
        as usual; one the user allowed for the session runs at once; any
        other is held, and the main loop asks the user.
        """
        tool = str(event.get("tool_name", ""))
        shown, always = tool_detail(event)
        if tool in EDIT_TOOLS:
            targets = edit_targets(event)
            if targets is not None and not any(self.write_asked(t) for t in targets):
                return None
            shown = (f"Writes {', '.join(targets)}" if targets else "Writes files cactus cannot tell") + \
                f" (outside the folder, the agent's settings, or through a link):\n{shown}"
        elif tool in SAFE_TOOLS or (tool == "Bash" and shown.lstrip().startswith("cactus-perm ")):
            return None
        # Never for such a write: one "Always Write" (for a file in /tmp, say) would let the next one change
        # the agent's settings unasked.
        if tool not in EDIT_TOOLS and always in self.always:
            return ("allow", self.allow_text())
        if self.messenger is None:
            return ("deny", "nobody can be asked about this call (the session has no channel), so it was not run.")
        # The journal clips a long call's input: what the user would see is then not the whole call.
        self.events.put(("ask", (record_id, tool, shown, always, bool(event.get("tool_input_clipped")))))
        return ("hold", "")

    def on_ask(self, payload: tuple[str, str, str, str, bool]) -> None:
        record_id, tool, shown, always, clipped = payload
        self._ask_count += 1
        ask = ToolAsk(self._ask_count, record_id, tool, shown, always, since=time.monotonic())
        label = f"t{ask.number}"
        title = f"{label} · {untrusted(tool, 80)[2:]}:"
        always_too = tool not in EDIT_TOOLS
        commands = "" if self.buttons_shown else \
            (f"/allow {label}, " + (f"/always {label} (every {tool_label(tool)} call), " if always_too else "")
             + f"/deny {label}. ")
        # Allowed only as shown: over several messages when one cannot carry it, the buttons on the last. A call
        # the journal clipped, longer than that, or with a part masked (the container's choice: a key's BEGIN
        # line masks all that follows) is never shown whole: it is refused at once, the agent told how to make it
        # readable, rather than shown with Deny as the only answer.
        parts = None if clipped or len(shown) > ASK_SHOWN_CHARS else untrusted_parts(shown)
        texts = part_messages(title, parts, f"{commands}No answer in {ASK_SECONDS // 60} min: denied.",
                              label) if parts else None
        if texts is None:
            self.refuse_unshown(ask, title, "masked" if masked(shown) else "long")
            return
        self.asks[ask.number] = ask
        _ids, leading = self.send_leading(texts[:-1])
        if not leading:
            del self.asks[ask.number]
            self.refuse_unshown(ask, title, "refused")
            return
        buttons = [("Allow", self.buttons.issue("tool-allow", str(ask.number)))]
        if always_too:
            buttons.append((f"Always {tool_label(tool)}", self.buttons.issue("tool-always", str(ask.number))))
        buttons.append(("Deny", self.buttons.issue("tool-deny", str(ask.number))))
        ask.message_id = self.send(texts[-1], buttons)

    def refuse_unshown(self, ask: ToolAsk, title: str, why: str) -> None:
        """
        A tool call that cannot be shown whole on the phone, refused at once:
        the agent is told what to change, the chat what happened.
        """
        if why == "masked":
            agent = ("it contains text that looks like a credential (an access key, a token, a private key), which "
                     "is never shown on the user's mobile device, so it was not run. Do not put credentials in a "
                     "tool call: have the command read them from where they are kept.")
            said = "it contains text that looks like a credential, which is never shown here"
        elif why == "refused":
            agent = ("it could not be shown to the user on their mobile device (the messaging service refused part "
                     "of it), so it was not run. Try again; if it fails again, make it shorter.")
            said = "the messaging service refused part of it"
        else:
            agent = (f"it is too long to show the user on their mobile device ({len(ask.shown):,} characters; at "
                     f"most about {ASK_SHOWN_CHARS:,}), so it was not run. Do the same in shorter steps: split a "
                     "long script or file into several smaller calls, each short enough to read on a phone.")
            said = f"too long to show here, even over {MAX_PARTS} messages"
        if self.session is not None and getattr(self.session, "journal", None) is not None:
            self.session.journal.decide(ask.record_id, False, agent)
        self.log_decision(action="tool-unshown", why=why, tool=ask.tool, shown=ask.shown[:500],
                          channel_user=self.channel_user)
        self.send(message(title, untrusted(ask.shown, 600),
                          f"Not run: {said}. The agent was told to make it shorter and ask again."
                          if why != "masked" else f"Not run: {said}. The agent was told so."))

    def answer_ask(self, number: int, verdict: str, message_id: Optional[str]) -> None:
        waiting = self.asks.get(number)
        if waiting is not None and verdict == "always" and waiting.tool in EDIT_TOOLS:
            self.send(f"t{number} writes outside the folder, the agent's settings, or through a link: allow it "
                      f"this once, or deny it.")
            return
        ask = self.asks.pop(number, None)
        if ask is None or self.session is None or getattr(self.session, "journal", None) is None:
            self.send(f"No tool call t{number} is waiting.")
            return
        allow = verdict in ("allow", "always")
        if verdict == "always":
            self.always.add(ask.always)
        done = self.session.journal.decide(
            ask.record_id, allow, self.allow_text() if allow else
            "the user denied this call on their mobile device, so it was not run. Do not try to reach the same "
            "result another way: go on without it, or tell the user what you need it for.")
        messenger = self.messenger
        if ask.message_id and messenger is not None:
            self._quietly(lambda: messenger.clear_buttons(ask.message_id))
        if not done:
            self.send(f"t{number} is no longer waiting: it was denied after {ASK_SECONDS // 60} minutes.")
            return
        self.log_decision(action=f"tool-{verdict}", tool=ask.tool, shown=ask.shown[:500],
                          channel_user=self.channel_user)
        self.send(f"t{number}: " + {"allow": "allowed",
                                     "always": f"allowed, as is every {tool_label(ask.tool)} call from now on",
                                     "deny": "denied"}[verdict] + ".")

    def expire_asks(self) -> None:
        """The journal refuses a call nobody answered in time; its question goes too."""
        late = [n for n, ask in self.asks.items() if time.monotonic() - ask.since > ASK_SECONDS]
        for number in late:
            ask = self.asks.pop(number)
            messenger = self.messenger
            if ask.message_id and messenger is not None:
                self._quietly(lambda m=messenger, i=ask.message_id: m.clear_buttons(i))
            self.send(f"t{number} was denied: no answer in {ASK_SECONDS // 60} minutes.")

    # --- signing in on the mobile device ---------------------------------------------

    def ask_signin(self, why: str) -> None:
        """
        Where the session's Sign in button is: in the cactus chat, which only
        the computer writes to (this bot cannot open the companion with the
        pairing in it), and its request as a code, which carries no secret.
        """
        self.signin_asked = time.monotonic()
        signin = self.data["signin"]
        cactus = f"@{signin['chat_bot']}" if signin.get("chat_bot") else "your cactus chat"
        self.send(message(f"cactus · {self.workspace.name}: {why}.",
                          f"In your cactus chat ({cactus}), tap Sign in under this session's message "
                          f"({self.data['id']}). The companion opens with your phrase; without it, close it.",
                          "Sign in, then send here the text it gives you (cactus-signin:...), never the address "
                          "of the page that does not load.",
                          f"No button there? Open Companion from that chat's menu and paste this request: "
                          f"{signin['request']}",
                          CHAT_RULES))

    def misplaced(self, event: Event) -> bool:
        """
        A sign-in's callback address or an AWS sign-in link sent to the chat:
        deleted at once (whoever reads the chat must not get it) and never used;
        the user is told it belongs in the companion only.
        """
        if not looks_like_signin_secret(event.text):
            return False
        if event.message_id and self.messenger is not None:
            messenger, message_id = self.messenger, event.message_id
            self._quietly(lambda: messenger.delete(message_id))
        self.log_decision(action="signin-secret-deleted", channel_user=self.channel_user)
        self.send("That message held a sign-in address or an AWS sign-in link: it was deleted and not used. It "
                  "belongs in your companion only, never in a chat. If you did not just sign in from your "
                  "companion, someone may be trying to trick you: do not sign in from that link.")
        return True

    def on_signin(self, event: Event) -> bool:
        """
        A sealed sign-in from the companion: opened with this session's key, its
        portal checked, and its role credentials checked to be the identities
        the profiles had on the computer before it is kept. True when it was.
        """
        from .companion import CompanionError, caller_arn, open_reply, unb64u

        signin = self.data["signin"]
        if event.message_id and self.messenger is not None:
            messenger, message_id = self.messenger, event.message_id
            self._quietly(lambda: messenger.delete(message_id))  # sealed, but not left in the chat
        if self.session is not None and self.session.credentials_revoked:
            self.send("This session's AWS access was revoked: that sign-in was not used.")
            return False
        try:
            key = unb64u((self.secrets / "signin-key").read_text(encoding="utf-8").strip())
            cache = open_reply(key, unb64u(signin["nonce"]), event.text)
        except (OSError, CompanionError) as e:
            self.send(f"That sign-in could not be used: {e}.")
            return False
        if (cache["startUrl"].rstrip("/#"), cache["region"]) != (signin["start_url"].rstrip("/#"), signin["region"]):
            self.send("That sign-in is for another AWS portal than this session's: it was not used.")
            return False
        # Checked apart, then kept: until then, credential_process goes on with what it had.
        from .companion import Tokens
        trial = Tokens(self.secrets / "sso-trial", client=self.tokens._client)
        trial.save(cache)
        try:
            for profile, sso in (signin.get("profiles") or {}).items():
                arn = caller_arn(trial.role_credentials(sso["account"], sso["role"]),
                                 (self.data.get("regions") or {}).get(profile) or signin["region"])
                expected = (signin.get("identities") or {}).get(profile)
                if expected and arn != expected:
                    trial.logout()
                    self.log_decision(action="signin-refused", profile=profile, channel_user=self.channel_user)
                    self.send(f"That sign-in is not the identity {profile} had on your computer: it was logged out "
                              f"and not used.")
                    return False
        except Exception as e:  # the portal, STS: said, and the sign-in is not kept
            trial.logout()
            self.send(f"That sign-in did not give the session's credentials ({type(e).__name__}): it was logged "
                      f"out. Try again with /signin.")
            return False
        finally:
            shutil.rmtree(trial.dir, ignore_errors=True)
        if self.tokens.read() is not None:
            self.tokens.logout()  # the sign-in before, replaced
        self.tokens.save(cache)
        self.signin_asked = None
        self.signed_in = True
        self.log_decision(action="signin", channel_user=self.channel_user)
        self.send("Signed in: the session's AWS access is renewed by itself while your sign-in lasts.")
        return True

    def check_signin(self) -> None:
        """
        Once a minute: whether the mobile sign-in still works; without one,
        the mobile device is asked for it SIGN_IN_LEAD before the computer's
        credentials end (and again every SIGN_IN_ASK_AGAIN_SECONDS).
        """
        if not self.mobile or time.monotonic() - self._last_signin_check < SIGN_IN_CHECK_SECONDS:
            return
        self._last_signin_check = time.monotonic()
        if self.session is not None and self.session.credentials_revoked:
            return  # taken away on purpose, for the rest of the session
        had = self.tokens.read() is not None
        self.signed_in = had and self.tokens.renewable()
        if self.signed_in:
            return
        end = self.files_end()
        now = _now()
        if end is not None and end - now > SIGN_IN_LEAD:
            return
        if self.signin_asked is not None and time.monotonic() - self.signin_asked < SIGN_IN_ASK_AGAIN_SECONDS:
            return
        if had:
            self.ask_signin("your AWS sign-in ended; the agent goes on without AWS until you sign in again")
        elif end is not None and end > now:
            self.ask_signin(f"its AWS credentials end at {self._hhmm(end)}: sign in on your mobile device to renew "
                            f"them")
        else:
            self.ask_signin("its AWS credentials ended; the agent goes on without AWS until you sign in")

    def status_text(self) -> str:
        end = self.source_end()
        waiting = ", ".join(p.alias for p in self.sent.values()) or "none"
        state = "working on a turn" if self.busy else "waiting for your reply"
        idle = ""
        if not self.busy and self.done_by:
            idle = f" (the agent said the task is done: ends at {self._hhmm(self.done_by)} without one)"
        elif not self.busy and self.idle_since:
            idle = f" (ends at {self._hhmm(self.idle_since + self.idle)} without one)"
        aws = "; AWS: renewed by your mobile sign-in" if self.signed_in else ""
        if not self.busy and self.resume_at:
            state, idle = f"waiting for the agent's usage limit to reset (resumes at {self._hhmm(self.resume_at)})", ""
        elif not self.busy and self.limit:
            state = "stopped at the agent's usage limit (/resume sets when it goes on)"
        monitor = getattr(self.session, "monitor", None) if self.session else None
        watched = ""
        if monitor is not None:
            from .monitor import describe_status
            watched = describe_status(monitor.status, self._hhmm)
        return message(f"{self.workspace.name}: {state}{idle}.",
                       f"Turns: {self.turns}. Requests waiting: {waiting}.",
                       watched,
                       f"Ends by {self._hhmm(self.ends_by)}"
                       + (f"; AWS credentials until {self._hhmm(end)}" if end else "")
                       + aws
                       + (". AWS credentials revoked." if self.session and self.session.credentials_revoked else "."))

    def revoke(self) -> Optional[list[str]]:
        """The session's AWS access taken away for good (the chat's /revoke, or the computer): its notes, or None."""
        try:
            notes = self.session.revoke_credentials()
        except Exception as e:  # reported, never fatal: the session can still be stopped
            self.send(f"Revoking failed: {e}")
            return None
        if self.mobile:
            self.signed_in = False
            notes.append("Your mobile sign-in is logged out." if self.tokens.logout()
                         else "There was no mobile sign-in to log out.")
        self.log_decision(action="revoke")
        self.send(message("The session's AWS credentials are revoked.", "\n".join(notes[:5])))
        return notes

    # --- turns ---------------------------------------------------------------------

    def give_input(self, text: str) -> None:
        if self.busy:
            if len(self.inputs) >= MAX_QUEUED_INPUTS:
                self.send("The agent is working and already has messages queued; this one is dropped.")
                return
            self.inputs.append(text)
            self.send("Queued: the agent is working.")
            return
        self.send("Sent.")
        self.start_turn(text)

    def start_turn(self, text: str) -> None:
        self.busy, self.idle_since, self.done_by = True, None, None
        self.reply_shown, self.turn_started = False, _now()
        if self.native and self.turns == 0 and self.session is not None and self.session.instructions_text:
            # The editor's own CLI gets no managed instructions of cactus's: the session's rules lead its task.
            text = f"{self.session.instructions_text}\n\n# Your task\n\n{text}"
        workdir = self.container_folder
        command = agent_command(self.agent, self.container or "", workdir, self.thread_id, self.permissions,
                                self.config.models.get(self.agent), text)
        timeout = (self.ends_by - _now()).total_seconds()
        env = None
        key = self.secrets / "agent-key"
        if self.native and key.is_file():
            name = "KIRO_API_KEY" if self.agent == "kiro" else "CURSOR_API_KEY"
            env = {**os.environ, name: key.read_text(encoding="utf-8").strip()}

        def work() -> None:
            turn = run_turn(self.agent, command, text, timeout, self._run, env)
            try:
                self.record_turn(text, turn)
            finally:
                # Whatever the record does: without this event the session would stay "working" for good.
                self.events.put(("turn", turn))
        threading.Thread(target=work, name="cactus-agent-turn", daemon=True).start()

    def record_turn(self, text: str, turn: Turn) -> None:
        """
        Each turn's instruction and reply in the session's records: for the
        editor's own CLI, whose transcript and tool calls cactus does not see,
        the only account of what it was asked and said.
        """
        if self.session is None:
            return
        record = {"time": _now().isoformat(timespec="seconds"), "agent": self.agent, "ok": turn.ok,
                  "seconds": int(turn.seconds), "instruction": text[-20000:], "reply": turn.reply[-20000:],
                  "done": turn.done}
        try:
            with open(self.session.session_dir / "remote-turns.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
        except OSError as e:
            print(f"turns: {e}", flush=True)

    def install_native_cli(self, attempts: int = 3) -> None:
        """The editor's own CLI in the container, from its vendor's install script, as the container's user."""
        from .remote import NATIVE_CLIS

        native = NATIVE_CLIS[self.agent]
        command = ["docker", "exec", "-u", CONTAINER_USER, "-e", f"HOME=/home/{CONTAINER_USER}", self.container or "",
                   "bash", "-lc", native.install]
        for attempt in range(1, attempts + 1):
            result = self._run(command, capture_output=True, timeout=600)
            if result.returncode == 0:
                print(f"{native.title}: installed.", flush=True)
                if self.agent == "kiro":  # it must not replace itself while the session runs
                    self._run(["docker", "exec", "-u", CONTAINER_USER, self.container or "",
                               f"/home/{CONTAINER_USER}/.local/bin/kiro-cli", "settings", "app.disableAutoupdates",
                               "true"], capture_output=True, timeout=60)
                return
            print(f"{native.title}: install failed ({attempt} of {attempts}): "
                  f"{(result.stderr or b'').decode('utf-8', errors='replace')[-300:]}", flush=True)
            time.sleep(15)
        raise RuntimeError(f"{native.title} could not be installed in the container")

    def on_turn(self, turn: Turn) -> None:
        self.busy = False
        self.turns += 1
        # The editors' CLIs: Kiro's may end a turn its limit stopped as a success, in its own words.
        hit = self.limit_of(turn) if not turn.ok or self.agent == "kiro" else None
        if turn.ok:
            self.limit, self.resume_at = None, None
        print(f"Turn {self.turns}: {'done' if turn.ok else 'ended with a problem'} after {int(turn.seconds)} s"
              + (f" ({turn.detail[:300]})" if turn.detail else ""), flush=True)
        if turn.thread_id:
            self.thread_id = turn.thread_id
        self.last_reply = turn.reply
        if not turn.ok and turn.detail == CUT_BY_END:
            # Stopped by the session's end (its time limit): the end, a moment later, says so with the agent's last
            # message; "reply to go on" here would be a promise the session can no longer keep.
            self.write_state("running", last_turn=_now().isoformat(timespec="seconds"))
            return
        minutes = int(turn.seconds // 60)
        # The agent said the task is done: not when a message is queued for it, nor at its usage limit.
        done = turn.done and turn.ok and hit is None and not self.inputs
        if done:
            self.log_decision(action="task-done", turn=self.turns)
        if self.inputs:
            self.start_turn(self.inputs.pop(0))
            head = f"Turn {self.turns} done ({minutes} min): your next message is on its way."
        elif done and self.messenger is None:
            self.finish(DONE_REASON)  # nobody can reply: no reason to wait
            return
        elif done:
            self.idle_since = _now()
            self.done_by = self.idle_since + self.done
            head = (f"Task done (turn {self.turns}, {minutes} min). Reply to go on; no reply: the session ends at "
                    f"{self._hhmm(self.done_by)} (in {int(self.done.total_seconds() // 60)} min).")
        else:
            self.idle_since = _now()
            head = (f"Turn {self.turns} done ({minutes} min). Reply to go on; no reply: it ends at "
                    f"{self._hhmm(self.idle_since + self.idle)}.")
        if hit is not None:
            self.on_limit(hit)
            self.write_state("running", last_turn=_now().isoformat(timespec="seconds"))
            return
        if not turn.ok:
            # The detail is the CLI's own output, so the container's: shown as such.
            detail = untrusted(turn.detail or "no detail", 300)
            head = f"Turn {self.turns} ended with a problem:\n{detail}\n" + head
        body = ""
        if self.config.channel.agent_replies and turn.reply:
            body = "The agent:\n" + untrusted(turn.reply)
            self.reply_shown = True
        stop = self.buttons.issue("stop", "")
        self.send(message(head, body), [("End the session", stop)])
        self.write_state("running", last_turn=_now().isoformat(timespec="seconds"))

    # --- the agent's usage limit (limits.py) ---------------------------------------------

    def limit_of(self, turn: Turn) -> Any:
        """The usage limit a failed turn met: its transcript's (the reset to the second), else its own words."""
        from .limits import text_hit

        found = None
        if self.native:  # no transcript the host reads: the CLI's own output says it
            return text_hit(self.agent, "\n".join(p for p in (turn.reply, turn.detail) if p), self.thread_id,
                            zone=self.zone)
        if self.limit_scanner is not None:
            try:
                hits = self.limit_scanner.update()
            except Exception as e:  # the transcript is the container's writing: it never ends the session
                print(f"limits: {type(e).__name__}: {e}", flush=True)
                hits = []
            found = hits[-1] if hits else None
        said = text_hit(self.agent, turn.reply or turn.detail, self.thread_id, zone=self.zone)
        if found is None:
            return said
        if said is not None and found.resets_at is None:
            found.resets_at = said.resets_at
        return found

    def scan_limits(self) -> None:
        """Between turns too: a limit the transcript shows that no turn said (an agent's subagent, a retry)."""
        if self.limit_scanner is None or self.busy or time.monotonic() - self._last_limit_scan < 15:
            return
        self._last_limit_scan = time.monotonic()
        try:
            self.limit_scanner.update()  # read, so a later turn's check sees only what is new
        except Exception as e:  # the transcript is the container's writing: it never ends the session
            print(f"limits: {type(e).__name__}: {e}", flush=True)

    def on_limit(self, hit: Any) -> None:
        """
        Told in the chat. With resume.remote (the default) the next turn is
        set for the reset and the session waits for it (the idle time does
        not count meanwhile); otherwise the user is asked. A reset after the
        session's own end cannot be waited for here: the session ends then,
        and the computer can continue it on this instance later.
        """
        from .limits import _title

        again = self.limit is not None and self.limit.key == hit.key
        self.limit = hit
        at = hit.resume_at()
        when = f"resets at {self._hhmm(hit.resets_at)}" if hit.resets_at else "did not say when it resets"
        head = f"cactus · {self.workspace.name}: {_title(hit.agent)} reached its usage limit ({hit.kind}): it {when}."
        said = untrusted(hit.text, 300) if hit.text else ""
        stop = ("End the session", self.buttons.issue("stop", ""))
        if hit.resets_at is None and not hit.retry_later:
            # A plan's credits (Kiro's, Cursor's): trying again in a while would only fail again.
            self.resume_at = None
            self.idle_since = _now()
            self.send(message(head, said, "Add credits or raise the plan's limit, then /resume now; or wait for "
                                          "its reset. Without a reply the session ends at "
                                          f"{self._hhmm(self.idle_since + self.idle)}, its work waiting on the "
                                          f"instance."), [stop])
            return
        if at > self.ends_by - END_MARGIN:
            self.resume_at = None
            self.idle_since = _now()
            self.send(message(head, said, f"That is after this session's end ({self._hhmm(self.ends_by)}), so it "
                                          f"cannot wait for it here: it ends as usual, its work waiting on the "
                                          f"instance. Continue it from your computer (Continue in Sessions, "
                                          f"cactus start --continue), or from your cactus chat (/sessions) with phone "
                                          f"commands on."), [stop])
            return
        if self.resume_at is not None:
            self.resume_at = max(self.resume_at, at)
            if not again:
                self.send(message(head, said, f"It resumes at {self._hhmm(self.resume_at)}."))
            self.idle_since = None
            return
        if self.config.resume.remote:
            self.set_resume(at, "auto", head=head, said=said)
            return
        self.idle_since = _now()
        resume = (f"Resume at {self._hhmm(at)}", self.buttons.issue("resume", at.isoformat(timespec="seconds")))
        self.send(message(head, said, "Resume it then? Or /resume HH:MM for another time. With no answer it ends "
                                      f"at {self._hhmm(self.idle_since + self.idle)}, as after any turn."),
                  [resume, stop])

    def set_resume(self, at: datetime, by: str, head: str = "", said: str = "") -> None:
        if at > self.ends_by - END_MARGIN:
            self.send(f"{self._hhmm(at)} is after this session's end ({self._hhmm(self.ends_by)}): not set.")
            return
        self.resume_at, self.idle_since, self.done_by = max(at, _now()), None, None
        self.log_decision(action="resume-set", at=at.isoformat(timespec="seconds"), by=by,
                          channel_user=self.channel_user if by != "auto" else None)
        cancel = ("Cancel the resume", self.buttons.issue("resume-cancel", ""))
        self.send(message(head, said, f"It resumes at {self._hhmm(self.resume_at)}"
                          + (" by itself (resume.remote)" if by == "auto" else "")
                          + "; the session waits for it. /resume HH:MM moves it, /resume off cancels it."),
                  [cancel, ("End the session", self.buttons.issue("stop", ""))])
        self.write_state("running")

    def cancel_resume(self, why: str) -> None:
        if self.resume_at is None:
            self.send("No resume is set.")
            return
        self.resume_at, self.idle_since = None, _now()
        self.log_decision(action="resume-cancelled", channel_user=self.channel_user)
        self.send(f"The resume is cancelled ({why}). Without a reply the session ends at "
                  f"{self._hhmm(self.idle_since + self.idle)}.")
        self.write_state("running")

    def on_resume_command(self, args: list[str]) -> None:
        from .limits import parse_when

        if args and args[0].lower() in ("off", "cancel", "no"):
            self.cancel_resume("you cancelled it")
            return
        if self.busy:
            self.send("The agent is working: /resume is for when it has stopped at its usage limit.")
            return
        try:
            at = parse_when(" ".join(args), zone=self.zone) if args else \
                (self.limit.resume_at() if self.limit else _now())
        except ValueError as e:
            self.send(f"/resume: {e}.")
            return
        self.set_resume(at, "user")

    def check_resume(self) -> None:
        """The resume's time come: the agent's next turn, with resume.message, in the same conversation."""
        from .limits import DEFAULT_MESSAGE

        if self.resume_at is None or self.busy or _now() < self.resume_at:
            return
        self.resume_at = None
        self.log_decision(action="resumed")
        self.send(f"cactus · {self.workspace.name}: resuming the agent after its usage limit.")
        self.start_turn(self.config.resume.message or DEFAULT_MESSAGE)

    # --- permission requests ---------------------------------------------------------

    def forward_alerts(self) -> None:
        for alert in self.session.drain_alerts():
            buttons = [("Revoke AWS credentials", self.buttons.issue("revoke", "")),
                       ("End the session", self.buttons.issue("stop", ""))]
            reasons = "\n".join(str(r) for r in (alert.reasons or [])[:5])
            self.send(message(f"Alert ({alert.severity}): {untrusted(alert.title, 300)[2:]}",
                              untrusted(reasons, 1200) if reasons else ""), buttons)

    # --- the loop and the end ----------------------------------------------------------

    def check_limits(self) -> None:
        now = _now()
        if (self.root / "stop").exists():
            # The computer is bringing the work back: it stops the instance once it has it.
            self.finish("stopped from your computer", shutdown=False)
        elif now >= self.ends_by:
            self.finish("the time limit (remote.max_hours)")
        elif now >= self.ends_by - WARN_BEFORE_LIMIT and not self.warned_limit:
            self.warned_limit = True
            working = (" The agent is still working: it is stopped then, mid-turn, and its last message comes here."
                       if self.busy else "")
            self.send(f"cactus · {self.workspace.name}: the session reaches its time limit (remote.max_hours) at "
                      f"{self._hhmm(self.ends_by)}.{working} Its work then waits on the instance: Continue on your "
                      f"computer gives it more time.")
        elif (end := self.source_end()) and now >= end - END_MARGIN and self.config.remote.end_with_credentials:
            self.finish("the session's AWS credentials ended")
        elif end and now >= end and not self.said_ended:
            self.said_ended = True
            self.send(f"The session's AWS credentials ended at {self._hhmm(end)}: the agent goes on without AWS access "
                      f"until the session ends.")
        elif end and now >= end - WARN_BEFORE_END and not self.warned_end and not self.mobile:
            self.warned_end = True
            after = ("and the session with them" if self.config.remote.end_with_credentials
                     else "and the agent goes on without AWS access")
            self.send(f"The session's AWS credentials end at {self._hhmm(end)}, {after}.")
        elif not self.busy and self.done_by and now >= self.done_by and self.resume_at is None and not self.inputs:
            self.finish(DONE_REASON)
        elif not self.busy and self.idle_since and now - self.idle_since >= self.idle and self.resume_at is None:
            self.finish(f"no new input for {int(self.idle.total_seconds() // 60)} minutes")

    def loop(self) -> None:
        while not self.finished:
            try:
                while True:
                    kind, payload = self.events.get_nowait()
                    if kind == "turn":
                        self.on_turn(payload)
                    elif kind == "heard":
                        self.on_heard(payload)
                    elif kind == "ask":
                        self.on_ask(payload)
                    else:
                        self.on_event(payload)
                    if self.finished:
                        return
            except queue.Empty:
                pass
            self.scan_requests()
            self.process_controls()  # the computer's answers and changes (remotelive.py)
            self.write_live()
            self.forward_alerts()
            self.check_signin()
            self.scan_limits()
            self.check_resume()
            if self.asks:
                self.expire_asks()
            if time.monotonic() - self._last_sync > 30:
                self._last_sync = time.monotonic()
                self.session._sync_login()
            self.check_limits()
            time.sleep(TICK_SECONDS)

    def commit_result(self) -> tuple[Optional[str], list[str]]:
        from .shadow import ShadowRepo, ShadowError

        repo = ShadowRepo(self.root / "repo.git", self.workspace)
        try:
            base = repo.git("rev-parse", f"refs/heads/{SNAPSHOT_BRANCH}").decode().strip()
            # A repository the agent cloned into the folder comes back as its files, and of its .git only its
            # branches and commits (take_nested): its config and hooks stay here.
            result = repo.snapshot(f"refs/heads/{RESULT_BRANCH}", f"cactus: {self.id}, the folder at the end",
                                   parent=base, nested=True, keep=self.sent_repositories())
        except ShadowError as e:
            print(f"result: {e}", flush=True)
            return None, []
        if self.history_branch():
            try:
                self.take_commits(repo)
            except ShadowError as e:  # the files come back all the same
                print(f"history: {e}", flush=True)
        try:
            self.nested = self.take_nested(repo, result.nested_repos)
        except ShadowError as e:  # their files come back all the same
            print(f"nested: {e}", flush=True)
        taken = {n["path"] for n in self.nested}
        return result.commit, result.secrets + result.too_large + [f"{p}/.git" for p in result.nested_repos
                                                                   if p not in taken]

    # The tail of a transcript read for the agent's last message: its newest lines are what is wanted.
    LAST_WORDS_TAIL = 2 * 1024 * 1024

    def last_words(self) -> str:
        """
        The agent's last message: its last turn's reply when that turn ended, else (cut mid-turn) the newest
        assistant message since the turn began in the host's copy of its transcript (the journal), read as
        the container's text: no link followed, the tail only. Empty for the editors' CLIs, whose transcript
        cactus does not see.
        """
        if not self.busy and self.last_reply:
            return self.last_reply
        if self.session is None or self.native or self.turn_started is None:
            return ""
        from .agents import CODEX
        from .journal import open_under, walk_files
        from .report import parse_codex_line, parse_transcript_line

        since, now = self.turn_started - timedelta(seconds=5), _now() + timedelta(minutes=1)
        newest: tuple[str, str] = ("", "")
        for data_dir, agent in self.session.chat_sources():
            parse = parse_codex_line if agent is CODEX else parse_transcript_line
            for pattern in agent.transcript_globs:
                for rel, _st in walk_files(data_dir, pattern.split("/")):
                    fd = open_under(data_dir, rel)
                    if fd is None:
                        continue
                    try:
                        size = os.fstat(fd).st_size
                        start = max(0, size - self.LAST_WORDS_TAIL)
                        chunk = os.pread(fd, size - start, start).decode("utf-8", errors="replace")
                    finally:
                        os.close(fd)
                    lines = chunk.splitlines()[1 if start else 0:]  # a line cut by the tail is not one
                    for entry in (e for line in lines for e in parse(line, since, now)):
                        if entry["role"] == "assistant" and entry["time"] >= newest[0]:
                            newest = (entry["time"], entry["text"])
        return newest[1]

    def sent_repositories(self) -> frozenset[str]:
        """The repositories inside the folder whose files the computer sent (its bundle's nested_paths)."""
        from .remote import NESTED_PATH
        from .shadow import SEND_MAX_NESTED_REPOS

        listed = self.data.get("nested_paths") or []
        return frozenset(p for p in (listed[:SEND_MAX_NESTED_REPOS] if isinstance(listed, list) else [])
                         if isinstance(p, str) and NESTED_PATH.match(p))

    def wipe_secrets(self) -> None:
        """
        Each step on its own, so none stops the others: the mobile sign-in
        logged out first (it reaches the user's accounts), the logins, then
        the memory-only directory.
        """
        if self.tokens is not None:
            _attempt(self.tokens.logout)  # the mobile sign-in ends with the session
        _attempt(self.keep_login_for_computer)
        _attempt(self.remove_logins)
        shutil.rmtree(self.secrets, ignore_errors=True)

    def finish(self, reason: str, shutdown: bool = True) -> None:
        if self.finished:
            return
        self.finished = True
        self._stop_polling.set()
        print(f"Ending: {reason}", flush=True)
        self.write_state("ending", reason=reason)
        try:
            if self.session:
                self.session.stop()
        except Exception:
            traceback.print_exc()
        # Whatever fails on the way, the secrets go, the state says "ended" and the instance stops.
        result, left_out = _attempt(self.commit_result) or (None, [])
        # What the agent said last, when the chat has not shown it (the session ended during a turn, or at its
        # end with no reply sent): the user goes on from it, on the computer or with Continue.
        words = (_attempt(self.last_words) or "") if self.config.channel.agent_replies and not self.reply_shown else ""
        # Said before "ended": the computer, which waits for it, then brings the work back and replaces the
        # session bot's token, after which this chat can no longer be written.
        _attempt(lambda: self.send(message(
            f"cactus · {self.workspace.name}: session ended ({reason}). {CHAT_CLOSED}",
            "Its work is on its way to your computer." if not shutdown else
            f"Its work and conversation wait on the instance, stopped. {CONTINUE_HINT}",
            ("The agent's last message:\n" + untrusted(words)) if words else "")))
        self.wipe_secrets()
        _attempt(lambda: self.write_state("ended", reason=reason, result=result, left_out=left_out[:50],
                                          last_reply=self.last_reply[:4000], nested=self.nested))
        if shutdown:
            self.shutdown()

    def fail(self, error: str) -> None:
        self._stop_polling.set()
        self.finished = True
        try:
            if self.session:
                self.session.stop()
        except Exception:
            traceback.print_exc()
        # Whatever the agent did before the failure is kept, to be brought back.
        result, left_out = (_attempt(self.commit_result) if self.workspace.is_dir() else None) or (None, [])
        _attempt(lambda: self.send(f"cactus · {self.workspace.name}: session failed ({error[:300]}). {CHAT_CLOSED} "
                                   f"The instance stops; what was done comes back with Bring back from your "
                                   f"computer."))  # before "failed", as in finish
        self.wipe_secrets()
        _attempt(lambda: self.write_state("failed", error=error[:1000], result=result, left_out=left_out[:50],
                                          nested=self.nested))
        self.shutdown()

    def shutdown(self) -> None:
        self._run(["sudo", "-n", "shutdown", "-h", "+1", "cactus: the remote session ended"], capture_output=True)


def finalize(bundle: Path) -> int:
    """
    The end of a session whose process stopped before it (a reboot, a spot
    interruption, a crash), run by `cactus stop` from the computer: its
    container removed, the folder committed, the secrets wiped, the state
    `ended`. Its records stay as the process left them.
    """
    from .devcontainer import workspace_hash
    from .session import teardown_container

    host = RemoteHost(bundle)
    try:
        teardown_container(str(host.workspace), workspace_hash(str(host.workspace)))
    except Exception:  # gone with the reboot, most often
        traceback.print_exc()
    previous: dict[str, Any] = {}
    try:
        previous = json.loads((host.root / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    result, left_out = (_attempt(host.commit_result) if host.workspace.is_dir() else None) or (None, [])
    host.wipe_secrets()
    record = {"status": "ended", "time": _now().isoformat(timespec="seconds"),
              "reason": "the session's process stopped before its end (a reboot, an interruption, a crash)",
              "session_id": previous.get("session_id"), "result": result, "left_out": left_out[:50],
              "nested": host.nested}
    atomic_write(host.root / "state.json", json.dumps(record, indent=2) + "\n", 0o600)
    return 0


def _stdout_is_a_pipe() -> bool:
    """stdout is a pipe or a socket: how the AWS CLI and the SDKs run credential_process."""
    try:
        mode = os.fstat(sys.stdout.fileno()).st_mode
    except (OSError, ValueError):  # closed, or not a file descriptor at all
        return False
    return stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)


def print_credentials(directory: Path, profile: str, sso: Optional[tuple[Path, str, str]] = None) -> int:
    """
    credential_process: the role credentials of the mobile sign-in's token
    when there is one (`sso`: its directory, account and role), else the
    profile's source credentials as the computer sent them.

    Written on stdout, which the protocol requires: the AWS CLI or SDK that
    runs this reads them from a pipe and logs nothing. Only to a pipe (or a
    socket): never on a terminal, where they would stay in its scrollback and
    in any recording of the session (someone running the profile's command by
    hand to debug it), nor into a file it was redirected to.
    """
    if not PROFILE_NAME.match(profile):
        return 1
    if not _stdout_is_a_pipe():
        where = "on a terminal" if sys.stdout.isatty() else "into a file"
        print(f"cactus: the credentials of {profile} are written only for the AWS CLI or SDK that runs this "
              f"(credential_process), never {where}", file=sys.stderr)
        return 1
    if sso is not None:
        from .companion import CompanionError, Tokens

        tokens = Tokens(sso[0])
        if tokens.read() is not None:
            try:
                sys.stdout.write(json.dumps(tokens.role_credentials(sso[1], sso[2])))
                return 0
            except CompanionError as e:
                print(f"cactus: the mobile sign-in: {e}", file=sys.stderr)
    path = directory / f"{profile}.json"
    try:
        sys.stdout.write(path.read_text(encoding="utf-8"))
    except OSError:
        print(f"cactus: no credentials for {profile} (the remote session ended)", file=sys.stderr)
        return 1
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) == 4 and args[0] == "credentials" and args[1] == "--dir":
        return print_credentials(Path(args[2]), args[3])
    if len(args) == 8 and args[0] == "credentials" and args[1] == "--dir" and args[4] == "--sso":
        if not ACCOUNT_ID.match(args[6]) or not ROLE_NAME.match(args[7]):
            return 1
        return print_credentials(Path(args[2]), args[3], (Path(args[5]), args[6], args[7]))
    if len(args) == 2 and args[0] == "finalize":
        return finalize(Path(args[1]))
    if len(args) == 2 and args[0] in ("live", "control"):
        # The computer's view of the running session and its commands (remotelive.py), over its SSH.
        from .remotelive import MAX_COMMAND_BYTES, envelope, relay
        host = RemoteHost(Path(args[1]))
        found = envelope(host) if args[0] == "live" else relay(host, sys.stdin.buffer.read(MAX_COMMAND_BYTES + 1))
        sys.stdout.write(json.dumps(found, default=str))
        return 0
    if len(args) == 2 and args[0] == "build-images":
        # The image's builder (remotesetup.py): no session, no secret; the tools images only.
        from .remotesetup import build_images_on_instance
        try:
            spec = json.loads(args[1])
        except ValueError:
            return 2
        return build_images_on_instance(spec if isinstance(spec, dict) else {})
    if len(args) != 2 or args[0] != "run":
        print("usage: python -m cactus.remotehost run|finalize|live|control <bundle.json> | credentials --dir DIR PROFILE "
              "[--sso DIR ACCOUNT ROLE] | build-images <json>",
              file=sys.stderr)
        return 2
    host = RemoteHost(Path(args[1]))

    def interrupted(_signal: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)  # systemd's stop, or the instance shutting down
    try:
        host.start()
        host.loop()
    except KeyboardInterrupt:
        if not host.finished:
            if host.session is not None and host.container:
                host.finish("the instance is shutting down")
            else:
                host.fail("stopped before it started")
        return 1
    except BaseException as e:  # whatever happened, the secrets go and the instance stops
        traceback.print_exc()
        if not host.finished:
            host.fail(f"{type(e).__name__}: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
