"""
Remote sessions from the Web UI (remote.py): the plan of a start (what it
would send, checked before anything leaves), the start itself, a local
session carried on remotely, bringing one back, Set up (the network, the
image and what else the user chooses to keep, made once: remotesetup.py)
and Clean up (what cactus keeps in the remote account, removed once no
session needs it).

Starting and bringing back take minutes (an instance boots, an image is
built), so each runs as a job in a thread of this server: the page polls
`GET /remote` for its lines, as a terminal would print them. A job's lines
are the same text `cactus start --remote` and `cactus stop` print.
"""

import json
import shutil
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from cactus.config import Config, Layout
from cactus.credentials import atomic_write
from cactus.remote import (
    OPEN_STATUSES,
    REMOTE_ID_PATTERN,
    STATUS_DESTROYED,
    STATUS_FAILED,
    STATUS_FETCHED,
    RemoteError,
    StillRunning,
    Leftover,
    apply_result,
    aws_session,
    clean_up,
    destroy,
    find_handoff,
    launch,
    leftovers,
    list_states,
    load_state,
    new_remote_id,
    plan,
    reap_launches,
    remote_agent,
    retrieve,
)

from ..models import (ReconfigureResult, RemoteAnswerRequest, RemoteLive, RemoveRequest, RevocationResult,
                      StartSessionRequest, ToolAnswerRequest)

router = APIRouter(prefix="/remote", tags=["remote"])

MAX_LINES = 300


@dataclass
class Job:
    """One long action on a remote session, and what it said so far."""

    action: str  # "start", "fetch" or "destroy"
    lines: list[str] = field(default_factory=list)
    running: bool = True
    error: Optional[str] = None
    result: Optional[dict[str, Any]] = None
    # A start's options, as the form sent them: a start that failed before its state was written can still be
    # edited and started again.
    options: Optional[dict[str, Any]] = None


_jobs: dict[str, Job] = {}
_lock = threading.Lock()


def _layout() -> Layout:
    return Layout()


def _run(remote_id: str, action: str, work: Callable[[Callable[[str], None]], Optional[dict[str, Any]]]) -> Job:
    with _lock:
        current = _jobs.get(remote_id)
        if current and current.running:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail=f"{remote_id} is already busy ({current.action})")
        job = _jobs[remote_id] = Job(action=action)

    def say(line: str) -> None:
        with _lock:
            job.lines = (job.lines + [line])[-MAX_LINES:]

    def target() -> None:
        try:
            job.result = work(say)
        except Exception as e:  # shown on the page: the job's end, whatever ended it
            job.error = str(e) or type(e).__name__
        finally:
            job.running = False
    threading.Thread(target=target, name=f"cactus-remote-{action}", daemon=True).start()
    return job


def launch_job(config: Config, workspace: Path, options: dict[str, Any], task: str,
               continue_session: Optional[str] = None, template: Optional[str] = None,
               new_folder: bool = False) -> dict[str, Any]:
    """The start of a remote session (routes/sessions.py), confirmed already on the page that showed the plan."""
    chosen = config.remote.template_named(template)  # ValueError for a name the settings lack
    if not task.strip() and not (chosen and chosen.task):
        raise ValueError("a remote session needs the agent's first instruction (task)")
    if new_folder and continue_session:
        raise ValueError("a new folder carries no local conversation on")
    layout = _layout()
    handoff = None
    if continue_session:
        try:
            # The start's own checks, its options' included (a policy named for a profile that takes none),
            # before the local session is stopped: refused after, there would be neither session.
            plan(config, layout, workspace, options=options)
        except RemoteError as e:
            raise ValueError(str(e)) from e
        except (ClientError, BotoCoreError) as e:  # a profile's login expired, say: as the terminal says it
            raise ValueError(f"AWS error: {e}") from e
        handoff = _carry_on(config, layout, workspace, continue_session)
    remote_id = new_remote_id()

    def work(say: Callable[[str], None]) -> dict[str, Any]:
        state = launch(config, layout, workspace, task.strip(), options, confirm_send=lambda _plan: True, say=say,
                       handoff=handoff, remote_id=remote_id, template=template, new_folder=new_folder)
        return {"instance_id": state.instance_id}

    job = _run(remote_id, "start", work)
    job.options = {**options, "remote": True, "task": task.strip() or None, "template": template}
    return {"remote_id": remote_id, "status": "launching", "options": options}


