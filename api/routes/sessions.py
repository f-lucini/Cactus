"""
Session management API routes.

The handlers are plain `def`: FastAPI runs them in a worker thread, so the
STS calls, Docker teardown and thread joins behind them never block the
event loop that serves the WebSocket and every other request.
"""

import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from typing import Any, Optional

from cactus.cli import analysis_overrides, budget_overrides, resolve_workspace, wants_no_aws
from cactus.config import (
    Config,
    apply_cli_policies,
    parse_permission_args,
    parse_role_arg,
    permission_roles,
    read_active_org,
)
from cactus import timeline
from cactus.session import SessionError, SessionMetadata, option_settings, options_needing_restart, start_options

from ..models import (
    SessionStatus,
    ContinueRemoteRequest,
    ErrorResponse,
    RevocationResult,
    PermissionRequestInfo,
    ReconfigureResult,
    PermissionResponseRequest,
    PolicyMeasure,
    RemoveRequest,
    RestartSessionRequest,
    SessionDetail,
    SessionSummary,
    SessionTimeline,
    StartSessionRequest,
    validate_session_id,
)
from ..session_manager import get_session_manager
from .reports import scan_in_progress, scan_status


router = APIRouter(prefix="/sessions", tags=["sessions"])


def _validate_session_id(session_id: str) -> str:
    """Validate session_id path parameter."""
    try:
        return validate_session_id(session_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get(
    "",
    response_model=list[SessionSummary],
    summary="List all sessions",
    description="Returns active sessions and recent historical sessions.",
)
def list_sessions() -> list[SessionSummary]:
    manager = get_session_manager()
    return manager.list_sessions()


@router.post(
    "",
    response_model=dict,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a new session",
    description="Starts a session asynchronously. Returns the session ID immediately.",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid request"},
        409: {"model": ErrorResponse, "description": "Session already running on workspace"},
    },
)
def start_session(request: StartSessionRequest) -> dict:
    return _start(request)


def _start(request: StartSessionRequest) -> dict:
    """The same steps as `cmd_start` in the CLI, with the same parsers."""
    manager = get_session_manager()
    try:
        workspace, config, options, config_path = session_config(request)
        if request.remote:
            from .remote import launch_job
            return launch_job(config, workspace, options, request.task or "", request.continue_session,
                              template=request.template, new_folder=bool(request.new_folder))
        if request.task or request.continue_session or request.template or request.new_folder:
            raise ValueError("task, continue_session, template and new_folder are for remote sessions")
        session_id = manager.start_session(
            workspace=str(workspace),
            config=config,
            launch_ide=request.launch_ide,
            config_path=config_path,
            options=options,
        )
        return {"session_id": session_id, "status": "starting", "options": options}
    except SessionError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


