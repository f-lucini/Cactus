"""Pydantic models for API requests and responses."""

import re
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, Field, field_validator

from cactus.config import MAX_MANAGED_POLICIES


# Session ID format: alphanumeric with hyphens, max 64 chars
SESSION_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def validate_session_id(session_id: str) -> str:
    """Validate session_id format to prevent path traversal."""
    if not SESSION_ID_PATTERN.match(session_id):
        raise ValueError("Invalid session_id format")
    return session_id


def validate_workspace_path(workspace: str) -> str:
    """Validate workspace path is absolute (existence is checked by the route: `create_workspace`)."""
    path = Path(workspace.strip()).expanduser()
    if not path.is_absolute():
        raise ValueError("Workspace must be an absolute path")
    # Resolve to catch .. traversal
    try:
        resolved = path.resolve()
    except (OSError, ValueError):
        raise ValueError("Invalid workspace path") from None
    if resolved.exists() and not resolved.is_dir():
        raise ValueError("Workspace must be a directory")
    return str(resolved)


def _string_list(value: Any, what: str, max_items: int = 50) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{what} must be a list of strings")
    if len(value) > max_items:
        raise ValueError(f"{what}: at most {max_items} entries")
    return [v.strip() for v in value if v.strip()]


class SessionStatus(str, Enum):
    """Session lifecycle status."""
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    ERROR = "error"


class CredentialStatus(str, Enum):
    """Credential health status."""
    ACTIVE = "active"
    EXPIRING_SOON = "expiring_soon"  # < 10 minutes
    EXPIRED = "expired"
    ERROR = "error"


# --- Request Models ---

class GitToken(BaseModel):
    """A git token for one session, as an entry of git.credentials (checked by the config's parser)."""
    host: str
    token_file: Optional[str] = None
    username: Optional[str] = None
    remotes: Optional[list[str]] = None
    from_host: Optional[bool] = None  # the credential the host's own git has for `host`, instead of token_file