def _carry_on(config: Config, layout: Layout, workspace: Path, session_id: str) -> Any:
    """A local session to continue remotely: stopped if it runs, and its conversation found."""
    from cactus.devcontainer import workspace_hash
    from cactus.session import list_sessions, stop_workspace

    from ..session_manager import get_session_manager

    # The conversation carried on is the workspace's newest: only the workspace's latest session's.
    latest = next((m for m in list_sessions(layout, limit=100_000)
                   if m.workspace_path and Path(m.workspace_path).resolve() == workspace.resolve()), None)
    if latest is not None and latest.session_id != session_id:
        raise ValueError(f"{session_id} is not the latest session on this workspace ({latest.session_id} is): only "
                         f"the latest one's conversation can be carried on")
    manager = get_session_manager()
    if manager.get_session(session_id) is not None:
        manager.stop_session(session_id)
    if layout.active_file(workspace_hash(str(workspace))).exists() and not stop_workspace(str(workspace), layout):
        raise ValueError("the session running on this workspace did not stop")
    try:
        remote_agent(config)
    except RemoteError as e:
        raise ValueError(str(e)) from e
    handoff = find_handoff(layout, workspace_hash(str(workspace)), config.agent_records[0])
    if handoff is None:
        raise ValueError(f"no conversation of {config.agent_records[0].title} on this workspace to carry on (a "
                         f"session of the editor's own AI has none cactus can resume)")
    return handoff


@router.post("/plan", summary="What a remote start would do and send, before anything leaves")
def remote_plan(request: StartSessionRequest) -> dict[str, Any]:
    from .sessions import session_config

    from cactus.remote import apply_template

    try:
        workspace, config, _options, _path = session_config(request)
        chosen = apply_template(config, request.template)
        found = plan(config, _layout(), workspace, chosen, bool(request.new_folder), _options)
    except (ValueError, RemoteError) as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    except (ClientError, BotoCoreError) as e:  # a profile's login expired, say: as the terminal says it
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"AWS error: {e}") from e
    return {"lines": found.lines, "folder": found.folder, "git": found.git, "profiles": found.profiles,
            "workspace": str(workspace)}


class ContinueRequest(BaseModel):
    task: str = Field("", max_length=20000, description="The agent's instruction (default: carry on where it left off)")
    at: Optional[str] = Field(None, max_length=40, description="HH:MM, +2h or an ISO date and time: scheduled; "
                                                               "none: now")


@router.post("/{remote_id}/continue", summary="Carry a remote session on, on its stopped instance: now, or at a time")
def continue_remote(remote_id: str, request: ContinueRequest) -> dict[str, Any]:
    from cactus.limits import hhmm, parse_when
    from cactus.remote import continue_session
    from cactus.schedule import add_job, cancel_job

    layout = _layout()
    _checked(remote_id)
    if request.at and request.at.strip().lower() != "now":
        try:
            job = add_job(layout, remote_id, parse_when(request.at), request.task, by="web")
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
        return {"remote_id": remote_id, "status": "scheduled", "job": asdict(job), "local": hhmm(job.when)}
    cancel_job(layout, remote_id)  # it continues now: a time set before is moot
    config = Config.load()
    _run(remote_id, "continue", lambda say: asdict(continue_session(config, layout, remote_id, request.task,
                                                                    say=say)))
    return {"remote_id": remote_id, "status": "continuing"}


class ScheduleStartRequest(BaseModel):
    at: str = Field(..., min_length=1, max_length=40, description="HH:MM, +2h or an ISO date and time")
    start: StartSessionRequest = Field(..., description="The session, as the start form sends it")


