"""
Session management API routes.

The handlers are plain `def`: FastAPI runs them in a worker thread, so the
STS calls, Docker teardown and thread joins behind them never block the
event loop that serves the WebSocket and every other request.
"""

import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, status

from typing import Any, Optional

from cactus.cli import analysis_overrides, budget_overrides, resolve_workspace, wants_no_aws
from cactus.config import (
    Config,
    apply_cli_policies,
    parse_permission_args,
    read_active_org,
    session_roles,
    split_profile_prefix,
)
from cactus import timeline
from cactus.session import SessionError, SessionMetadata, option_settings, start_options

from ..models import (
    ContinueRemoteRequest,
    ErrorResponse,
    RevocationResult,
    PermissionRequestInfo,
    PermissionResponseRequest,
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
            return launch_job(config, workspace, options, request.task or "", request.continue_session)
        if request.task or request.continue_session:
            raise ValueError("task and continue_session are for remote sessions")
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
    workspace = resolve_workspace(request.workspace, create=request.create_workspace, assume_yes=True)
    no_aws = wants_no_aws(request.all_permissions, bool(request.no_aws))
    # The organization chosen in Settings applies here exactly as it does to
    # `cactus start` without --org, so the UI and the terminal start the same session.
    org = read_active_org() if request.org is None else (request.org or None)
    profiles, permissions = parse_permission_args([] if no_aws else request.all_permissions)
    role_name, roles, no_role = session_roles(request.roles, [] if no_aws else request.all_permissions,
                                              bool(request.no_role))
    config_path = Path(request.config_path) if request.config_path else None
    config = Config.load(
        config_path=config_path,
        org=org,
        settings=session_settings(request),
        cli_overrides={
            # [] is a real override ("no AWS"); None means "leave the config alone".
            "profiles": [] if no_aws else (profiles or None),
            "role_name": role_name, "roles": roles or None, "no_role": no_role,
            "region": request.region, "ask_access": request.ask_access,
            "escalation_guard": request.escalation_guard, "egress": request.egress,
            "extensions": request.extensions or None, "tools": request.tools or None,
            "analysis": analysis_overrides(request.report_after, request.monitor_every), "agent": request.agent, "ide": request.ide,
            "budget": budget_overrides(request.token_budget, request.aws_budget),
        },
    )
    if permissions or request.policy_files:
        config.policies = apply_cli_policies(config.policies, permissions, request.policy_files)
    keep_git_tokens(config, request)

    options = start_options(
        str(workspace), permissions=request.all_permissions, no_aws=no_aws or None,
        policy_files=request.policy_files,
        roles=request.roles, no_role=request.no_role or None, region=request.region,
        ask_access=request.ask_access,
        escalation_guard=request.escalation_guard, extensions=request.extensions, tools=request.tools,
        egress=request.egress, report_after=request.report_after, monitor_every=request.monitor_every,
        agent=request.agent, ide=request.ide, settings=request.settings,
        token_budget=request.token_budget, aws_budget=request.aws_budget,
        launch_ide=request.launch_ide, config_path=request.config_path,
        # "" is recorded as such, so Start again keeps "no organization".
        org=org if org or request.org is None else "",
    )
    options.update(recorded_settings(request))  # recorded too, so Start again keeps them
    return workspace, config, options, config_path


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
    for key in ("egress_packages", "git_identity", "git_credentials", "git_ssh_key", "git_clone"):
        if getattr(request, key) is not None:
            given[key] = getattr(request, key)
    return given


def keep_git_tokens(config: Config, request: StartSessionRequest) -> None:
    """`git_credentials` (--git token=HOST): which of the config's tokens the session gets, its own always included."""
    if request.git_ssh_key and config.git.ssh_key is None:
        raise ValueError("git_ssh_key: the config sets no git.ssh_key (add it in Settings)")
    if request.git_credentials is not None:
        config.keep_git_tokens([*request.git_credentials, *(t.host for t in request.git_tokens)])


def restart_options(meta: SessionMetadata) -> tuple[dict[str, Any], bool]:
    """
    What to start a session again with: the options recorded at its start,
    or - for a session older than the record - the profiles, managed policies
    and roles reconstructed from its metadata (inline files, region and the
    other flags cannot be recovered and fall back to the config).

    Returns:
        (options, reconstructed).
    """
    if meta.start_options and meta.start_options.get("workspace"):
        return with_profile_roles(dict(meta.start_options)), False
    permissions: list[str] = []
    for profile in meta.profiles:
        managed = (meta.session_policies.get(profile) or {}).get("managed") or []
        role_arn = meta.roles.get(profile)
        head = f"{profile}:{role_arn.rsplit('/', 1)[-1]}" if role_arn else profile
        permissions += [f"{head}={arn}" for arn in managed] or [head]
    return start_options(meta.workspace_path or "", permissions=permissions), True


def with_profile_roles(options: dict[str, Any]) -> dict[str, Any]:
    """
    A record from before `-p PROFILE:ROLE`: its `-r PROFILE=ROLE` entries,
    which -r no longer takes, become that profile's `:ROLE` in `permissions`.
    """
    roles = options.get("roles") or []
    named = dict(split_profile_prefix(r) for r in roles if split_profile_prefix(r)[0] is not None)
    if not named:
        return options
    def with_role(permission: str) -> str:
        head, sep, rest = permission.partition("=")
        role = named.get(head)
        return f"{head}:{role}{sep}{rest}" if role and ":" not in head and not permission.endswith("/n") else permission
    options["permissions"] = [with_role(p) for p in options.get("permissions") or []]
    options["roles"] = [r for r in roles if split_profile_prefix(r)[0] is None]
    if not options["roles"]:
        del options["roles"]
    return options


@router.post(
    "/{session_id}/restart",
    response_model=dict,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a finished session again",
    description="Starts a new session on the same workspace with the options the given session was started "
                "with (its `start_options`), or, for older sessions, with the profiles, policies and roles "
                "recorded in its metadata. Returns the new session ID immediately.",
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
    options, reconstructed = restart_options(meta)
    if not options.get("workspace"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Session {session_id} has no workspace recorded")
    options["create_workspace"] = bool(request and request.create_workspace)
    try:
        start_request = StartSessionRequest(**options)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"recorded options are invalid: {e}") from e
    return {**_start(start_request), "restarted_from": session_id, "reconstructed": reconstructed}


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
    options, _reconstructed = restart_options(meta)
    if not options.get("workspace"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Session {session_id} has no workspace recorded")
    options.update({"remote": True, "task": request.task, "continue_session": session_id, "launch_ide": False})
    options.pop("remote_id", None)
    try:
        start_request = StartSessionRequest(**{k: v for k, v in options.items() if k in StartSessionRequest.model_fields})
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"recorded options are invalid: {e}") from e
    return {**_start(start_request), "continued_from": session_id}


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
    description="Re-assumes the role without the grant's statements, rewrites the credential file, removes the "
                "grant from the workspace's saved ones if it was saved there, and revokes the credentials issued "
                "before (a Deny on the role for this session's older tokens). The container keeps running.",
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