class StartSessionRequest(BaseModel):
    """
    Request to start a new session: the options of `cactus start`,
    spelled the same way so the CLI's own parsing and validation apply.
    """
    workspace: str = Field(..., description="Absolute path to the workspace directory")
    permissions: list[str] = Field(
        default_factory=list,
        description="-p PROFILE[:ROLE][=POLICY][/n[@SOURCE]]: host profiles (name or glob) to include, each with "
                    "an optional session policy (readonly, viewonly, orgreadonly, netadmin, dbadmin, sysadmin, unrestricted, poweruser, admin, a managed policy's name or "
                    "ARN, a saved policy's .json path) its own credentials are scoped down to, and optionally how "
                    "its credentials are made (:ROLE a cactus role, :none scoped); repeat a profile for several "
                    "policies",
    )
    policy_files: list[str] = Field(
        default_factory=list,
        description="--policy-file [PROFILE=]PATH: inline JSON policy file for the matching profiles (all without PROFILE=)",
    )
    # Recorded by sessions and schedules of every version, and replayed by Start again: a field left out
    # here would be dropped from the request and the session would start with other credentials.
    roles: list[str] = Field(
        default_factory=list, max_length=8,
        description="-r, --role ROLE: a cactus role for every profile (role_name); one profile's: PROFILE:ROLE in "
                    "permissions")
    no_role: Optional[bool] = Field(
        None, description="-n, --no-role (discouraged): every profile with a role_arn assumes it, with the session "
                          "policy; the others are scoped")
    region: Optional[str] = Field(None, description="--region")
    ask_access: Optional[bool] = Field(None, description="--ask-access: the agent's managed instructions and cactus-perm (default from config)")
    agent: Optional[Union[str, list[str]]] = Field(
        None, description="--agent claude-code|codex: the coding agent in the container, or a list of them for "
                          "several in one session (default from config)")
    ide: Optional[str] = Field(None, description="--ide vscode|cursor|kiro: the editor that opens on the container (default from config)")
    attach: Optional[str] = Field(None, description="--ide NAME,attach=ssh|dev-container: how the editor attaches (default from config)")
    escalation_guard: Optional[str] = Field(
        None, description="-g, --escalation-guard off|low|medium|high: denies added to this session's guard layer (default from config)",
    )
    exfiltration_guard: Optional[Literal["off", "org", "account"]] = Field(
        None, description="--egress exfiltration=off|org|account: denies against moving data out of the account "
                          "(org: out of the organization) through AWS (default from config: egress.exfiltration_guard, "
                          "else account with the allowlist)",
    )
    egress: Optional[str] = Field(
        None, description="--egress open|allowlist: outbound network access of the container (default from config)",
    )
    extensions: list[str] = Field(default_factory=list, description="--with ext=ID: extra VS Code extensions, added to the config's")
    tools: list[str] = Field(default_factory=list, description="--with tool=PACKAGE: extra Ubuntu packages in the tools image, added to the config's")
    # Strict here and below: `true` must not pass as 1 minute, nor "no" as false.
    report_after: Optional[int] = Field(
        None, strict=True, description="--scan after=MINUTES: the activity scan that many minutes after the "
                                       "session ends (0: off; default from analysis.auto_minutes)",
    )
    monitor_every: Optional[int] = Field(
        None, strict=True, description="--scan every=MINUTES: live monitoring of the session's AWS activity "
                                       "(0: off; default from analysis.monitor_minutes)",
    )
    token_budget: Optional[int] = Field(
        None, strict=True, description="--budget tokens=N: the agents' token budget for this session "
                                       "(0: none; default from budget.agent_tokens)",
    )
    aws_budget: Optional[float] = Field(
        None, description="--budget aws=USD: the estimated AWS spend budget for this session, with live "
                          "monitoring (0: none; default from budget.aws_usd)",
    )
    settings: list[str] = Field(
        default_factory=list,
        description="--set KEY=VALUE (or KEY+=VALUE, added to a list): keys of the config file for this session",
    )
    # The settings the form edits, each the `--set` it stands for
    # (routes/sessions.py), so the file's own parsers check them.
    egress_allow: list[str] = Field(default_factory=list, description="--egress allow=HOST (egress.allow): extra hosts for this session, added to the config's")
    egress_deny: list[str] = Field(default_factory=list, description="--egress deny=HOST (egress.deny): extra hosts never reachable in this session, added to the config's")
    egress_undeny: list[str] = Field(default_factory=list, description="--egress undeny=HOST (egress.undeny): built-in deny entries lifted in this session, added to the config's")
    egress_packages: Optional[bool] = Field(None, strict=True, description="--egress packages=BOOL (egress.packages) for this session (default from config)")
    git_identity: Optional[Union[str, dict[str, str]]] = Field(
        None, description="--git identity= (git.identity) for this session: host, none, or {name, email} (default from config)",
    )
    git_host_config: list[str] = Field(
        default_factory=list, description="--git host_config=KEY (git.host_config): extra keys of the host's git config, added to the config's",
    )
    git_tokens: list[GitToken] = Field(
        default_factory=list, description="git.credentials: tokens for this session, added to the config's (a file on "
                                          "this machine per host; the token itself is never sent)",
    )
    git_credentials: Optional[list[str]] = Field(
        None, description="--git token=HOST: the hosts of the config's git.credentials this session gets a token for "
                          "(the git_tokens are always kept); null: all of them, [] none",
    )
    git_ssh_key: Optional[bool] = Field(
        None, strict=True, description="--git ssh_key=false: the configured git.ssh_key is not copied into this session (default from config)",
    )
    git_ssh_key_file: Optional[str] = Field(
        None, max_length=4096, description="--git ssh_key=PATH: a private key file on this computer for this session's "
                                           "SSH remotes, in place of the config's (its path only: the key is read at start)",
    )
    git_clone: Optional[bool] = Field(
        None, strict=True, description="--git clone=BOOL (git.clone): the container works on a copy of the repository, "
                                       "never the workspace (default from config)",
    )
    git_push_branches: list[str] = Field(
        default_factory=list, description="--git push_branches=GLOB (git.push_branches): in clone mode, the branches the "
                                          "agent may have pushed back, instead of the config's",
    )
    # Optional: clients send null for "not set" (and the recorded start options
    # leave it out), which must mean false rather than a validation error.
    no_aws: Optional[bool] = Field(
        None, description="-p none: no AWS credentials in this session; nothing is scoped and ~/.aws "
                          "is not mounted. Cannot be combined with permissions",
    )
    launch_ide: bool = Field(True, description="Open the editor on the container (--ide none when false)")
    create_workspace: bool = Field(False, description="Create the workspace directory if missing (--yes)")
    config_path: Optional[str] = Field(None, description="--config: config file instead of the default")
    org: Optional[str] = Field(
        None, description="--org: organization settings file laid over the config. null: the one selected in "
                          "Settings; \"\": none, the main config alone",
    )
    remote: Optional[bool] = Field(
        None, description="--remote: run the session on an EC2 instance (remote:), with no editor; the agent "
                          "works on `task`")
    task: Optional[str] = Field(None, max_length=20000, description="--task: a remote session's first instruction")
    continue_session: Optional[str] = Field(
        None, description="A local session to carry on remotely: stopped if it runs, its conversation resumed "
                          "on the instance")
    template: Optional[str] = Field(None, max_length=32,
                                    description="--template: a template of remote.templates (remote sessions)")
    new_folder: Optional[str] = Field(
        None, max_length=4096, description="--new-folder: a new folder, made on this computer only when the work "
                                           "comes back: a name under remote.folders, or a path that does not exist "
                                           "yet; `workspace` is then ignored")

    @field_validator("workspace")
    @classmethod
    def validate_workspace(cls, v: str) -> str:
        return validate_workspace_path(v)

    @field_validator("new_folder")
    @classmethod
    def validate_new_folder(cls, v: Optional[str]) -> Optional[str]:
        """A bare name (under remote.folders), or an absolute path as `workspace` is: never the server's cwd."""
        if v is None or ("/" not in v and not v.startswith("~")):
            return v
        if v.startswith("~") and not v.startswith("~/"):
            raise ValueError("new_folder: a name, or an absolute path")
        return validate_workspace_path(v)

    @field_validator("permissions", "policy_files", "extensions", "tools", "settings", "egress_allow",
                     "egress_deny", "egress_undeny", "git_host_config", "git_credentials", "git_push_branches", mode="before")
    @classmethod
    def validate_lists(cls, v: Any, info) -> Any:
        return _string_list(v, info.field_name) if v is not None else v

    @field_validator("org")
    @classmethod
    def validate_org(cls, v: Optional[str]) -> Optional[str]:
        return None if v is None else v.strip()

    @field_validator("agent")
    @classmethod
    def validate_agent(cls, v: Optional[Union[str, list[str]]]) -> Optional[Union[str, list[str]]]:
        """One name, or several (a list, or names separated by commas); checked by the config's parser."""
        if v is None:
            return None
        names = [n.strip() for item in ([v] if isinstance(v, str) else v) for n in item.split(",") if n.strip()]
        if not names:
            return None
        return names[0] if len(names) == 1 else names

    @field_validator("region", "escalation_guard", "egress", "ide", "attach")
    @classmethod
    def validate_optional_text(cls, v: Optional[str]) -> Optional[str]:
        v = (v or "").strip()
        return v or None

    @field_validator("config_path")
    @classmethod
    def validate_config_path(cls, v: Optional[str]) -> Optional[str]:
        v = (v or "").strip()
        if not v:
            return None
        path = Path(v).expanduser()
        if not path.is_absolute():
            raise ValueError("config_path must be an absolute path")
        return str(path)