@router.post("/schedule", summary="Start a new session, local or remote, at a time (the start panel's Schedule)")
def schedule_start(request: ScheduleStartRequest) -> dict[str, Any]:
    from cactus.limits import hhmm, parse_when
    from cactus.schedule import add_start_job

    from .sessions import session_config

    start = request.start
    try:
        at = parse_when(request.at)
        # The form's own checks now; they run again when it starts, on the settings of then.
        workspace, config, _options, _path = session_config(start)
        task = (start.task or "").strip()
        if start.remote:
            chosen = config.remote.template_named(start.template)
            if not task and not (chosen and chosen.task):
                raise ValueError("a remote session needs the agent's first instruction (task)")
            if start.continue_session:
                raise ValueError("a scheduled start carries no local conversation on")
        elif start.template or start.new_folder:
            raise ValueError("template and new_folder are for remote sessions")
        options = start.model_dump(exclude={"task"}, exclude_none=True)
        job = add_start_job(_layout(), at, "remote" if start.remote else "local", options,
                            start.new_folder or str(workspace), task, by="web")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    return {"status": "scheduled", "job": asdict(job), "local": hhmm(job.when)}


@router.get("/schedule", summary="What is scheduled (cactus start --continue --at, the Web UI, the phone)")
def list_schedule() -> dict[str, Any]:
    from cactus.schedule import load_jobs

    from ..schedule_runner import runner_status

    return {"jobs": [asdict(j) for j in load_jobs(_layout())], "runner": runner_status()}