def session_config(request: StartSessionRequest) -> tuple[Path, Config, dict[str, Any], Optional[Path]]:
    """
    The workspace, the config, the start options and the config file of a
    start request: what `cmd_start` works out from its flags.

    Raises:
        ValueError: an option or the config is invalid.
    """
    if request.new_folder:
        if not request.remote:
            raise ValueError("new_folder is for remote sessions")
        from cactus.remote import RemoteError, new_folder_target
        try:
            workspace = new_folder_target(Config.load(config_path=Path(request.config_path) if request.config_path
                                                      else None), request.new_folder)
        except RemoteError as e:
            raise ValueError(str(e)) from e
    else:
        workspace = resolve_workspace(request.workspace, create=request.create_workspace, assume_yes=True)
    no_aws = wants_no_aws(request.permissions, bool(request.no_aws))
    # The organization chosen in Settings applies here exactly as it does to
    # `cactus start` without --org, so the UI and the terminal start the same session.
    org = read_active_org() if request.org is None else (request.org or None)
    profiles, permissions = parse_permission_args([] if no_aws else request.permissions)
    # -p PROFILE:ROLE, -r and -n, as the terminal takes them.
    roles = permission_roles([] if no_aws else request.permissions, every_own=bool(request.no_role))
    if len(set(request.roles)) > 1:
        raise ValueError(f"--role: {', '.join(request.roles)}: one role for every profile (PROFILE:ROLE for one)")
    role_name = parse_role_arg(request.roles[0]) if request.roles else None
    config_path = Path(request.config_path) if request.config_path else None
    config = Config.load(
        config_path=config_path,
        org=org,
        settings=session_settings(request),
        cli_overrides={
            # [] is a real override ("no AWS"); None means "leave the config alone".
            "profiles": [] if no_aws else (profiles or None),
            "roles": roles or None, "role_name": "" if request.roles and role_name is None else role_name,
            "region": request.region, "ask_access": request.ask_access,
            "escalation_guard": request.escalation_guard, "exfiltration_guard": request.exfiltration_guard,
            "egress": request.egress,
            "extensions": request.extensions or None, "tools": request.tools or None,
            "analysis": analysis_overrides(request.report_after, request.monitor_every), "agent": request.agent, "ide": request.ide,
            "attach": request.attach, "budget": budget_overrides(request.token_budget, request.aws_budget),
        },
    )
    if permissions or request.policy_files:
        config.policies = apply_cli_policies(config.policies, permissions, request.policy_files)
    keep_git_tokens(config, request)

    options = start_options(
        str(workspace), permissions=request.permissions, no_aws=no_aws or None,
        policy_files=request.policy_files, region=request.region,
        ask_access=request.ask_access, roles=request.roles, no_role=request.no_role or None,
        escalation_guard=request.escalation_guard, exfiltration_guard=request.exfiltration_guard,
        extensions=request.extensions, tools=request.tools,
        egress=request.egress, report_after=request.report_after, monitor_every=request.monitor_every,
        agent=request.agent, ide=request.ide, attach=request.attach, settings=request.settings,
        token_budget=request.token_budget, aws_budget=request.aws_budget,
        launch_ide=request.launch_ide, config_path=request.config_path,
        # "" is recorded as such, so Start again keeps "no organization".
        org=org if org or request.org is None else "",
    )
    options.update(recorded_settings(request))  # recorded too, so Start again keeps them
    if request.template or request.new_folder:
        options.update({"template": request.template, "new_folder": str(workspace) if request.new_folder else None})  # as cmd_start records it
    return workspace, config, options, config_path


@router.post(
    "/measure",
    response_model=list[PolicyMeasure],
    summary="Measure the session policy of a start",
    description="For the start form's options, how many of the session layer's 2,048 characters each profile "
                "would use, and what is left for the requests: worked out as a start does (named policies, inline "
                "file, the workspace's saved grants, the guards), with no credential issued. Reads only: "
                "sts:GetCallerIdentity per profile and the named policies from IAM, kept a few minutes.",
    responses={400: {"model": ErrorResponse, "description": "Invalid options"}},
)
def measure_start(request: StartSessionRequest) -> list[PolicyMeasure]:
    from cactus.policies import PolicyError
    from cactus.session import measure_layers

    if wants_no_aws(request.permissions, bool(request.no_aws)):
        return []
    try:
        workspace: Optional[Path] = resolve_workspace(request.workspace) if request.workspace else None
    except ValueError:
        workspace = None  # not there yet: no saved grants
    # The workspace only places the saved grants: a missing one is not this measure's error.
    probe = request.model_copy(update={"workspace": str(workspace or Path.home()), "create_workspace": False,
                                       "remote": False, "new_folder": None, "template": None, "task": None,
                                       "continue_session": None})
    try:
        _workspace, config, _options, _path = session_config(probe)
        found = measure_layers(config, str(workspace) if workspace else None,
                               guard_chosen=bool(request.escalation_guard))
    except (ValueError, PolicyError) as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    return [PolicyMeasure(**entry) for entry in found]


def session_settings(request: StartSessionRequest) -> list[str]:
    """The start's `--set` items: its own, then the ones the form's fields stand for (session.option_settings)."""
    return option_settings(request.model_dump())


def recorded_settings(request: StartSessionRequest) -> dict[str, Any]:
    """The form's fields that were given, as the record for Start again."""
    given: dict[str, Any] = {}
    for key in ("egress_allow", "egress_deny", "egress_undeny", "git_host_config", "git_push_branches"):
        if getattr(request, key):
            given[key] = list(getattr(request, key))
    if request.git_tokens:
        given["git_tokens"] = [t.model_dump(exclude_none=True) for t in request.git_tokens]
    for key in ("egress_packages", "git_identity", "git_credentials", "git_ssh_key", "git_ssh_key_file", "git_clone"):
        if getattr(request, key) is not None:
            given[key] = getattr(request, key)
    return given