class PermissionResponseRequest(BaseModel):
    """Request to respond to a permission request."""
    action: str = Field(..., pattern="^(approve|deny|always)$", description="Response action")
    edited_statements: Optional[list[dict[str, Any]]] = Field(
        None, description="Modified statements (for approve/always with edits)"
    )
    
    @field_validator("edited_statements")
    @classmethod
    def validate_statements(cls, v: Optional[list[dict[str, Any]]]) -> Optional[list[dict[str, Any]]]:
        if v is None:
            return v
        # Limit number of statements
        if len(v) > 50:
            raise ValueError("Too many statements (max 50)")
        # Validate each statement has required IAM fields
        for stmt in v:
            if not isinstance(stmt, dict):
                raise ValueError("Each statement must be an object")
            # Must have Effect, Action, Resource at minimum
            if "Effect" not in stmt or stmt["Effect"] not in ("Allow", "Deny"):
                raise ValueError("Statement must have Effect of Allow or Deny")
            if "Action" not in stmt and "NotAction" not in stmt:
                raise ValueError("Statement must have Action or NotAction")
            if "Resource" not in stmt and "NotResource" not in stmt:
                raise ValueError("Statement must have Resource or NotResource")
        return v


class ConfigUpdateRequest(BaseModel):
    """
    The config file as a mapping (the YAML's top level), written whole.

    Validated like the file is (unknown keys refused, values checked by the
    core) before anything is written. Keys left out are removed from the
    file: their defaults apply.
    """
    data: dict[str, Any] = Field(..., description="Top-level mapping of cactus.yaml")


