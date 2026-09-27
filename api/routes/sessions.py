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

from cactus.cli import resolve_workspace, wants_no_aws
from cactus.config import (
    GIT_IDENTITY_SET,
    Config,
    parse_egress,
    parse_git,
    apply_cli_policies,
    parse_permission_args,
    parse_role_args,
    read_active_org,
)
from cactus.session import SessionError, SessionMetadata, load_metadata, start_options

from ..models import (
    ErrorResponse,
    RevocationResult,
    PermissionRequestInfo,
    PermissionResponseRequest,
    RestartSessionRequest,
    SessionDetail,
    SessionSummary,
    StartSessionRequest,
    validate_session_id,
)
from ..session_manager import get_session_manager


router = APIRouter(prefix="/sessions", tags=["sessions"])


def _validate_session_id(session_id: str) -> str:
    """Validate session_id path parameter."""
    try:
        return validate_session_id(session_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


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
        workspace = resolve_workspace(request.workspace, create=request.create_workspace, assume_yes=True)
        no_aws = wants_no_aws(request.all_permissions, bool(request.no_aws))
        # The organization chosen in Settings applies here exactly as it does to
        # `cactus start` without --org, so the UI and the terminal start the same session.
        org = read_active_org() if request.org is None else (request.org or None)
        profiles, permissions = parse_permission_args([] if no_aws else request.all_permissions)
        role_name, roles = parse_role_args(request.roles)
        config_path = Path(request.config_path) if request.config_path else None
        config = Config.load(
            config_path=config_path,
            org=org,
            cli_overrides={
                # [] is a real override ("no AWS"); None means "leave the config alone".
                "profiles": [] if no_aws else (profiles or None),
                "role_name": role_name, "roles": roles or None,
                "region": request.region, "ask_access": request.ask_access,
                "escalation_guard": request.escalation_guard, "egress": request.egress,
                "extensions": request.extensions or None, "tools": request.tools or None,
                "analysis": _analysis_overrides(request), "agent": request.agent, "ide": request.ide,
            },
        )
        if permissions or request.policy_files:
            config.policies = apply_cli_policies(config.policies, permissions, request.policy_files)
        settings = apply_session_settings(config, request)

        options = start_options(
            str(workspace), permissions=request.all_permissions, no_aws=no_aws or None,
            policy_files=request.policy_files,
            roles=request.roles, region=request.region, ask_access=request.ask_access,
            escalation_guard=request.escalation_guard, extensions=request.extensions, tools=request.tools,
            egress=request.egress, report_after=request.report_after, monitor_every=request.monitor_every,
            agent=request.agent, ide=request.ide,
            launch_ide=request.launch_ide, config_path=request.config_path,
            # "" is recorded as such, so Start again keeps "no organization".
            org=org if org or request.org is None else "",
        )
        options.update(settings)  # recorded too, so Start again keeps them
        session_id = manager.start_session(
            workspace=str(workspace),
            config=config,
            launch_ide=request.launch_ide,
            config_path=config_path,
            options=options,
        )

        return {"session_id": session_id, "status": "starting", "options": options}

    except SessionError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e),
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


def _analysis_overrides(request: StartSessionRequest) -> Optional[dict[str, int]]:
    """`report_after` and `monitor_every` as the `analysis:` keys they set, like the CLI's flags."""
    given = {key: value for key, value in (("auto_minutes", request.report_after),
                                           ("monitor_minutes", request.monitor_every)) if value is not None}
    return given or None


def apply_session_settings(config: Config, request: StartSessionRequest) -> dict[str, Any]:
    """
    Lay the settings `cactus start` has no flag for (extra egress hosts, the
    git identity, which git tokens) over the loaded config.

    What the client typed goes through the config file's own parsers, so a
    value refused in the file is refused here with the same message. The
    host-side secrets are never taken from the request: `git_credentials`
    only picks among the config's tokens and `git_ssh_key` only drops the
    configured key.

    Returns:
        The settings given, as the record for Start again.
    """
    given: dict[str, Any] = {}
    for key in ("egress_allow", "egress_deny", "git_host_config"):
        if getattr(request, key):
            given[key] = list(getattr(request, key))
    for key in ("egress_packages", "git_identity", "git_credentials", "git_ssh_key"):
        if getattr(request, key) is not None:
            given[key] = getattr(request, key)

    if request.egress_allow or request.egress_deny or request.egress_packages is not None:
        egress = config.egress
        config.egress = parse_egress({
            "mode": egress.mode, "analysis": egress.analysis,
            "allow": egress.allow + request.egress_allow, "deny": egress.deny + request.egress_deny,
            "packages": egress.packages if request.egress_packages is None else request.egress_packages,
        })

    git = config.git
    if request.git_ssh_key and git.ssh_key is None:
        raise ValueError("git_ssh_key: the config sets no git.ssh_key (add it in Settings)")
    chosen = None if request.git_credentials is None else {h.lower() for h in request.git_credentials}
    if chosen is not None:
        unknown = sorted(chosen - set(git.hosts))
        if unknown:
            raise ValueError(f"git_credentials: the config has no token for {', '.join(unknown)} "
                             f"(git.credentials in Settings: {', '.join(git.hosts) or 'none'})")
    if request.git_identity is not None or request.git_host_config:
        identity = request.git_identity
        if identity is None:
            identity = {"name": git.name, "email": git.email} if git.identity == GIT_IDENTITY_SET else git.identity
        parsed = parse_git({"identity": identity, "host_config": git.host_config + request.git_host_config})
        parsed.credentials, parsed.ssh_key = git.credentials, git.ssh_key
        config.git = git = parsed
    if chosen is not None:
        # Which tokens the session gets, not which hosts it reaches: with the
        # allowlist a host left without its token stays reachable (public
        # clones, a browser), as when every token is chosen.
        kept = [h.split(":", 1)[0] for h in git.hosts if h not in chosen]
        config.egress.allow = list(dict.fromkeys(config.egress.allow + kept))
        git.credentials = [c for c in git.credentials if c.host in chosen]
    if request.git_ssh_key is False:
        git.ssh_key = None
    return given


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
        return dict(meta.start_options), False
    permissions: list[str] = []
    roles: list[str] = []
    for profile in meta.profiles:
        managed = (meta.session_policies.get(profile) or {}).get("managed") or []
        permissions += [f"{profile}={arn}" for arn in managed] or [profile]
        role_arn = meta.roles.get(profile)
        if role_arn:
            roles.append(f"{profile}={role_arn.rsplit('/', 1)[-1]}")
    return start_options(meta.workspace_path or "", permissions=permissions, roles=roles), True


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
    meta = load_metadata(get_session_manager().layout.session_dir(session_id))
    if meta is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Session {session_id} not found")
    options, reconstructed = restart_options(meta)
    if not options.get("workspace"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Session {session_id} has no workspace recorded")
    options["create_workspace"] = bool(request and request.create_workspace)
    try:
        start_request = StartSessionRequest(**options)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"recorded options are invalid: {e}")
    return {**_start(start_request), "restarted_from": session_id, "reconstructed": reconstructed}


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
        )


# Grant ids are request ids (digits) or `saved-<profile>`; profiles may carry '.' and '@'.
GRANT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,80}$")


def _remove(session_id: str, grant_ids: Optional[list[str]]) -> RevocationResult:
    try:
        warnings = get_session_manager().remove_grants(session_id, grant_ids)
    except SessionError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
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