def keep_git_tokens(config: Config, request: StartSessionRequest) -> None:
    """`git_credentials` (--git token=HOST): which of the config's tokens the session gets, its own always included."""
    if request.git_ssh_key and config.git.ssh_key is None:
        raise ValueError("git_ssh_key: the config sets no git.ssh_key (add it in Settings)")
    if request.git_credentials is not None:
        config.keep_git_tokens([*request.git_credentials, *(t.host for t in request.git_tokens)])


def restart_options(meta: SessionMetadata) -> dict[str, Any]:
    """What to start a session again with: the options recorded at its start."""
    return dict(meta.start_options or {})


@router.post(
    "/{session_id}/restart",
    response_model=dict,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a finished session again",
    description="Starts a new session on the same workspace with the options the given session was started "
                "with (its `start_options`). Returns the new session ID immediately.",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid options, or the workspace is gone"},
        404: {"model": ErrorResponse, "description": "Session not found"},
        409: {"model": ErrorResponse, "description": "Session already running on workspace"},
    },
)
def restart_session(session_id: str, request: Optional[RestartSessionRequest] = None) -> dict:
    session_id = _validate_session_id(session_id)
    meta = get_session_manager().get_metadata(session_id)
    if meta is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Session {session_id} not found")
    options = restart_options(meta)
    if not options.get("workspace"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Session {session_id} has no workspace recorded")
    options["create_workspace"] = bool(request and request.create_workspace)
    try:
        # Options of an older Cactus that this one no longer has (a role to assume) are left out.
        start_request = StartSessionRequest(**{k: v for k, v in options.items() if k in StartSessionRequest.model_fields})
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"recorded options are invalid: {e}") from e
    return {**_start(start_request), "restarted_from": session_id}


@router.post(
    "/{session_id}/reconfigure",
    response_model=ReconfigureResult,
    summary="Change a running session's AWS access, git and allowlist",
    description="The start form's options for a running session: its profiles, their credentials, session "
                "policies, ceiling and region, and the escalation, exfiltration and destructive guards apply at "
                "once (new credentials, the container left running); so do git's identity, tokens, SSH key, "
                "carried settings and push branches, and the allowlist's own lists (allow, deny, undeny, package "
                "registries). Any other option differing from the ones the session started with is refused: "
                "those apply only at a start. Copies of earlier scoped credentials keep the earlier permissions "
                "until they expire, which the warnings say. Claude Code is told what changed at its next step.",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid options, an option that needs a new start, or the "
                                                      "change could not be applied"},
        404: {"model": ErrorResponse, "description": "Session not running"},
    },
)
def reconfigure_session(session_id: str, request: StartSessionRequest) -> ReconfigureResult:
    session_id = _validate_session_id(session_id)
    manager = get_session_manager()
    meta = manager.get_metadata(session_id)
    detail = manager.get_session(session_id)
    if meta is None or detail is None or detail.status != SessionStatus.RUNNING:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Session {session_id} is not running in this Web UI (a terminal's session changes "
                                   f"only at its next start)")
    if request.remote or request.task or request.continue_session or request.template or request.new_folder:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="a running local session stays local")
    try:
        workspace, config, options, _config_path = session_config(request)
        if str(workspace) != meta.workspace_path:
            raise ValueError("the workspace of a running session cannot change")
        fixed = options_needing_restart(meta.start_options or {}, options)
        if fixed:
            raise ValueError(f"{', '.join(fixed)}: these apply only when a session starts. Stop the session and "
                             f"use Modify options and start for them")
        result = manager.reconfigure(session_id, config, options)
    except SessionError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Session {session_id} is not running in this Web UI (a terminal's session changes "
                                   f"only at its next start)")
    return result


@router.post(
    "/{session_id}/continue-remote",
    response_model=dict,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Carry a session on, on an EC2 instance",
    description="Stops the session if it runs, then starts a remote one with its options, which resumes the "
                "agent's conversation with `task` (remote.py).",
)
def continue_remote(session_id: str, request: ContinueRemoteRequest) -> dict:
    session_id = _validate_session_id(session_id)
    meta = get_session_manager().get_metadata(session_id)
    if meta is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Session {session_id} not found")
    options = restart_options(meta)
    if not options.get("workspace"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Session {session_id} has no workspace recorded")
    options.update({"remote": True, "task": request.task, "continue_session": session_id, "launch_ide": False})
    options.pop("remote_id", None)
    try:
        start_request = StartSessionRequest(**{k: v for k, v in options.items() if k in StartSessionRequest.model_fields})
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"recorded options are invalid: {e}") from e
    return {**_start(start_request), "continued_from": session_id}