class ConfigFileRequest(BaseModel):
    """The config file as text, for the raw editor."""
    content: str = Field(..., max_length=256 * 1024)


class ConfigFileResponse(BaseModel):
    path: str
    exists: bool
    content: str


class PolicyFileRequest(BaseModel):
    """
    An inline policy typed or pasted in the UI, saved under ~/.cactus/policies
    so it can be passed as `--policy-file PATH` like any other file.
    """
    name: Optional[str] = Field(None, max_length=64, description="File name without extension; a hash of the content when omitted")
    content: str = Field(..., max_length=64 * 1024, description="The policy document as JSON text")

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: Optional[str]) -> Optional[str]:
        v = (v or "").strip()
        if not v:
            return None
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", v):
            raise ValueError("name must be letters, digits, '.', '_' or '-'")
        return v


class PolicyFileResponse(BaseModel):
    path: str
    statements: int


class SavedPolicy(BaseModel):
    """A policy saved under ~/.cactus/policies, offered as a session policy of its own."""
    name: str
    path: str
    statements: int
    chars: int = Field(..., description="Its size as a session layer (compact JSON), of the 2,048 characters")


class PathStat(BaseModel):
    """What the host has at a path (for the UI to ask before creating a workspace)."""
    path: str
    exists: bool
    is_dir: bool


# --- Response Models ---

class ProfileInfo(BaseModel):
    """Information about an AWS profile."""
    name: str
    account_id: Optional[str] = None
    region: Optional[str] = None
    # Whose credentials the session scopes down: the user's own session in that account (its ARN).
    caller_arn: Optional[str] = None
    # On a cactus role: the role assumed (its ARN); None for scoped credentials.
    role_arn: Optional[str] = None


class CredentialInfo(BaseModel):
    """Credential status (no secrets exposed)."""
    status: CredentialStatus
    expires_at: Optional[datetime] = None
    expires_in_seconds: Optional[int] = None
    error: Optional[str] = None


class SessionSummary(BaseModel):
    """Summary of a session for list views."""
    session_id: str
    workspace: Optional[str] = None
    status: SessionStatus
    profiles: list[str] = []
    accounts: list[str] = []
    # One `profile=Policy[+Policy][+inline]` per profile: what the session was
    # started with (grants approved later are not included); [] = no AWS access.
    permissions: list[str] = []
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    has_pending_permissions: bool = False
    # The coding agents (the first is the primary one) and the editor it ran with.
    agents: list[str] = []
    ide: Optional[str] = None
    attach: Optional[str] = None  # ssh or dev-container
    launch_ide: bool = True  # started with its editor (not --ide none)
    error: Optional[str] = None  # why the session failed to start or stop
    # profile -> IAM escalation actions its effective permissions allowed, for
    # the profiles whose escalation guard was raised to medium at start.
    guard_raised: dict[str, list[str]] = {}
    # A live session's resume (resume.json, src/limits.py): a usage limit's, or an instruction the user scheduled.
    resume: Optional[dict[str, Any]] = None
    # In Recent: the runs of its workspace + permissions it stands for (itself and the earlier ones listed no more).
    runs: int = 1


class RemoveRequest(BaseModel):
    """What a removal from a list takes with it: the list alone, Analysis too, or the records on disk."""
    analysis: bool = Field(False, description="Take the session (and the runs it stands for) out of Analysis too")
    delete: bool = Field(False, description="Delete their records from this computer: journal, report, logs")


class PermissionRequestInfo(BaseModel):
    """A pending request: an AWS permission, hosts for the egress allowlist ("network"), or a branch ("git-push")."""
    id: str
    type: str = "aws-policy"
    profile: str
    reason: str
    statements: list[dict[str, Any]]
    hosts: list[str] = []
    # type "git-push" (git clone mode): the branch, its commits and its diff (stat first).
    branch: str = ""
    commits: list[str] = []
    diff: str = ""
    expected_calls: list[str] = []
    warnings: list[str] = []
    # Permissions granted earlier that the agent gives back with this request.
    remove: list[dict[str, Any]] = []
    # IAM Access Analyzer: {"status": "off" | "running" | "done", "lines", "fixed_statements", "clean"}.
    analysis: dict[str, Any] = {}
    received_at: str