@router.delete("/schedule/{job_id}", summary="Cancel a scheduled continuation or start")
def cancel_schedule(job_id: str) -> dict[str, Any]:
    from cactus.schedule import JOB_ID, cancel_job

    if not JOB_ID.match(job_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="not a job id")
    job = cancel_job(_layout(), job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such scheduled job")
    return asdict(job)


# What the instances are doing (running, stopped...), looked up at most once a minute each: the list is
# polled, and the buttons follow the instance's state.
LIVE_SECONDS = 60
UNKNOWN_SECONDS = 15
_live: dict[str, tuple[float, Optional[str]]] = {}


def _instance_state(state: Any) -> Optional[str]:
    """The instance's EC2 state, or None when it cannot be read (a login expired: the buttons still work)."""
    if state.status not in OPEN_STATUSES + (STATUS_FETCHED,) or not state.instance_id or not state.region:
        return None
    with _lock:
        cached = _live.get(state.id)
    # Unknown is asked again sooner: a login renewed in the meantime shows at the next poll or two.
    if cached and time.monotonic() - cached[0] < (LIVE_SECONDS if cached[1] else UNKNOWN_SECONDS):
        return cached[1]
    found: Optional[str] = None
    try:
        from botocore.config import Config as BotoConfig

        # The profile's credentials as the jobs (and the AWS CLI) resolve them, its CLI cache included: a plain
        # boto3 session saw an SSO profile as signed out once its sign-in token ended, while its cached role
        # credentials still worked, and a running instance showed as "on its instance", with Continue.
        client = aws_session(state.profile, state.region).client(
            "ec2", config=BotoConfig(connect_timeout=5, read_timeout=10, retries={"max_attempts": 1}))
        reservations = client.describe_instances(InstanceIds=[state.instance_id]).get("Reservations", [])
        found = reservations[0]["Instances"][0]["State"]["Name"] if reservations else "terminated"
    except Exception:  # botocore's errors, an expired login: unknown
        found = None
    with _lock:
        _live[state.id] = (time.monotonic(), found)
    return found


@router.get("", summary="The remote sessions of this computer, with what their jobs said")
def list_remote() -> list[dict[str, Any]]:
    try:
        reap_launches(_layout(), say=lambda _: None)  # a start that died (its server killed): failed, not launching
    except Exception:  # nosec B110: the list is shown whatever; Clean up and the next start try again
        pass
    hidden = set(_hidden(_layout()))
    states = list_states(_layout())
    known = {s.id for s in states}
    states = [s for s in states if s.id not in hidden]
    with _lock:
        jobs = {k: asdict(v) for k, v in _jobs.items()}
        running = {k for k, v in _jobs.items() if v.running}
        for k in running:
            _live.pop(k, None)  # a job changes the instance's state: looked up again once it is done
    from cactus.schedule import load_jobs

    scheduled = {j.target: asdict(j) for j in load_jobs(_layout()) if j.status == "scheduled"}
    rows = [{**asdict(s), "job": jobs.get(s.id), "scheduled": scheduled.get(s.id),
             "instance_state": None if s.id in running else _instance_state(s)} for s in states]
    # A start whose state is not written yet (it is still checking the folder); Set up's job is not a session.
    rows += [{"id": k, "status": "launching", "workspace": "", "job": j} for k, j in jobs.items()
             if k not in known and REMOTE_ID_PATTERN.match(k)]
    return rows


def _checked(remote_id: str) -> str:
    if not REMOTE_ID_PATTERN.match(remote_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="not a remote session id")
    try:
        load_state(_layout(), remote_id)
    except RemoteError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    return remote_id


class FetchRequest(BaseModel):
    stop_running: bool = Field(False, description="Stop the session if it is still running on the instance")


@router.post("/{remote_id}/fetch", summary="Bring the work and the records back (the folder is not touched yet)")
def fetch_remote(remote_id: str, request: FetchRequest) -> dict[str, Any]:
    layout = _layout()
    _checked(remote_id)

    def work(say: Callable[[str], None]) -> dict[str, Any]:
        try:
            found = retrieve(layout, remote_id, stop_running=request.stop_running, say=say)
        except StillRunning as e:
            return {"still_running": True, "message": str(e)}
        return asdict(found)

    _run(remote_id, "fetch", work)
    return {"remote_id": remote_id, "status": "fetching"}


@router.post("/{remote_id}/apply", summary="Apply the fetched result to the folder (or to a new folder next to it)")
def apply_remote(remote_id: str) -> dict[str, Any]:
    _checked(remote_id)
    with _lock:
        current = _jobs.get(remote_id)
        if current and current.running:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail=f"{remote_id} is busy ({current.action}): apply once it is done")
    try:
        outcome = apply_result(_layout(), remote_id)
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    folder = getattr(outcome, "folder", None)  # a session on a new folder: where it was made
    return {"written": outcome.written, "deleted": outcome.deleted, "conflicts": outcome.conflicts,
            "elsewhere": str(outcome.elsewhere) if outcome.elsewhere else None,
            "folder": str(folder) if folder else None, "notes": list(getattr(outcome, "notes", []))}


@router.post("/{remote_id}/destroy", summary="Terminate the instance (its spot request cancelled first)")
def destroy_remote(remote_id: str) -> dict[str, Any]:
    layout = _layout()
    _checked(remote_id)
    _run(remote_id, "destroy", lambda say: destroy(layout, remote_id, say=say) or {})
    return {"remote_id": remote_id, "status": "destroying"}


# --- a running remote session, as a local one is seen and changed (src/remotelive.py) -----------------------

# What the instance showed, kept a few seconds: several pages (or tabs) asking at once make one SSH exchange.
LIVE_CACHE_SECONDS = 8.0
_views: dict[str, tuple[float, RemoteLive]] = {}
# Keys of the start options that are git's: on the instance git keeps the start's files.
_GIT_OPTIONS = {"git_identity", "git_tokens", "git_credentials", "git_ssh_key", "git_ssh_key_file",
                "git_host_config", "git_push_branches"}
# Keys a remote start records beside its options (remote.launch): not options a change compares.
_REMOTE_KEYS = ("remote", "task", "template", "new_folder", "continue_session", "remote_id")