class ResumeRequest(BaseModel):
    action: str = Field("schedule", pattern="^(schedule|now|cancel)$",
                        description="schedule (at `at`, or when the limit resets), now, or cancel")
    at: Optional[str] = Field(None, max_length=40, description="HH:MM, +2h, or an ISO date and time")
    message: str = Field("", max_length=4000, description="The agent's instruction (default: resume.message), in "
                                                          "its latest conversation")


@router.post(
    "/{session_id}/resume",
    summary="Resume a session's agent (limits.py) at a time, now, or cancel: after its usage limit, or with an "
            "instruction of the user's",
    description="Written for the session's own process, which applies it within seconds, whichever process runs "
                "it (this server or a terminal).",
)
def resume_session(session_id: str, request: ResumeRequest) -> dict[str, Any]:
    from datetime import datetime

    from cactus.limits import LimitHit, hhmm, load_state, parse_when, write_request

    session_id = _validate_session_id(session_id)
    session_dir = get_session_manager().layout.session_dir(session_id)
    if not (session_dir / "meta.json").is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Session {session_id} not found")
    try:
        if request.action == "cancel":
            write_request(session_dir, "cancel", by="web")
            return {"status": "cancelling"}
        if request.action == "now":
            write_request(session_dir, "now", by="web", message=request.message)
            return {"status": "resuming"}
        if request.message and not request.at:
            raise ValueError("an instruction is scheduled at a time (at)")
        if request.at:
            at = parse_when(request.at)
        else:
            limit = (load_state(session_dir) or {}).get("limit") or {}
            resets = datetime.fromisoformat(limit["resets_at"]) if limit.get("resets_at") else None
            at = LimitHit(agent=str(limit.get("agent", "")), resets_at=resets).resume_at()
        write_request(session_dir, "schedule", at, by="web", message=request.message)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    return {"status": "scheduled", "at": at.isoformat(timespec="seconds"), "local": hhmm(at)}


@router.get(
    "/{session_id}",
    response_model=SessionDetail,
    summary="Get session details",
    responses={
        404: {"model": ErrorResponse, "description": "Session not found"},
    },
)
def get_session(session_id: str) -> SessionDetail:
    session_id = _validate_session_id(session_id)
    manager = get_session_manager()
    detail = manager.get_session(session_id)

    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session {session_id} not found",
        )

    return detail


@router.get(
    "/{session_id}/timeline",
    response_model=SessionTimeline,
    summary="A session's timeline",
    description="The chat, the AWS calls (once the session is scanned), the permission requests and the "
                "refusals, on one time axis. Read from the files the host keeps; never calls AWS.",
    responses={
        404: {"model": ErrorResponse, "description": "Session not found"},
    },
)
def get_timeline(session_id: str) -> SessionTimeline:
    session_id = _validate_session_id(session_id)
    manager = get_session_manager()
    meta = manager.get_metadata(session_id)
    if meta is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Session {session_id} not found")
    detail = manager.get_session(session_id)
    pending = [request.model_dump() for request in detail.pending_permissions] if detail else []
    scan = scan_status(manager.layout.session_dir(session_id))
    return SessionTimeline(**timeline.build(manager.layout, meta, pending),
                           scanning=scan_in_progress(manager.layout.session_dir(session_id)),
                           scan_error=scan.error if scan and scan.status == "failed" else None)


@router.post(
    "/{session_id}/editor",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Open the editor again on a running session",
    description="For a window the user closed: the session's own process (this server or a terminal) opens it "
                "within seconds, on the same container. A session started with no editor has none to open.",
    responses={404: {"model": ErrorResponse, "description": "Session not found or not running"}},
)
def reopen_editor(session_id: str) -> dict[str, str]:
    from cactus.credentials import atomic_write

    session_id = _validate_session_id(session_id)
    manager = get_session_manager()
    detail = manager.get_session(session_id)
    if detail is None or detail.status != SessionStatus.RUNNING:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Session {session_id} not found or not running")
    atomic_write(manager.layout.editor_request_file(session_id), "", 0o600)
    return {"status": "opening"}


@router.delete(
    "/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Stop a session",
    responses={
        404: {"model": ErrorResponse, "description": "Session not found or not running"},
    },
)
def stop_session(session_id: str) -> None:
    session_id = _validate_session_id(session_id)
    manager = get_session_manager()

    if not manager.stop_session(session_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session {session_id} not found or not running",
        )