class GrantInfo(BaseModel):
    """A permission granted on top of the session's policies, which the user can take back."""
    id: str
    profile: str
    statements: list[dict[str, Any]]
    scope: str = Field(..., description='"session", or "workspace" when it is also saved for later sessions here')
    reason: str = ""
    granted_at: Optional[str] = None


class GivenBackInfo(BaseModel):
    """A grant the agent gave back on its own (`remove` with no statements), applied at once."""
    id: str
    profile: str
    statements: list[dict[str, Any]]
    scope: str = Field(..., description='"session", or "workspace": then it stays saved for later sessions')
    request_id: str
    reason: str = ""
    at: Optional[str] = None


class RevocationResult(BaseModel):
    """What removing permissions or revoking credentials did; warnings are never swallowed."""
    warnings: list[str] = []


class PolicyMeasure(BaseModel):
    """How much of the session layer one profile would use at a start (session.measure_layers)."""
    profile: str
    # On a role the named policies go by ARN: nothing of theirs to measure.
    role: bool = False
    used: Optional[int] = None
    # What is left for the requests approved in the session.
    room: Optional[int] = None
    # Statements saved for the workspace with "always", counted in `used`.
    grants: int = 0
    # The IAM escalation actions its policies allow, read from their statements: the guard is raised at start.
    escalates: list[str] = []
    # Scoped credentials: the guards' own layers before the session layer. On a role: the scoped layers the
    # guards' denies moved to, not fitting its inline policy (services that refuse scoped credentials refuse it).
    guard_layers: int = 0
    # Their characters, the opening Allow included (a guard's level changes them); on a role with no scoped
    # layers, what the guards' denies take of the inline policy.
    guard_used: int = 0
    # How many layers the guards may take: on scoped credentials their own (2, 1 when AWS Credential Daemon's
    # boundary takes one); on a role, the scoped layers its session may carry.
    guard_room: int = 2
    # The named policies (on a role, passed by ARN: at most max_named).
    named: int = 0
    max_named: int = MAX_MANAGED_POLICIES
    # Why the profile would not start as chosen (does not fit), or could not be read (signed out).
    error: Optional[str] = None


class RemoteRequestInfo(PermissionRequestInfo):
    """A request waiting in a running remote session (src/remotelive.py): answered on the version shown."""
    digest: str = Field(..., pattern=r"^[0-9a-f]{12}$", description="Its fingerprint, sent back with the answer")
    alias: str = ""  # what its chat calls it (r1, r2...)
    tier: str = "low"  # "low" or "high", as its chat shows it


class RemoteToolCall(BaseModel):
    """A tool call waiting for an answer in a running remote session (remote.agent_permissions: ask)."""
    number: int
    tool: str
    shown: str
    clipped: bool = False


class RemoteLive(BaseModel):
    """
    A running remote session as its instance shows it to this computer (live.json, src/remotelive.py): the
    instance's writing, partly the container's, validated here.
    """
    status: str
    busy: bool = False
    turns: int = 0
    ends_by: Optional[str] = None
    session_id: Optional[str] = None
    time: Optional[str] = None  # when the instance wrote it
    looked_at: str  # when this computer read it
    pending: list[RemoteRequestInfo] = []
    asks: list[RemoteToolCall] = []
    granted_permissions: list[GrantInfo] = Field([], alias="grants")
    given_back: list[GivenBackInfo] = []
    credentials_revoked: bool = False
    profiles: list[str] = []
    monitor: Optional[dict[str, Any]] = None
    budget: Optional[dict[str, Any]] = None
    # The options it runs with, as this computer keeps them: what "Change access" opens.
    start_options: Optional[dict[str, Any]] = None

    model_config = {"populate_by_name": True}


class RemoteAnswerRequest(PermissionResponseRequest):
    """
    An answer to a remote session's request, on the version that was shown. No "always": what it would save
    for the workspace stays on the instance.
    """
    action: str = Field(..., pattern="^(approve|deny)$", description="Response action")
    digest: str = Field(..., pattern=r"^[0-9a-f]{12}$", description="The fingerprint of the version shown")


class ToolAnswerRequest(BaseModel):
    """An answer to a remote session's tool call."""
    verdict: str = Field(..., pattern="^(allow|always|deny)$")


class ReconfigureResult(RevocationResult):
    """What changing a running session's AWS access did."""
    # False when the change left every profile's credentials as they were (the warnings say so).
    changed: bool = True
    # Pending requests of the profiles removed, answered as denied (they could no longer be answered).
    denied: list[str] = []