def _link(remote_id: str) -> Any:
    from cactus.remotelive import RemoteLink

    _checked(remote_id)
    with _lock:
        current = _jobs.get(remote_id)
        if current and current.running:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail=f"{remote_id} is busy ({current.action})")
    try:
        return RemoteLink(_layout(), remote_id)
    except RemoteError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    except (ClientError, BotoCoreError) as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"AWS error: {e}") from e


def _unreachable(e: Exception) -> HTTPException:
    detail = f"AWS error: {e}" if isinstance(e, (ClientError, BotoCoreError)) else str(e)
    return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=detail)


@router.get("/{remote_id}/live", response_model=RemoteLive, response_model_by_alias=False,
            summary="A running remote session as its instance shows it: requests, tool calls, grants, monitoring")
def remote_live(remote_id: str, fresh: bool = False) -> RemoteLive:
    from pydantic import ValidationError

    cached = _views.get(remote_id)
    if cached and not fresh and time.monotonic() - cached[0] < LIVE_CACHE_SECONDS:
        return cached[1]
    link = _link(remote_id)
    try:
        found = link.snapshot()
    except (RemoteError, ClientError, BotoCoreError) as e:
        raise _unreachable(e) from e
    found = {k: v for k, v in found.items() if k != "looked_at"}
    try:
        view = RemoteLive(**{"status": "starting", **found, "start_options": link.state.start_options,
                             "looked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
    except ValidationError as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"the instance's view could not be read: {e.error_count()} problem(s)") from e
    _views[remote_id] = (time.monotonic(), view)
    return view


def _command(remote_id: str, command: dict[str, Any]) -> dict[str, Any]:
    link = _link(remote_id)
    try:
        result = link.send(command)
    except (RemoteError, ClientError, BotoCoreError) as e:
        raise _unreachable(e) from e
    finally:
        _views.pop(remote_id, None)
    if not result.get("ok"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(result.get("error") or "refused"))
    return result


def _warnings(result: dict[str, Any]) -> list[str]:
    return [str(w) for w in result.get("warnings") or []][:50]


@router.post("/{remote_id}/permissions/{request_id}", status_code=status.HTTP_204_NO_CONTENT,
             summary="Answer a running remote session's permission request, on the version shown (its digest)")
def answer_remote_request(remote_id: str, request_id: str, answer: RemoteAnswerRequest) -> None:
    if not request_id.isdigit() or len(request_id) > 20:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="not a request id")
    _command(remote_id, {"action": "answer", "request": request_id, "digest": answer.digest,
                         "verdict": answer.action, "edited": answer.edited_statements})


@router.post("/{remote_id}/tool-calls/{number}", status_code=status.HTTP_204_NO_CONTENT,
             summary="Answer a running remote session's tool call (remote.agent_permissions: ask)")
def answer_remote_tool(remote_id: str, number: int, answer: ToolAnswerRequest) -> None:
    _command(remote_id, {"action": "tool", "number": number, "verdict": answer.verdict})


@router.delete("/{remote_id}/grants/{grant_id}", response_model=RevocationResult,
               summary="Take one permission granted in a running remote session back")