@router.post(
    "/{session_id}/hide",
    summary="Remove a finished session from the Recent list",
    description="Its workspace and permissions combination leaves the Recent list, with the earlier runs of it, "
                "until it runs again. By default nothing is deleted: their records, journals and reports stay in "
                "Analysis. `analysis` takes those runs out of Analysis too; `delete` deletes their records.",
    responses={
        400: {"model": ErrorResponse, "description": "The session is still running"},
        404: {"model": ErrorResponse, "description": "Session not in the list"},
    },
)
def hide_session(session_id: str, request: Optional[RemoveRequest] = None) -> dict[str, Any]:
    session_id = _validate_session_id(session_id)
    request = request or RemoveRequest()
    try:
        outcome = get_session_manager().hide_recent(session_id, analysis=request.analysis, delete=request.delete)
    except SessionError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    if outcome is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Session {session_id} not found")
    return outcome


@router.get(
    "/{session_id}/permissions",
    response_model=list[PermissionRequestInfo],
    summary="List pending permission requests",
    responses={
        404: {"model": ErrorResponse, "description": "Session not found"},
    },
)
def list_permissions(session_id: str) -> list[PermissionRequestInfo]:
    session_id = _validate_session_id(session_id)
    manager = get_session_manager()
    detail = manager.get_session(session_id)

    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session {session_id} not found",
        )

    return detail.pending_permissions


@router.post(
    "/{session_id}/permissions/{request_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Respond to a permission request",
    description="Approve, deny, or always-allow a permission request. "
                "Only one client can respond; others see a WebSocket event.",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid request or statements"},
        404: {"model": ErrorResponse, "description": "Session or request not found, or already answered"},
    },
)
def respond_to_permission(
    session_id: str,
    request_id: str,
    response: PermissionResponseRequest,
) -> None:
    session_id = _validate_session_id(session_id)
    request_id = _validate_session_id(request_id)  # Same format validation
    manager = get_session_manager()

    try:
        if not manager.respond_to_permission(
            session_id=session_id,
            request_id=request_id,
            action=response.action,
            edited_statements=response.edited_statements,
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Session {session_id} or request {request_id} not found",
            )
    except SessionError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        ) from e


# Grant ids are request ids (digits) or `saved-<profile>`; profiles may carry '.' and '@'.
GRANT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,80}$")


def _remove(session_id: str, grant_ids: Optional[list[str]]) -> RevocationResult:
    try:
        warnings = get_session_manager().remove_grants(session_id, grant_ids)
    except SessionError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    if warnings is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Session {session_id} is not running")
    return RevocationResult(warnings=warnings)


@router.delete(
    "/{session_id}/grants/{grant_id}",
    response_model=RevocationResult,
    summary="Take one granted permission back",
    description="Scopes new credentials without the grant's statements, rewrites the credential file and removes "
                "the grant from the workspace's saved ones if it was saved there. Credentials issued before cannot "
                "be revoked apart from the user's own session: a copy stays valid until it expires (at most 30 "
                "minutes), which the warnings say. The container keeps running.",
    responses={
        400: {"model": ErrorResponse, "description": "Unknown grant, or the change could not be applied"},
        404: {"model": ErrorResponse, "description": "Session not running"},
    },
)
def remove_grant(session_id: str, grant_id: str) -> RevocationResult:
    session_id = _validate_session_id(session_id)
    if not GRANT_ID_PATTERN.match(grant_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid grant id")
    return _remove(session_id, [grant_id])


@router.delete(
    "/{session_id}/grants",
    response_model=RevocationResult,
    summary="Take every granted permission back",
    description="The same as removing each grant, for all of them: the session is left with the policies it "
                "was started with.",
    responses={404: {"model": ErrorResponse, "description": "Session not running"}},
)
def remove_all_grants(session_id: str) -> RevocationResult:
    return _remove(_validate_session_id(session_id), None)


@router.post(
    "/{session_id}/revoke-credentials",
    response_model=RevocationResult,
    summary="Revoke the session's AWS credentials, keep the container",
    description="Stops renewal, deletes the credential files, refuses further permission requests and revokes "
                "every credential the session was issued. The container and the editor keep running.",
    responses={404: {"model": ErrorResponse, "description": "Session not running"}},
)
def revoke_credentials(session_id: str) -> RevocationResult:
    session_id = _validate_session_id(session_id)
    warnings = get_session_manager().revoke_credentials(session_id)
    if warnings is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Session {session_id} is not running")
    return RevocationResult(warnings=warnings)