class SessionDetail(BaseModel):
    """Full session details."""
    session_id: str
    workspace: Optional[str] = None
    status: SessionStatus
    profiles: list[ProfileInfo] = []
    permissions: list[str] = []  # as in SessionSummary: profile=Policy per profile
    credentials: dict[str, CredentialInfo] = {}  # profile -> credential status
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    pending_permissions: list[PermissionRequestInfo] = []
    # Granted on top of the session's policies (saved for the workspace, or
    # approved in this session); empty for a finished session.
    granted_permissions: list[GrantInfo] = []
    # What the agent gave back on its own during the session (running sessions only).
    given_back: list[GivenBackInfo] = []
    # The user revoked the session's AWS credentials; the container keeps running.
    credentials_revoked: bool = False
    git_findings: list[str] = []
    agents: list[str] = []  # as in SessionSummary
    ide: Optional[str] = None
    attach: Optional[str] = None
    error: Optional[str] = None
    guard_raised: dict[str, list[str]] = {}  # as in SessionSummary
    # The `cactus start` options recorded at start (None for sessions older
    # than the record); what "start again" posts to /sessions/{id}/restart.
    start_options: Optional[dict[str, Any]] = None
    # The session's budget and what it has used (budget.json, src/budget.py);
    # None for a session without a budget.
    budget: Optional[dict[str, Any]] = None
    # Live monitoring while the session runs (src/monitor.py, Monitor.status): {every_minutes, checks, last_check,
    # reviewed, alerts, last_error}; None when it is off or the session has stopped.
    monitor: Optional[dict[str, Any]] = None
    # The agent's usage limit and its resume (resume.json, src/limits.py): {limit, at, by, status, detail};
    # None until a limit was reached.
    resume: Optional[dict[str, Any]] = None


class TimelineItem(BaseModel):
    """One point of a session's timeline (src/timeline.py); every text was written, directly or not, by the agent."""
    time: str
    lane: str  # chat | aws | requests | refused
    kind: str
    status: str  # ok | error | denied | approved | rejected | revoked | pending
    title: str
    detail: str = ""
    # The tool of a tool call (run or refused), for the timeline's tool filter; empty otherwise.
    tool: str = ""


class SessionTimeline(BaseModel):
    """The chat, the AWS calls, the permission requests and the refusals of a session, oldest first."""
    session_id: str
    start: str
    end: str
    running: bool
    # The session had AWS credentials: its AWS calls show once it is scanned.
    aws: bool = False
    # When the scan that stored the AWS calls ran; None when it has not run.
    cloudtrail_scanned_at: Optional[str] = None
    # A scan of the session is running now (Reports, or the timeline's own button).
    scanning: bool = False
    # Why the last scan failed, when it did: the AWS calls are missing for that reason.
    scan_error: Optional[str] = None
    items: list[TimelineItem] = []
    notes: list[str] = []


class RestartSessionRequest(BaseModel):
    """Start a finished session again with the options it was started with."""
    create_workspace: bool = Field(False, description="Create the workspace directory if it is gone (--yes)")


class ContinueRemoteRequest(BaseModel):
    """Carry a session on, on an EC2 instance: the agent resumes its conversation with this instruction."""
    task: str = Field(..., min_length=1, max_length=20000, description="The agent's next instruction")


class ScanStatus(BaseModel):
    """The last scan of a session (report-status.json): how it went, so a failure is never silent."""
    # queued, running, done, failed; stale: a run whose process is gone.
    status: str
    stage: Optional[str] = None  # what a running scan is doing, in words
    error: Optional[str] = None  # why it failed (an expired AWS sign-in, most often)
    analysis_error: Optional[str] = None  # the report was written, but the model's analysis failed
    finished_at: Optional[str] = None


class ReportSummary(BaseModel):
    """Summary of an available report."""
    session_id: str
    workspace: Optional[str] = None
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    profiles: list[str] = []
    agents: list[str] = []
    ide: Optional[str] = None
    has_report: bool = False
    report_generated_at: Optional[str] = None
    # The report's verdict (consistent, partially consistent, inconsistent, no aws activity,
    # analysis failed, not analysed), shown next to the session in the list.
    verdict: Optional[str] = None
    scan: Optional[ScanStatus] = None