def remove_remote_grant(remote_id: str, grant_id: str) -> RevocationResult:
    from .sessions import GRANT_ID_PATTERN

    if not GRANT_ID_PATTERN.match(grant_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid grant id")
    return RevocationResult(warnings=_warnings(_command(remote_id, {"action": "remove_grants", "grants": [grant_id]})))


@router.delete("/{remote_id}/grants", response_model=RevocationResult,
               summary="Take every permission granted in a running remote session back")
def remove_remote_grants(remote_id: str) -> RevocationResult:
    return RevocationResult(warnings=_warnings(_command(remote_id, {"action": "remove_grants", "grants": None})))


@router.post("/{remote_id}/revoke-credentials", response_model=RevocationResult,
             summary="Revoke a running remote session's AWS credentials; its container keeps running")
def revoke_remote(remote_id: str) -> RevocationResult:
    return RevocationResult(warnings=_warnings(_command(remote_id, {"action": "revoke"})))


@router.post("/{remote_id}/reconfigure", response_model=ReconfigureResult,
             summary="Change a running remote session's AWS access and allowlist",
             description="As for a local session: the profiles, their credentials, session policies, ceiling and "
                         "region, the guards and the allowlist's lists apply at once on the instance (a new profile's "
                         "source credentials are made here and sent). Git keeps the start's files on the instance, "
                         "and any other option differing from the start's is refused.")
def reconfigure_remote_session(remote_id: str, request: StartSessionRequest) -> ReconfigureResult:
    from cactus.remotelive import reconfigure_remote
    from cactus.session import options_needing_restart

    from .sessions import session_config

    link = _link(remote_id)
    previous = dict(link.state.start_options or {})
    plain = request.model_copy(update={"remote": False, "task": None, "template": None, "new_folder": None,
                                       "continue_session": None})
    try:
        workspace, config, options, _config_path = session_config(plain)
        if str(workspace) != link.state.workspace:
            raise ValueError("the workspace of a running session cannot change")
        before = {k: v for k, v in previous.items() if k not in _REMOTE_KEYS}
        # No editor opens on the instance: whatever the form says about one changes nothing there.
        fixed = [k for k in options_needing_restart(before, options) if k != "launch_ide"]
        git = sorted(k for k in _GIT_OPTIONS if (before.get(k) or None) != (options.get(k) or None))
        git += sorted({item.split("=", 1)[0].rstrip("+") for item in
                       set(before.get("settings") or []) ^ set(options.get("settings") or [])
                       if item.startswith("git.")})
        if fixed:
            raise ValueError(f"{', '.join(fixed)}: these apply only when a session starts")
        if git:
            raise ValueError(f"{', '.join(git)}: git keeps the start's settings on the instance")
        record = {**options, **{k: previous[k] for k in _REMOTE_KEYS if k in previous}}
        result = reconfigure_remote(_layout(), remote_id, config, options, record=record, link=link)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    except (RemoteError, ClientError, BotoCoreError) as e:
        raise _unreachable(e) from e
    finally:
        _views.pop(remote_id, None)
    if not result.get("ok"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(result.get("error") or "refused"))
    return ReconfigureResult(warnings=_warnings(result), changed=bool(result.get("changed", True)),
                             denied=[str(d) for d in result.get("denied") or []])


# Remote sessions taken off the list, their directory kept: ids.
HIDDEN_FILE = "remote-hidden.json"
HIDDEN_MAX = 2000


def _hidden(layout: Layout) -> list[str]:
    try:
        entries = json.loads((layout.base / HIDDEN_FILE).read_text())
    except (OSError, ValueError):
        return []
    return [e for e in entries if isinstance(e, str)] if isinstance(entries, list) else []


@router.post("/{remote_id}/remove",
             summary="Take a terminated (or failed) remote session off the list; Analysis and its records optionally")
def remove_remote(remote_id: str, request: RemoveRequest) -> dict[str, Any]:
    from cactus.session import SessionError

    from ..session_manager import get_session_manager

    layout = _layout()
    state = load_state(layout, _checked(remote_id))
    with _lock:
        current = _jobs.get(remote_id)
        if current and current.running:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"{remote_id} is busy ({current.action})")
    if not (state.status == STATUS_DESTROYED or (state.status == STATUS_FAILED and not state.instance_id)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="its instance may still exist: terminate it first")
    deleted: list[str] = []
    if state.session_id and (request.analysis or request.delete):
        try:
            deleted = get_session_manager().remove_from_analysis([state.session_id], delete=request.delete)
        except SessionError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    directory = layout.remote_dir(remote_id)
    if request.delete and not directory.is_symlink():
        # Its state and logs; the work it brought back stays in the folder's shadow repository.
        shutil.rmtree(directory, ignore_errors=True)
        with _lock:
            _jobs.pop(remote_id, None)
    else:
        hidden = [i for i in _hidden(layout) if i != remote_id] + [remote_id]
        layout.ensure_dirs(layout.base)
        atomic_write(layout.base / HIDDEN_FILE, json.dumps(hidden[-HIDDEN_MAX:]), 0o600)
    return {"remote_id": remote_id, "sessions": [state.session_id] if state.session_id else [], "deleted": deleted}


def _remote_session() -> Any:
    """The remote profile's session (remote.profile and remote.region of the config)."""
    remote = Config.load().remote
    if not remote.enabled:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="set remote.profile first")
    try:
        return aws_session(remote.profile, remote.region)
    except RemoteError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


def _rows(items: list[Leftover]) -> list[dict[str, Any]]:
    return [asdict(item) for item in items]


@router.get("/leftovers", summary="What cactus keeps for remote sessions in the remote account, and what can go")
def list_leftovers() -> dict[str, Any]:
    session = _remote_session()
    try:
        found = leftovers(_layout(), session, Config.load().remote.profile or "")
    except Exception as e:  # botocore's errors: an expired login, a permission missing
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"AWS: {e}") from e
    return {"profile": Config.load().remote.profile, "region": session.region_name, "items": _rows(found)}


@router.post("/cleanup", summary="Remove what no remote session needs (never an instance with work not brought back)")
def cleanup() -> dict[str, Any]:
    session = _remote_session()
    with _lock:
        if any(job.running for job in _jobs.values()):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail="a remote session is busy: clean up once it is done")
    lines: list[str] = []
    try:
        kept = clean_up(_layout(), session, say=lines.append, profile=Config.load().remote.profile or "")
    except Exception as e:  # botocore's errors
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"AWS: {e}") from e
    return {"done": lines, "kept": _rows(kept)}


SETUP_JOB = "setup"


class SetupRequest(BaseModel):
    network: str = Field("config", description="config (remote.subnet as it is, the default), or public or private: "
                                               "a VPC of cactus's, whose subnet goes into the settings")
    keep_nat: bool = Field(False, description="Keep the private network's NAT gateway (billed by the hour)")
    keep_disk_key: bool = Field(False, description="Keep a disk key (about 1 USD a month)")
    image: bool = Field(False, description="Build an image with the tools preinstalled (its snapshot is billed)")
    companion: bool = Field(False, description="Host the companion's page (remote.mobile_signin): S3 and CloudFront")
    agents: list[str] = Field(default_factory=list, description="The tools images the image holds")
    tools: list[str] = Field(default_factory=list, description="The config's tools, for those images")
    template: Optional[str] = Field(None, description="Build the image for this template of remote.templates")


@router.get("/setup", summary="What Set up made already in the remote account, and what the settings preselect")
def describe_setup() -> dict[str, Any]:
    from cactus.remote import _region_of
    from cactus.remotesetup import describe

    config = Config.load()
    if not config.remote.enabled:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="set remote.profile first")
    with _lock:
        job = _jobs.get(SETUP_JOB)
        found = asdict(job) if job else None
    return {**describe(_layout(), config, _region_of(config.remote)), "job": found}


@router.post("/setup", summary="Set up the remote account: the network, the endpoint, and what the user chose to keep")
def run_setup(request: SetupRequest) -> dict[str, Any]:
    from cactus.remotesetup import Choice, SetupError, prepare

    config = Config.load()
    choice = Choice(network=request.network, keep_nat=request.keep_nat, keep_disk_key=request.keep_disk_key,
                    image=request.image, companion=request.companion, agents=list(request.agents),
                    tools=list(request.tools), template=request.template)
    try:
        choice.check()
    except SetupError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    with _lock:
        if any(job.running for job in _jobs.values()):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="a remote session is busy: set up once "
                                                                             "it is done")
    from cactus.config import DEFAULT_CONFIG_PATH

    # A network made here goes into the settings: remote.subnet and remote.public_subnet.
    _run(SETUP_JOB, "setup", lambda say: {"record": prepare(_layout(), config, choice, say,
                                                            config_path=DEFAULT_CONFIG_PATH)})
    return {"status": "setting up"}