class ReportContent(BaseModel):
    """Full report content."""
    session_id: str
    markdown: str
    evidence: Optional[dict[str, Any]] = None
    generated_at: Optional[str] = None


class ConfigResponse(BaseModel):
    """The effective configuration (file plus defaults), and the file itself."""
    profiles: list[str]
    region: Optional[str]
    ask_access: bool
    # The tools the agent may call (names or globs); None: every tool.
    allowed_tools: Optional[list[str]] = None
    # The coding agents (claude-code, codex; usually one), `agent` the first
    # of them, and the editor (vscode, cursor, kiro); `editor` is the text
    # editor for editing a permission request.
    agent: str = "claude-code"
    agents: list[str] = ["claude-code"]
    # Whether the file names the agents; if not, they follow the editor (none with Cursor and Kiro).
    agents_set: bool = False
    # The agents the file names (Claude Code when none): a session with no agent analyses on their CLI.
    config_agents: list[str] = ["claude-code"]
    ide: str = "vscode"
    attach: str = "ssh"
    agent_cli: bool
    # No MCP server, hook, plugin or extension added inside the session (agents.py).
    lock_installs: bool = False
    # AWS only through the AWS MCP Server (policies.MCP_ONLY_DENY).
    mcp_only: bool = False
    # The optional cactus role (role_name for every profile, roles per profile glob), the ceiling (one, or
    # per profile glob), and the destructive guard (off, on, own) and its tag.
    role_name: Optional[str] = None
    roles: dict[str, Any] = {}
    ceiling: Union[str, dict[str, Optional[str]], None] = None
    destructive_guard: str = "off"
    destructive_tag: Optional[str] = None
    # Guard levels of some profiles only (profile glob -> {escalation_guard, destructive_guard, exfiltration_guard}).
    profile_guards: dict[str, dict[str, str]] = {}
    editor: Optional[str]
    extensions: list[str]
    tools: list[str] = []
    # The user's own layer on the tools image: the name of ~/.cactus/dockerfiles/<name>.Dockerfile.
    dockerfile: Optional[str] = None
    # What cactus removes from Docker by itself (src/cleanup.py): {auto, images_days}.
    cleanup: dict[str, Any] = {}
    # Experimental tripwires (src/canaries.py): {container: {aws, network}, host: {cactus_files, user_files}}.
    canaries: dict[str, Any] = {}
    default_profile: Optional[str] = None
    debug_renewal_seconds: Optional[int]
    policies: dict[str, Any]
    analysis: dict[str, Any]
    escalation_guard: dict[str, Any]
    # The exfiltration guard's level as it applies (egress.exfiltration_guard, or the egress mode's default).
    exfiltration_guard: str = "off"
    # IAM Access Analyzer checks run before a permission request is approved.
    policy_validation: dict[str, Any] = {}
    # The organization's log archive account: Athena over the organizational
    # trail. Absent unless configured.
    logging_account: dict[str, Any] = {}
    # How the agent signs in: {mode: login|bedrock, agent_profile, region, model, host_login: share|separate}.
    auth: dict[str, Any] = {}
    # Git in the container: {identity: host|none|set, name, email, credentials: [{host, token_file, username, remotes}]}.
    git: dict[str, Any] = {}
    # Outbound network access: {mode: open|allowlist, allow, deny, undeny, packages, analysis, upstream,
    # upstream_credentials (the file's path, never its content), exfiltration_guard}.
    egress: dict[str, Any] = {}
    # budget: {agent_tokens, aws_usd, enforce}; assistant: the Web UI's help assistant.
    budget: dict[str, Any] = {}
    # remote: sessions on an EC2 instance (remote.py); channel: the mobile device (channel.py), with
    # `paired`, `authenticator` and `companion_paired` (whether `cactus setup channel` and `companion`
    # were run, never their secrets), and `qrencode` (installed: the companion's pairing needs it).
    remote: dict[str, Any] = {}
    channel: dict[str, Any] = {}
    # resume: what happens when an agent reaches its usage limit (src/limits.py): {local, remote, message, permissions}.
    resume: dict[str, Any] = {}
    # models: {agent: {model, effort}}, the model and effort each agent starts with.
    models: dict[str, Any] = {}
    # Folders besides the workspace the agent may read, mounted read-only (a remote session gets copies).
    read_only_folders: list[str] = []
    assistant: bool = True
    # The Claude model the assistant asks, and whether it reads Cactus's own source too.
    assistant_model: str = "haiku"
    assistant_code: bool = True
    # Ask GitHub for the latest release once a day (src/updates.py).
    update_check: bool = True
    # The organization whose file this is (None: the main config), the one
    # selected for sessions started without --org, and where such files live.
    org: Optional[str] = None
    active_org: Optional[str] = None
    orgs_dir: Optional[str] = None
    config_path: str
    config_exists: bool
    file_data: dict[str, Any] = {}  # the file's own mapping (what the user set), {} when absent
    defaults: dict[str, Any] = {}  # built-in defaults and allowed values, for editors


class DirEntry(BaseModel):
    name: str
    path: str
    type: str  # "dir" | "file"


class DirListing(BaseModel):
    path: str
    parent: Optional[str]
    entries: list[DirEntry]


class OrgSummary(BaseModel):
    """One organization settings file, for the settings window's switcher."""
    name: str
    path: str
    active: bool = False
    valid: bool = True
    error: Optional[str] = None
    profiles: list[str] = []
    analysis_auto: Optional[bool] = None
    events_backend: Optional[str] = Field(
        None, description='"athena" when the report queries the logging account, else "cloudtrail"')
    logging_profile: Optional[str] = None


class OrgListResponse(BaseModel):
    orgs_dir: str
    active: Optional[str] = None
    orgs: list[OrgSummary] = []


class OrgSelectRequest(BaseModel):
    """`name: null` forgets the selection and goes back to the base config alone."""
    name: Optional[str] = None


class NotificationsResponse(BaseModel):
    """What the analysis wants the user to look at; empty for clean sessions."""
    path: str
    unread: int = 0
    notifications: list[dict[str, Any]] = []


class NotificationsReadRequest(BaseModel):
    """`ids: null` marks every notification read."""
    ids: Optional[list[str]] = None


class HealthResponse(BaseModel):
    """Health check response."""
    status: str = "ok"
    version: str
    sessions_active: int = 0
    platform: str = Field("linux", description="sys.platform of the server: clients on another OS translate paths to it")
    # Raised whenever the API adds something the Web UI and the extension rely
    # on: a client newer than the server it talks to asks for a restart
    # instead of failing on a missing field.
    api_revision: int = 0
    authenticated: bool = Field(False, description="Whether this request carried the API token")
    # Where the extension reads the token: its own ~/.cactus, or with VS Code on
    # Windows and the server in WSL this path inside `wsl_distro`.
    token_file: str = ""
    wsl_distro: Optional[str] = None
    proof: Optional[str] = Field(None, description="HMAC of the challenge under the API token (auth.server_proof)")
    # With VS Code on Windows and the server in WSL the two clocks can differ by
    # more than a login code allows (WSL's falls behind after a sleep).
    time: Optional[float] = Field(None, description="The server's clock, in seconds: a client mints login codes on it")


class UiAddress(BaseModel):
    """Where the Web UI answers this time."""
    url: str
    pid: int = Field(0, description="The server's process, for a launcher that lost its pid file (cactus-ui)")


class LoginExchangeRequest(BaseModel):
    """A one-time login code from the page's address."""
    code: str = Field(..., max_length=200)


class LoginExchangeResponse(BaseModel):
    token: str


class ErrorResponse(BaseModel):
    """Error response."""
    error: str
    detail: Optional[str] = None


# --- WebSocket Event Models ---

class WSEventType(str, Enum):
    """WebSocket event types."""
    SESSION_STARTED = "session_started"
    SESSION_STOPPED = "session_stopped"
    SESSION_ERROR = "session_error"
    PERMISSION_REQUEST = "permission_request"
    PERMISSION_RESPONDED = "permission_responded"
    PERMISSION_ANALYSIS = "permission_analysis"
    CREDENTIALS_RENEWED = "credentials_renewed"
    CREDENTIALS_EXPIRING = "credentials_expiring"
    PERMISSIONS_REMOVED = "permissions_removed"
    CREDENTIALS_REVOKED = "credentials_revoked"
    # The user changed a running session's AWS access (Session.reconfigure).
    SESSION_RECONFIGURED = "session_reconfigured"
    SSO_EXPIRING = "sso_expiring"
    # The live monitor found an anomaly in a running session (monitor.py).
    MONITOR_ALERT = "monitor_alert"


class WSEvent(BaseModel):
    """WebSocket event."""
    type: WSEventType
    session_id: str
    data: dict[str, Any] = {}
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
