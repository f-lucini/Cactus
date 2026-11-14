"""Session lifecycle: assume the roles, deliver credentials, rotate, clean up."""

import fnmatch
import functools
import json
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence, Union

import boto3
import botocore.session
from botocore.exceptions import BotoCoreError, ClientError, SSOTokenLoadError, UnauthorizedSSOTokenError

from .config import Config, Layout, OwnRole, added, builtin_extensions, chosen_policies, session_extensions
from .context import aws_mcp_lines, read_only_lines, render_budget_context, render_context
from .credentials import (
    DEFAULT_RENEWAL_THRESHOLD,
    AssumeRoleParams,
    CredentialRotator,
    SessionCredentials,
    assume_role,
    atomic_write,
    delete_credential_files,
    is_source_identity_denied,
    profile_credentials,
    sanitise_source_identity,
    write_aws_config,
    write_credential_file,
    write_in_place,
)
from .devcontainer import (
    CONTAINER_BIN_DIR,
    CONTROL_DIR,
    STOP_MARKER,
    PERM_COMMAND,
    RECORD_COMMAND_NAME,
    devcontainer_file,
    devcontainer_image,
    ensure_devcontainer_image,
    ensure_network,
    check_workspace_location,
    read_only_mounts,
    ensure_mount_sources,
    extra_ca,
    find_container_by_workspace,
    network_name,
    remove_container,
    remove_network,
    workspace_hash,
    write_devcontainer_json,
)
from .agents import (AGENTS, Agent, BedrockAccess, McpServer, agents_title, aws_mcp_server, editor_ai_files,
                     managed_files)
from .egress import (
    EgressError,
    EgressSetup,
    allow_hosts,
    analysis_policy,
    matches as egress_matches,
    save_hosts,
    saved_hosts,
    session_policy as egress_policy,
    start_proxy,
    stop_proxy,
)
from .escalation import (ASSUME_ROLE_DENY_SID, ESCALATION_LEVELS_ORDER, ROLE_PROTECTION_CHECKED, ROLE_PROTECTION_SID,
                         broad_iam_actions, guard_level, inline_deny_statements, role_protection_deny)
from .exfiltration import exfiltration_deny
from .gitaccess import GitAccessError, GitSetup, prepare as prepare_git, remove_tokens as remove_git_tokens
from .gitclone import (
    CloneError,
    GitClone,
    allowed as push_allowed,
    create as create_clone,
    drop as drop_incoming,
    fetch as fetch_branch,
    finish as finish_clone,
    push as push_branch,
    remove as gitclone_remove,
    valid_branch,
)
from .gitguard import describe_findings, introduced, snapshot_state
from .host import detached, process_alive
from .monitor import Monitor
from .budget import BudgetWatch, context_lines as budget_context
from .limits import LimitWatch
from .notify import Notification, desktop_hint, publish
from .journal import TRANSCRIPTS_DIR, Journal, chat_sources
from .launcher import (ATTACH_DEV_CONTAINER, ATTACH_SSH, close_editor_window, editor_named, editor_version, install_extension_command,
                       open_in_devcontainer, ssh_host)
from .login import EDITOR_LOGINS, LoginOwner, has_login, refresh_shared_login, sync_login
from . import bridges, sshremote
from .permissions import (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_REJECTED,
    TYPE_GIT_PUSH,
    TYPE_NETWORK,
    Incoming,
    NetworkRequest,
    PushRequest,
    RequestChannel,
    RequestError,
    ask,
    ask_fix,
    ask_network,
    ask_push,
    check_network_request,
    check_request,
    clean_text,
    edit_statements,
    format_network_request,
    format_push_request,
    format_request,
    parse_network_request,
    parse_push_request,
    parse_request,
    parse_statements,
    request_type,
    run_editor,
    statements_diff,
)
from .channel import ChannelError, ChannelStore, NotificationForwarder
from .channel import connect as connect_channel
from .policycheck import CheckOutcome, client_for_profile, run_checks
from .ssologin import LoginWatch
from .revoke import (
    REVOKE_POLICY_NAME,
    RevokeError,
    cutoff_now,
    issued_at,
    prune_expired,
    revoke_older_credentials,
    role_lock,
)
from .policies import (
    INLINE_POLICY_MAX_CHARS,
    MCP_ONLY_DENY,
    PACKED_SIZE_WARN_PERCENT,
    PolicyError,
    ResolvedPolicy,
    describe_inline,
    describe_managed,
    effective_escalation_actions,
    expand_profiles,
    load_grants,
    load_inline_file,
    resolve_policy,
    role_self_denies,
    save_grant,
    select_spec,
)


SSO_EXPIRED_CODES = {"ExpiredToken", "ExpiredTokenException"}
# Every RoleSessionName starts so: the cactus role's trust policy admits only `session-*` (templates/).
ROLE_SESSION_PREFIX = "session-"


class SessionError(Exception):
    """A user-facing error: message only, no traceback."""


def _sso_expired(error: Exception) -> bool:
    """botocore reports an expired SSO login either as a ClientError or as its own exception type."""
    if isinstance(error, ClientError):
        return error.response.get("Error", {}).get("Code") in SSO_EXPIRED_CODES
    return isinstance(error, (UnauthorizedSSOTokenError, SSOTokenLoadError))


@dataclass
class SessionMetadata:
    """Audit record of a session, persisted to meta.json on the host."""

    session_id: str
    start_time: str
    end_time: Optional[str] = None
    profiles: list[str] = field(default_factory=list)
    accounts: list[str] = field(default_factory=list)  # aligned with `profiles`
    roles: dict[str, str] = field(default_factory=dict)  # profile -> role ARN assumed
    regions: dict[str, str] = field(default_factory=dict)  # profile -> region used for STS
    session_policies: dict[str, Any] = field(default_factory=dict)  # profile -> ResolvedPolicy.to_dict()
    access_key_ids: list[str] = field(default_factory=list)  # every key issued, all profiles
    access_keys: dict[str, list[str]] = field(default_factory=dict)  # profile -> keys issued
    # profile -> the source identity STS attached, or None when it refused one.
    # A hint for the report, which still resolves the identity from CloudTrail.
    source_identities: dict[str, Optional[str]] = field(default_factory=dict)
    # profile -> the ARN of the host principal that assumed the role. Written by
    # the tool on the host, so the agent cannot influence it.
    caller_arns: dict[str, str] = field(default_factory=dict)
    workspace_path: Optional[str] = None
    git_state_at_start: list[str] = field(default_factory=list)
    git_findings: list[str] = field(default_factory=list)
    # The `cactus start` options this session was started with (see
    # `start_options`), so the same session can be started again later.
    start_options: Optional[dict[str, Any]] = None
    # profile -> the IAM escalation actions its effective permissions allowed,
    # for the profiles whose escalation guard was raised to medium at start
    # (see Session._guard_broad_profiles). Shown as a warning by the UI.
    guard_raised: dict[str, list[str]] = field(default_factory=dict)
    # How the agent reached its model (auth mode) and, for Bedrock, where: the
    # agent's profile, its identity and every key handed to the container. Kept
    # apart from `access_keys`: those credentials are the agent's model access,
    # not the session's AWS access.
    agent_auth: dict[str, Any] = field(default_factory=dict)
    # The coding agents (agents.py), the primary one first, none for the
    # editor's own AI alone; and the editor (launcher.py) of the session.
    agents: list[str] = field(default_factory=list)
    ide: str = "vscode"
    # How it attached (launcher.py): ssh, or dev-container with its bridges to the host.
    attach: str = "ssh"
    # The chat as the host recorded it (journal.py): the transcripts copied,
    # the hooks' records and any change to a transcript after it was copied.
    journal: dict[str, Any] = field(default_factory=dict)
    # What git in the container got (gitaccess.py): the identity and, per host,
    # the owner/repo globs its token was served for. Never the tokens.
    git: dict[str, Any] = field(default_factory=dict)
    # egress: allowlist - the proxy, the host patterns it let through and its
    # decision log (egress.py). Empty for an open session.
    egress: dict[str, Any] = field(default_factory=dict)
    # The RoleSessionName the roles were assumed with (`session_role_name`).
    role_session_name: str = ""
    # The profiles whose own credentials reached the container as they are
    # (`direct`): no role assumed, no session policy, nothing revocable.
    direct: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionMetadata":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


def session_agents(meta: Optional[SessionMetadata]) -> tuple[Agent, ...]:
    """The agents a session ran, from its record: none for the editor's own AI alone."""
    return tuple(AGENTS[name] for name in meta.agents if name in AGENTS) if meta else ()


def save_metadata(metadata: SessionMetadata, session_dir: Path) -> None:
    session_dir.mkdir(parents=True, exist_ok=True)
    atomic_write(session_dir / "meta.json", json.dumps(metadata.to_dict(), indent=2), 0o600)


def load_metadata(session_dir: Path) -> Optional[SessionMetadata]:
    meta_path = session_dir / "meta.json"
    if not meta_path.exists():
        return None
    with open(meta_path, "r", encoding="utf-8") as f:
        return SessionMetadata.from_dict(json.load(f))


def generate_session_id() -> str:
    return f"cactus-{secrets.token_hex(8)}"


def start_options(
    workspace: str,
    permissions: Optional[list[str]] = None,
    no_aws: Optional[bool] = None,
    policy_files: Optional[list[str]] = None,
    roles: Optional[list[str]] = None,
    no_role: Optional[Union[bool, str]] = None,
    region: Optional[str] = None,
    ask_access: Optional[bool] = None,
    escalation_guard: Optional[str] = None,
    exfiltration_guard: Optional[str] = None,
    extensions: Optional[list[str]] = None,
    tools: Optional[list[str]] = None,
    launch_ide: bool = True,
    config_path: Optional[str] = None,
    org: Optional[str] = None,
    egress: Optional[str] = None,
    report_after: Optional[int] = None,
    monitor_every: Optional[int] = None,
    agent: Optional[Any] = None,
    ide: Optional[str] = None,
    attach: Optional[str] = None,
    settings: Optional[list[str]] = None,
    git_credentials: Optional[list[str]] = None,
    token_budget: Optional[int] = None,
    aws_budget: Optional[float] = None,
) -> dict[str, Any]:
    """
    The options of `cactus start`, spelled as on the command line, as the
    record kept in meta.json: what is needed to start the same session again
    (from the UI's "start again", or by hand). Values the user did not give are
    left out, so the config file's values apply again at the next start.

    `no_role` is true (every profile on its own role) or `direct` (every
    profile on its own credentials); `exfiltration_guard` a level.
    """
    record: dict[str, Any] = {"workspace": workspace, "launch_ide": launch_ide}
    for key, value in (
        ("permissions", permissions), ("policy_files", policy_files), ("roles", roles),
        ("extensions", extensions), ("tools", tools), ("settings", settings),
    ):
        if value:
            record[key] = list(value)
    for key, value in (
        ("region", region), ("no_aws", no_aws), ("no_role", no_role), ("ask_access", ask_access),
        ("escalation_guard", escalation_guard), ("exfiltration_guard", exfiltration_guard),
        ("config_path", config_path), ("org", org), ("egress", egress), ("report_after", report_after), ("monitor_every", monitor_every), ("agent", agent), ("ide", ide), ("attach", attach),
        ("git_credentials", git_credentials), ("token_budget", token_budget), ("aws_budget", aws_budget),
    ):
        if value is not None:
            record[key] = value
    return record


def option_settings(options: dict[str, Any]) -> list[str]:
    """
    The `--set` items of a start: its own (`settings`), then the ones the
    egress and git options stand for (`--egress allow=...`, `--git
    identity=...`, the Web UI's fields of the same names), so the config
    file's parsers check them and a refused value gets the file's message.
    The values are JSON, which is YAML.
    """
    items = list(options.get("settings") or [])
    for key, option in (("egress.allow", "egress_allow"), ("egress.deny", "egress_deny"),
                        ("egress.undeny", "egress_undeny"), ("git.host_config", "git_host_config")):
        if options.get(option):
            items.append(f"{key}+={json.dumps(list(options[option]))}")
    if options.get("egress_packages") is not None:
        items.append(f"egress.packages={json.dumps(options['egress_packages'])}")
    if options.get("git_identity") is not None:
        items.append(f"git.identity={json.dumps(options['git_identity'])}")
    if options.get("git_tokens"):
        tokens = [{k: v for k, v in token.items() if v is not None} for token in options["git_tokens"]]
        items.append(f"git.credentials+={json.dumps(tokens)}")
    if options.get("git_ssh_key") is False:
        items.append("git.ssh_key=")
    if options.get("git_clone") is not None:
        items.append(f"git.clone={json.dumps(options['git_clone'])}")
    if options.get("git_push_branches"):
        # Instead of the config's: the default (agent/*) is no list to add to.
        items.append(f"git.push_branches={json.dumps(list(options['git_push_branches']))}")
    return items


def username_from_arn(caller_arn: str) -> str:
    """
    Last path element of the caller ARN, verbatim.

        arn:aws:sts::123:assumed-role/AWSReservedSSO_Admin_x/john.doe -> john.doe
        arn:aws:iam::123:user/john.doe                                -> john.doe

    For an IAM Identity Center session this is the SSO user name, and it is also
    the part of `aws:userid` after the colon - which is what lets a trust policy
    check that a declared source identity really is the caller's
    (`templates/cactus-agent-role.yaml`). It is returned unaltered for exactly that
    reason: see `source_identity_for`.
    """
    return caller_arn.rsplit("/", 1)[-1].rsplit(":", 1)[-1]


def source_identity_for(caller_arn: str) -> Optional[str]:
    """
    The source identity to declare for this caller, or None to declare none.

    STS only accepts a restricted character set, so the caller's user name has
    to pass `sanitise_source_identity` first. If sanitising *changed* anything -
    an unusual character, or a name longer than the 64 STS allows - the value no
    longer equals the caller's user name, and declaring it would be both a
    slightly false claim and a mismatch for a trust policy that binds
    `sts:SourceIdentity` to `aws:userid`. In that case nothing is declared and
    the report falls back to the AssumeRole event, which needs no cooperation
    from the caller at all (identity.py).
    """
    username = username_from_arn(caller_arn)
    cleaned = sanitise_source_identity(username)
    return cleaned if cleaned == username else None


def session_role_name(session_id: str) -> str:
    """
    The RoleSessionName for a session: `session-<session-id>`, and nothing else.

    It deliberately carries no user name. A RoleSessionName is chosen by
    whoever calls AssumeRole, so a name in it proves nothing about who ran the
    session - anyone able to assume the role could put someone else's name
    there, and CloudTrail would faithfully record the lie. The session id is a
    random token that only identifies the session's own record on this host;
    who the session belongs to comes from the source identity STS attached, or
    from the AssumeRole event CloudTrail recorded (identity.py).

    The prefix is what the cactus role's trust policy requires
    (`sts:RoleSessionName` like `session-*`): it names no agent, since any
    of them runs under it.
    """
    return f"{ROLE_SESSION_PREFIX}{session_id.removeprefix('cactus-')}"


def recorded_role_name(meta: "SessionMetadata") -> Optional[str]:
    """The RoleSessionName a recorded session used."""
    return meta.role_session_name or None


def build_role_arn(account_id: str, role_name: str) -> str:
    return f"arn:aws:iam::{account_id}:role/{role_name}"


@dataclass(frozen=True)
class ProfileRole:
    """
    The role a `no_role` session assumes, and from which host profile: the
    profile's own `role_arn` from its `source_profile`, or what its `no_role`
    entry names instead (`-p PROFILE:ROLE/n@SOURCE`).
    """

    role_arn: str
    source: str
    external_id: Optional[str] = None
    # True when this is exactly the role the profile switches to: the
    # profile's own credentials are then that role, and the host's IAM calls
    # on it (revocation, the escalation checks) are made with them.
    switched: bool = True


def profile_role(profile: str, rule: OwnRole) -> ProfileRole:
    """
    The role a session on `profile` assumes without the cactus role
    (`no_role`): the same AssumeRole the profile would make, with the
    session policy added. `rule.role` is a role of the profile's account
    instead of its role_arn (the account then comes from the role_arn, or
    `sso_account_id`, or the profile's own credentials), `rule.source` the
    host profile that assumes it instead of its source_profile.

    Raises:
        SessionError: a profile with no role_arn and no role named (IAM
            Identity Center: its role trusts only SSO), or one this cannot
            reproduce (no source, an MFA prompt).
    """
    config = botocore.session.Session(profile=profile).get_scoped_config()
    own_arn, own_source = config.get("role_arn"), config.get("source_profile")
    if not own_arn and not rule.role:  # Session._own_credentials gives such a profile its own credentials first
        raise SessionError(f"profile {profile!r} has no role_arn, so it has no role of its own to assume: name "
                           f"one (-p {profile}:ROLE/n@SOURCE)")
    source = rule.source or own_source
    if not source or (not rule.source and config.get("mfa_serial")):
        raise SessionError(
            f"profile {profile!r}: -n needs a role_arn reached from a source_profile, without mfa_serial "
            f"(credential_source and MFA prompts are not supported), or the profile that assumes the role "
            f"named with -p {profile}/n@SOURCE (no_role's source).")
    role_arn = own_arn if not rule.role else build_role_arn(profile_account(profile, config), rule.role)
    return ProfileRole(role_arn=role_arn, source=source,
                       external_id=config.get("external_id") if not rule.role else None,
                       switched=role_arn == own_arn and source == own_source)


def profile_account(profile: str, config: dict[str, Any]) -> str:
    """
    The account of a host profile: its role_arn's, its `sso_account_id`
    (both read from ~/.aws/config, no AWS call), or its credentials' caller.
    """
    if config.get("role_arn"):
        parts = str(config["role_arn"]).split(":")
        account = parts[4] if len(parts) > 5 else ""
    elif config.get("sso_account_id"):
        account = str(config["sso_account_id"])
    else:
        try:
            account = boto3.Session(profile_name=profile).client("sts").get_caller_identity()["Account"]
        except (ClientError, BotoCoreError) as e:
            raise SessionError(f"profile {profile!r}: cannot tell its account (no role_arn or sso_account_id, "
                               f"and its credentials do not answer: {e})") from e
    if not re.fullmatch(r"\d{12}", account):
        raise SessionError(f"profile {profile!r}: {account!r} is not an AWS account id")
    return account


def role_session(role: ProfileRole, session_id: str, region: Optional[str]) -> Any:
    """
    A boto3 session on `role`, assumed from its source profile without a
    session policy: the host's own access to a role the profile's
    credentials are not (a `no_role` entry naming a role or a source), for
    the IAM calls a session makes on its role. On the host only, never
    delivered; a fresh AssumeRole each time, as those calls are few
    (start, revocation) and hours apart.
    """
    sts = boto3.Session(profile_name=role.source, region_name=region).client("sts")
    extra = {"ExternalId": role.external_id} if role.external_id else {}
    name = f"cactus-host-{session_id.removeprefix('cactus-')}"
    credentials = sts.assume_role(RoleArn=role.role_arn, RoleSessionName=name, **extra)["Credentials"]
    return boto3.Session(aws_access_key_id=credentials["AccessKeyId"],
                         aws_secret_access_key=credentials["SecretAccessKey"],
                         aws_session_token=credentials["SessionToken"], region_name=region)


def read_active(active_file: Path) -> Optional[dict[str, Any]]:
    """The {session_id, pid, workspace} record of a running session, or None."""
    try:
        data = json.loads(active_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and "pid" in data else None


def live_sessions(layout: Layout, exclude: Optional[str] = None) -> list[tuple[dict[str, Any], Optional["SessionMetadata"]]]:
    """
    The sessions running on the other workspaces (`exclude`: this one's hash):
    each one's active.json record and its meta.json, which a session starting
    at this very moment may not have written yet. Both are written by the
    tool on the host, never mounted.
    """
    found = []
    try:
        directories = sorted(layout.workspaces.iterdir())
    except OSError:
        return []
    for directory in directories:
        if directory.name == exclude or directory.is_symlink() or not directory.is_dir():
            continue
        active = read_active(layout.active_file(directory.name))
        try:
            alive = active is not None and process_alive(int(active["pid"]))
        except (TypeError, ValueError):
            alive = False
        if not alive:
            continue
        session_id = active.get("session_id")
        meta = load_metadata(layout.session_dir(session_id)) if isinstance(session_id, str) and session_id else None
        found.append((active, meta))
    return found


def _globs_overlap(mine: list[str], theirs: list[str]) -> bool:
    """Whether two lists of owner/repo globs can name one repository (one glob matching the other)."""
    return any(a == b or fnmatch.fnmatchcase(a, b) or fnmatch.fnmatchcase(b, a) for a in mine for b in theirs)


def _one_change_at_a_time(method: Callable) -> Callable:
    """Run a Session method that changes the session's policies under its _changes lock."""
    @functools.wraps(method)
    def wrapper(self: "Session", *args: Any, **kwargs: Any) -> Any:
        with self._changes:
            return method(self, *args, **kwargs)
    return wrapper


@dataclass
class AgentProfile:
    """auth `bedrock`: the host profile the agent signs in to Bedrock with, copied into the container."""

    name: str
    boto_session: Any
    region: str
    credentials: SessionCredentials


@dataclass
class ProfileState:
    """One host profile turned into one container profile."""

    name: str
    sts: Any
    account_id: str
    caller_arn: str
    region: str
    policy: ResolvedPolicy
    params: AssumeRoleParams
    credentials: Optional[SessionCredentials] = None
    # sts:SetSourceIdentity was refused for this profile, so the parameter was
    # dropped and the message printed once rather than at every renewal.
    source_identity_refused: bool = False
    # A `no_role` entry's role that the profile's own credentials are not: the
    # host's IAM calls on the session's role assume it (`role_session`).
    host_role: Optional[ProfileRole] = None
    # `direct`: the profile's own credentials, resolved on the host and
    # delivered as they are; `params.role_arn` is then the caller's ARN.
    direct: bool = False


@dataclass
class Grant:
    """
    Statements added to one profile's session policy through a permission
    request: what the Web UI lists as granted, and can take back.
    """

    id: str
    profile: str
    statements: list[dict[str, Any]]
    # "session": this session only. "workspace": also saved in the workspace's
    # policies/<profile>.json, so every later session here gets it too.
    scope: str
    reason: str = ""
    granted_at: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def describe_grant(grant: "Grant") -> str:
    """`#<id> (scope): actions on resources`, for a request that gives it back."""
    from .permissions import statement_actions, statement_resources
    parts = [f"{', '.join(statement_actions(st))} on {', '.join(statement_resources(st))}" for st in grant.statements]
    return f"#{grant.id} ({'saved for the workspace' if grant.scope == 'workspace' else 'this session'}): {'; '.join(parts)}"


def without_statements(statements: list[dict[str, Any]], removed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`statements` minus one occurrence of each statement in `removed`."""
    remaining = list(statements)
    for statement in removed:
        if statement in remaining:
            remaining.remove(statement)
    return remaining


# What a direct profile's row says in the role column (the policy table, the managed instructions).
DIRECT_ROLE = "its own credentials"


def direct_warning(profiles: list[str]) -> str:
    """The start's warning for the profiles whose own credentials reach the container (`direct`)."""
    return (f"OWN CREDENTIALS (discouraged): {', '.join(profiles)} {'has' if len(profiles) == 1 else 'have'} no role "
            f"to assume (no role_arn), so without the cactus role (-n, /n) the profile's own credentials reach the "
            f"container, as they are. No session policy (so no escalation or exfiltration guard), no permission "
            f"requests, and no revocation: a copy stays valid until it expires, even after the stop. The agent can "
            f"do whatever the profile can. Prefer a deployed cactus role (cactus setup).")


def direct_validity(state: ProfileState) -> str:
    """How long a direct profile's last credentials stay valid, whatever the session does."""
    until = state.credentials.expiration.astimezone().strftime("%Y-%m-%d %H:%M %Z") if state.credentials else "they expire"
    return f"a copy stays valid until {until}"


def format_policy_table(states: list[ProfileState]) -> list[str]:
    """profile -> account -> role -> managed policies -> inline file, for the confirmation prompt."""
    rows = [("Profile", "Account", "Role", "Session policies (managed)", "Inline")]
    for state in states:
        if state.direct:
            rows.append((state.name, state.account_id, DIRECT_ROLE, "NONE (direct)", "-"))
            continue
        role = state.params.role_arn.rsplit("/", 1)[-1]
        managed = ", ".join(describe_managed(a) for a in state.policy.managed_arns) or "-"
        rows.append((state.name, state.account_id, role, managed, describe_inline(state.policy)))
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]) - 1)]
    lines = []
    for i, row in enumerate(rows):
        lines.append("  ".join([*(cell.ljust(w) for cell, w in zip(row, widths, strict=False)), row[-1]]))
        if i == 0:
            lines.append("-" * len(lines[0]))
    return lines


class Session:
    """One session: assume the roles, feed the container, rotate, tear down."""

    def __init__(
        self,
        config: Config,
        workspace_path: str,
        launch_ide: bool = True,
        layout: Optional[Layout] = None,
        assume_yes: bool = False,
        config_path: Optional[Path] = None,
        options: Optional[dict[str, Any]] = None,
    ):
        """
        Args:
            options: the `start_options` record of this start, kept in meta.json.
        """
        self.config = config
        # Passed to the detached auto-analysis so it reads the same config file.
        self.config_path = config_path
        self.workspace_path = os.path.abspath(workspace_path)
        # The folder the container and the editor open: the workspace, or with
        # git.clone the session's copy of its repository (gitclone.py).
        self.folder = self.workspace_path
        self.clone: Optional[GitClone] = None
        # git-push requests already fetched into the repository (prepare_push_request), by request id.
        self._pushes: dict[str, tuple[PushRequest, Any]] = {}
        self.launch_ide = launch_ide
        self.assume_yes = assume_yes
        # The container `start` brought up itself (an editor that attaches over SSH, or none): its id.
        self.container_id: Optional[str] = None
        self.session_id = generate_session_id()
        self.ws_hash = workspace_hash(self.workspace_path)
        # The coding agents, the first being the primary one, and the editor (agents.py, launcher.py).
        self.agents = config.agent_records
        # No editor, so no extension: the agents run from their CLI, in a shell in the container (cactus shell).
        if not launch_ide and self.agents:
            config.agent_cli = True
        # No editor to open (--ide none, the Web UI's tick, a scheduled start): attached the SSH way,
        # whatever the config says, since then cactus starts the container itself, for the shell; only
        # Dev Containers asked for in this start (--ide none,attach=dev-container) leaves it to `devcontainer up`.
        asked = (options or {}).get("attach")
        self.editor = (config.editor_record if launch_ide or asked == ATTACH_DEV_CONTAINER
                       else editor_named(config.ide, ATTACH_SSH))
        # The editor's own AI, when it runs in the container and signs in there (Kiro's): shared like an agent's login.
        self._editor_login = EDITOR_LOGINS.get(self.editor.key)
        # The image devcontainer.json names: the editor's (its server and extensions
        # installed, sshremote.ensure_editor_image) when there is one, else the tools image.
        self._image: Optional[str] = None
        # read_only_folders, checked at the start: (on the host, in the container).
        self._read_only: list[tuple[Path, str]] = []
        self.layout = (layout or Layout()).ensure(self.ws_hash, self.session_id, self.agents)
        self.session_dir = self.layout.session_dir(self.session_id)
        self.aws_dir = self.layout.aws_dir(self.session_id)
        self.network: Optional[str] = network_name(self.ws_hash)

        # The tool's deny statements for this session's inline policies: the
        # role-assumption deny alone, or the fuller escalation-guard set when it
        # is applied inline (Optional O2).
        self._deny_statements = inline_deny_statements(
            config.escalation_guard.level, config.escalation_guard.inline
        )
        self._states: list[ProfileState] = []
        # The profile the agent signs in to Bedrock with (auth `bedrock`), renewed with the others.
        self._agent_profile: Optional[AgentProfile] = None
        # The chat as the host records it (journal.py), from the container's start to the stop.
        self.journal: Optional[Journal] = None
        self._rotator: Optional[CredentialRotator] = None
        self._channel: Optional[RequestChannel] = None
        # The rotator thread and a granted request both re-assume and rewrite files.
        self._lock = threading.Lock()
        # Policy changes (an answer, a grant taken back, a revocation) one at a
        # time: each computes the new policy from the current one, and two at
        # once (the Web UI and the extension) would silently undo each other.
        # Always taken before _lock.
        self._changes = threading.RLock()
        self._stopped = False
        # Set once start() has checked that no other session runs on this
        # workspace: until then the container, the editor window and the active
        # file stop() would tear down are that other session's.
        self._owns_workspace = False
        # Run by the Web UI's server (api/session_manager.py): its pid is the
        # server's, so `cactus stop` asks for this session alone to stop.
        self.api_owned = False
        self._login_warned: set[str] = set()  # the agents whose login sync failed, said once
        # Permissions granted on top of the configured policies (the workspace's
        # saved ones, then this session's approvals), and whether the user has
        # revoked the session's AWS credentials altogether.
        self.grants: list[Grant] = []
        # The profiles whose role denies changes to itself on its own (_guard_broad_profiles).
        self._role_kept: set[str] = set()
        self.credentials_revoked = False
        # One Access Analyzer client per profile, built on first use: the
        # checks run on every request and must not pay for a new session each time.
        self._analyzer_clients: dict[str, Any] = {}
        self.git = GitSetup()
        self.egress: Optional[EgressSetup] = None
        # Live monitoring (analysis.monitor_minutes): its thread, and the alerts
        # it raised that the terminal or the UI has not shown yet.
        self.monitor: Optional[Monitor] = None
        self._alerts: "queue.SimpleQueue[Notification]" = queue.SimpleQueue()
        # The session's budget (budget:), counted every minute; its alerts share the queue.
        self.budget: Optional[BudgetWatch] = None
        # The agents' usage limits and their resume (limits.py, `resume:`); its alerts share the queue too.
        # A remote session's host watches them itself (remotehost.py), so it turns this off.
        self.limits: Optional[LimitWatch] = None
        self.watch_limits = True
        # channel.notify: the session's notifications on the mobile device too (channel.py), sent only.
        self._phone: Optional[NotificationForwarder] = None
        # Whether permission requests are checked, when not analysis.auto's choice (remotehost.py).
        self.request_checks: Optional[bool] = None
        # Lines added to the agent's managed instructions (a remote session's: where its replies go).
        self.extra_context: list[str] = []
        # The instructions as last written: what a remote session gives an editor's own CLI first.
        self.instructions_text: Optional[str] = None
        # Deny statements for the profiles of one account, by account id: the remote sessions'
        # instances and the companion's page, when the session works in the account that runs them
        # (remote.py: known on this computer from its remote sessions and Set up; remotehost.py sets
        # the instance's own).
        from .remote import local_deny
        self.extra_deny: dict[str, list[dict[str, Any]]] = local_deny(self.layout, config)
        # A remote session that asks before the agent acts (remotehost.py): the journal's gate for tool calls.
        self.tool_gate: Optional[Callable[[str, dict[str, Any]], Optional[tuple[str, str]]]] = None
        # Remote sessions, the role way (remotehost.py): the profiles' credentials are the
        # instance's role, so each profile's account and the user's identity come from the computer.
        self.profile_accounts: dict[str, str] = {}
        self.profile_identities: dict[str, Optional[str]] = {}

        # Snapshot of everything that runs outside the container (git on the
        # host, agents and editors opened on the folder there, the next
        # session's agent home), diffed at stop.
        self._git_state_at_start = snapshot_state(Path(self.workspace_path), self.agent_homes(),
                                                  own_devcontainer=self.editor.attach != ATTACH_SSH)

        self.metadata = SessionMetadata(
            session_id=self.session_id,
            role_session_name=session_role_name(self.session_id),
            start_time=_now(),
            workspace_path=self.workspace_path,
            git_state_at_start=sorted(self._git_state_at_start),
            start_options=options,
            agents=[agent.name for agent in self.agents],
            ide=self.editor.key,
            attach=self.editor.attach,
        )

    # --- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        """
        Bring the session up and return. Call `wait()` to block, `stop()` to tear down.

        Raises:
            SessionError: another session is active on this workspace, a policy
                cannot be resolved, the user declined, or the SSO login expired.
            WorkspaceSafetyError: .devcontainer in the workspace is a symlink, or
                the workspace is (or holds) the home directory or its ~/.aws.
        """
        check_workspace_location(Path(self.workspace_path).resolve(), Path.home().resolve())
        # Checked before anything starts: a refused folder stops the start with nothing to undo.
        self._read_only = read_only_mounts(self.config.read_only_folders, Path(self.workspace_path),
                                           Path.home().resolve(), self.layout.base)
        active = read_active(self.layout.active_file(self.ws_hash))
        if active and process_alive(int(active["pid"])):
            raise SessionError(
                f"session {active['session_id']} is already active on this workspace (pid {active['pid']}).\n"
                f"Stop it with: cactus stop {self.workspace_path}"
            )
        self._refuse_nested_workspace()
        self._owns_workspace = True

        print(f"Starting session {self.session_id}")
        print(f"Workspace: {self.workspace_path} ({self.ws_hash})")
        for host, target in self._read_only:
            print(f"Read-only: {host} (at {target})")
        self._note_inherited_agent_settings()
        if self.config.git.clone:
            self._prepare_clone()

        # The newest login anywhere (another workspace, the host's own ~/.claude)
        # becomes the shared one, then the workspace's copy is brought up to date
        # before the container reads it.
        self.metadata.agent_auth = {"mode": self.config.auth.mode}
        print(f"{'Agents' if len(self.agents) > 1 else 'Agent'}: "
              f"{agents_title(self.agents) if self.agents else f'none, {self.ai_title} only'}; editor: {self.editor.name}")
        if self.config.lock_installs:
            servers = ", ".join(s.name for s in self.config.mcp_servers) or "none"
            print(f"Installs locked (lock_installs): MCP servers only the config's ({servers}), no hooks but "
                  "cactus's, no plugins, no editor extensions added in the session; pip and npm into the home "
                  "still work, within the network allowlist.")
        if self.config.auth.bedrock and self.agents:
            print(f"{agents_title(self.agents)} {'sign' if len(self.agents) > 1 else 'signs'} in to Amazon Bedrock "
                  f"with profile {self.config.auth.agent_profile} (no sign-in of {'their' if len(self.agents) > 1 else 'its'} "
                  f"own in the container).")
        else:
            for agent in self.agents:
                self._adopt_login(agent)
        if self._editor_login:
            # 0700 before anything is copied in; the workspace's copy is a mount source too.
            self.layout.ensure_dirs(self.layout.agent_auth(self._editor_login),
                                    self.layout.agent_data_dir(self.ws_hash, self._editor_login))
            self._adopt_login(self._editor_login)
        self._sync_login()
        for owner in self._logins():
            if not has_login(self._shared_login(owner), owner):
                print(f"{owner.title} login: none yet. Sign in once inside the container; it is kept for "
                      f"every workspace.")

        if self.config.no_aws:
            self._start_without_aws()
            return

        # Everything local first: profiles, rules and inline files. Nothing
        # touches AWS if one of them is wrong.
        try:
            profiles = expand_profiles(self.config.profiles, self._available_profiles())
            self._own_credentials(profiles)
            # A direct profile gets no session policy: the configured one does not apply.
            specs = {p: select_spec(p, self.config.policies) for p in profiles if not self.config.is_direct(p)}
            for spec in specs.values():
                if spec.inline_file:
                    load_inline_file(spec.inline_file)
            # Statements granted with `A` in earlier sessions on this workspace.
            grants = {p: load_grants(self.layout.workspace_policy_file(self.ws_hash, p)) for p in specs}
        except PolicyError as e:
            raise SessionError(str(e)) from e
        direct = [p for p in profiles if self.config.is_direct(p)]
        if self.config.mcp_only and direct:
            raise SessionError(f"mcp_only works through the session policy, and {', '.join(direct)} "
                               f"{'uses its' if len(direct) == 1 else 'use their'} own credentials (direct), "
                               f"which have none")
        if self.config.auth.bedrock and self.config.auth.agent_profile in profiles:
            raise SessionError(f"profile {self.config.auth.agent_profile!r} is auth.agent_profile, copied into "
                               f"the container as it is: it cannot also be a session profile")
        profiles = [p for p in profiles if not self._source_without_its_role(p)]
        if not profiles:
            raise SessionError("no profile left: the role named for the no_role source is not in its own "
                               "account (-p PROFILE:ROLE/n@SOURCE assumes ROLE in PROFILE's account)")
        self._prepare_git()
        print(f"Profiles: {', '.join(profiles)}")

        # Identity and policy per profile. Still no credentials issued.
        for profile in profiles:
            if profile not in specs:
                self._states.append(self._prepare_direct(profile))
                continue
            self._states.append(self._prepare_profile(profile, specs[profile], grants[profile]))
            if grants[profile]:
                self.grants.append(Grant(
                    id=f"saved-{profile}", profile=profile, statements=list(grants[profile]), scope="workspace",
                    reason="saved for this workspace by an earlier approval ('always')",
                ))

        self._guard_broad_profiles()

        print("\nSession policies (the role's own policy in each account remains the ceiling):")
        for line in format_policy_table(self._states):
            print("  " + line)
        for state in self._states:
            for warning in state.policy.warnings:
                print(f"  Warning [{state.name}]: {warning}")
        if self.metadata.direct:
            print(f"\n{'!' * 78}\n{direct_warning(self.metadata.direct)}\n{'!' * 78}")
        if not self._confirm("Start the session with these policies?"):
            raise SessionError("aborted by the user")

        for state in self._states:
            if state.direct:
                self._assume(state)
                continue
            self._prune_revocations(state)
            print(f"Assuming {state.params.role_arn} as {state.params.session_name}")
            try:
                self._assume(state)
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") != "AccessDenied":
                    raise
                if self.config.uses_profile_role(state.name):
                    raise SessionError(
                        f"profile {state.name!r}: cannot assume {state.params.role_arn} ({e}).\n"
                        f"The source profile ({state.caller_arn}) must be allowed to assume it: the role must exist "
                        f"in account {state.account_id} and trust it."
                    ) from e
                raise SessionError(
                    f"profile {state.name!r}: cannot assume {state.params.role_arn} ({e}).\n"
                    f"Check that the role exists in account {state.account_id} and trusts your SSO permission set "
                    f"(templates/cactus-agent-role.yaml). --role/-r and `role_name` name the IAM role to assume, "
                    f"not a permission level: to change what the session may do, use -p PROFILE=POLICY or "
                    f"`policies:`."
                ) from e

        self._build_image()
        self._prepare_network()

        # The agent's model access, then its managed directory and the request
        # channel: the directories must exist before the container starts, or
        # Docker creates them as root.
        self._start_agent_profile()
        if self.config.ask_access and all(s.direct for s in self._states):
            # Nothing to add a grant to: each profile is its own credentials, with no session policy.
            self.config.ask_access = False
            print(f"{PERM_COMMAND}: disabled (direct credentials only: no session policy to grant anything in)")
        elif self.config.ask_access:
            self._open_channel()
            if self.checks_enabled and not self.config.analysis.bedrock:  # Nova needs no container
                self._prepare_review_sandbox()
            with_rules, without = editor_ai_files(self.editor.key, ""), editor_ai_files(self.editor.key, None)
            names = [a.instructions_file for a in self.agents] + [
                name for path, (name, _) in with_rules.items() if path not in without]
            files = ", ".join(str(self.layout.context_dir(self.session_id) / n) for n in names)
            print(f"{PERM_COMMAND}: enabled ({self.ai_title} {'get' if len(self.agents) > 1 else 'gets'} "
                  f"the session's rules as managed instructions, {files}, and can ask for extra "
                  f"AWS permissions; you answer on this terminal)")
        else:
            print(f"{PERM_COMMAND}: disabled (no managed instructions, no permission requests)")

        self._write_container_config(aws_credentials=True)
        self._write_credentials()
        self._mark_active()
        save_metadata(self.metadata, self.session_dir)

        self._start_rotation()
        self._start_budget()
        self._start_limits()
        self._start_monitor()
        self._start_phone()
        self._open_editor(f"SESSION {self.session_id} STARTED")

    def _start_without_aws(self) -> None:
        """
        The `-p none` / `profiles: []` path: the container and the git review,
        without AWS.

        No role is assumed, no credential file is written and ~/.aws is not
        mounted, so there is nothing to rotate and nothing to grant either:
        `cactus-perm` is not mounted (a permission request could only ask for
        access to credentials that do not exist). Everything else - the tools
        image, the network, the capability drops, the read-only .devcontainer,
        the journal, the git review at stop - is unchanged.
        """
        print("Profiles: none (-p none): this session gets no AWS credentials")
        self._prepare_git()
        self._build_image()
        self._prepare_network()

        print(f"{PERM_COMMAND}: disabled (no AWS access in this session, so there is nothing to ask for)")
        self._start_agent_profile()
        self._write_container_config(aws_credentials=False)

        self._mark_active()
        self._write_credentials()
        save_metadata(self.metadata, self.session_dir)
        if self._agent_profile:
            self._start_rotation()
        self._start_budget()
        self._start_limits()
        self._start_monitor()
        self._start_phone()
        self._open_editor(f"SESSION {self.session_id} STARTED (no AWS access)")

    def _build_image(self) -> None:
        """
        The tools image: aws + terraform (+ the agent's CLI with agent_cli, +
        the config's `tools`) baked in once, so nothing is downloaded when the
        container starts. Built on first use; later starts reuse it. A Docker
        failure here is not fatal: the message is printed and `devcontainer up`
        surfaces it clearly.

        An editor that attaches over SSH gets an image of its own on top,
        with its server and the session's extensions installed
        (sshremote.ensure_editor_image), when it is on this machine: the
        container then starts with them instead of downloading them. One
        that cannot be built is a warning; the container starts from the
        tools image and gets them as before. A failed rebuild keeps the image
        built before.
        """
        image = devcontainer_image(self.config.agent_cli, self.config.tools, self.agents, self.config.aws_mcp)
        try:
            ca = extra_ca(self.layout.ca_file)
        except (ValueError, OSError) as e:
            raise SessionError(str(e)) from e
        _built, message = ensure_devcontainer_image(image, self.config.agent_cli, self.config.tools, self.agents,
                                                    self.config.aws_mcp, ca)
        print(message)
        self._image = image
        if self.launch_ide and self.editor.attach == ATTACH_SSH and editor_version(self.editor)[1]:
            editor_image, message = sshremote.ensure_editor_image(
                image, self.editor, session_extensions(self.agents, self.editor, self.config.extensions))
            print(message)
            self._image = editor_image or image

    def _write_container_config(self, aws_credentials: bool) -> None:
        """
        Everything the container mounts that is not a credential: the managed
        directory, the journal's channel, the SSH key for an editor that
        attaches over SSH, and devcontainer.json itself. Then the journal
        notes where the transcripts stand, before the container can write to
        them.
        """
        ensure_mount_sources(self.session_dir)
        if self._editor_login:
            # Its mount point inside the read-only ~/.aws: Docker cannot make it there.
            self.layout.ensure_dirs(self.aws_dir / "sso" / "cache")
        self._open_record_channel()
        self._write_managed()
        if self.editor.attach == ATTACH_SSH:
            try:
                key = sshremote.client_key(self.layout.base)
                sshremote.write_authorized_key(key, self.session_dir / "ssh")
            except (sshremote.SSHRemoteError, OSError) as e:
                raise SessionError(f"{self.editor.name}: {e}") from e
        protected = write_devcontainer_json(
            Path(self.folder), self.ws_hash, self.session_id, self.network,
            ask_access=self.config.ask_access and aws_credentials,
            agent_cli=self.config.agent_cli,
            extensions=self.config.extensions,
            tools=self.config.tools,
            aws_credentials=aws_credentials,
            bedrock=self.config.auth.bedrock,
            proxy_env=self.egress.env() if self.egress else None,
            cactus_home=self.layout.base,
            agents=self.agents,
            editor=self.editor,
            lock_installs=self.config.lock_installs,
            image=self._image,
            read_only=self._read_only,
        )
        written = self._devcontainer_file()
        where = written if self.editor.attach == ATTACH_SSH else ".devcontainer/devcontainer.json"
        print(f"Wrote {where}" + (f" (read-only: {', '.join(protected)})" if protected else ""))
        self._start_journal()

    def _devcontainer_file(self) -> Path:
        """The session's devcontainer.json: the workspace's with Dev Containers, on the host only over SSH."""
        return devcontainer_file(Path(self.folder), self.session_id, self.editor, self.layout.base)

    def _mark_active(self) -> None:
        atomic_write(
            self.layout.active_file(self.ws_hash),
            json.dumps({"session_id": self.session_id, "pid": os.getpid(), "api": self.api_owned,
                        "workspace": self.workspace_path}),
            0o600,
        )

    def agent_homes(self) -> list[tuple[Path, Agent]]:
        """The workspace's agent homes on the host, each with its agent: what the next session here starts with."""
        return [(self.layout.agent_data_dir(self.ws_hash, agent), agent) for agent in self.agents]

    def _refuse_nested_workspace(self) -> None:
        """
        No session on a workspace that holds, or is inside, the workspace of a
        running one. The outer container can write every file of the inner
        workspace, the ones its own mounts keep read-only included (`.git/hooks`,
        `.git/config`, `.devcontainer`): a hook planted there would run in the
        inner container with the inner session's AWS access, or on the host
        when it runs git there (git.clone included). Two separate clones of the
        repository are the way to work on it side by side.
        """
        here = Path(self.workspace_path)
        for active, meta in live_sessions(self.layout, exclude=self.ws_hash):
            other = active.get("workspace") or (meta.workspace_path if meta else None)
            if not isinstance(other, str) or not other:
                continue
            there = Path(other)
            if there in here.parents or here in there.parents:
                where = "contains this workspace" if there in here.parents else "is inside this workspace"
                raise SessionError(
                    f"session {active.get('session_id')} is running on {other}, which {where}. Its container "
                    f"could change files this session runs (git hooks included) and the other way round, each "
                    f"with the other's AWS access, so nested workspaces never run at the same time.\n"
                    f"Stop it first (cactus stop {other}), or work in a separate clone of the repository.")

    def _note_inherited_agent_settings(self) -> None:
        """
        Agent settings an earlier session on this workspace left in the agent's
        home (hooks, MCP servers, permissions, instructions): they run in this
        session too, with its AWS access, which may be broader. Said, not
        removed: they may be the user's own.
        """
        inherited = {t for t in self._git_state_at_start if t.startswith(("agentkey:", "agentfile:"))}
        if not inherited:
            return
        lines = describe_findings(inherited)
        print("Agent settings kept in this workspace from earlier sessions, which run in this one too, "
              "with its AWS access:")
        for line in lines[:20]:
            print(line)
        publish(Notification(session_id=self.session_id, severity="low", kind="workspace",
                             title="Agent settings from earlier sessions run in this one",
                             reasons=[line.strip() for line in lines[:6]]
                             + ["An earlier session on this workspace left them in the agent's home; review them "
                                "if that session was less trusted than this one."],
                             workspace=self.workspace_path),
                self.layout.notifications)

    def _warn_shared_remotes(self) -> None:
        """
        Another running session whose git can push to the same repositories:
        what one of them pushes, the other can fetch and run with its own AWS
        access. A warning, not a refusal: two sessions on one repository are
        ordinary work, and the token's scope and branch protection are the
        boundary (gitaccess.py).
        """
        for active, meta in live_sessions(self.layout, exclude=self.ws_hash):
            theirs = (meta.git if meta else None) or {}
            remotes = theirs.get("remotes") if isinstance(theirs.get("remotes"), dict) else {}
            shared = [f"{host} ({', '.join(globs)})" for host, globs in sorted(self.git.remotes.items())
                      if isinstance(remotes.get(host), list) and _globs_overlap(globs, remotes[host])]
            if self.git.ssh_key and theirs.get("ssh_key"):
                shared.append("an SSH key each (git.ssh_key)")
            if not shared:
                continue
            other = active.get("workspace") or (meta.workspace_path if meta else "") or "another workspace"
            message = (f"session {active.get('session_id')} on {other} can push to the same repositories: "
                       f"{'; '.join(shared)}. What one session pushes, the other can fetch and run with its own "
                       f"AWS access.")
            print(f"Warning: {message}")
            publish(Notification(session_id=self.session_id, severity="medium", kind="git",
                                 title="Another running session can push to the same repositories",
                                 reasons=[message, "Review what you fetch from the other session, or give each "
                                          "session a token for different repositories, or use git.clone."],
                                 workspace=self.workspace_path),
                    self.layout.notifications)

    def _open_editor(self, banner: str) -> None:
        """
        The editor on the container. One that attaches over SSH needs the
        container started, its server installed and the SSH entry written
        first (sshremote.py). With --ide none only the container is started:
        no editor, its server or extensions, nothing downloaded for them. With Dev Containers, the user is told first
        what its bridges reach on this computer (bridges.py); a remote
        session's instance, which opens no editor, has none.
        """
        print("\n" + "=" * 60 + f"\n{banner}\n" + "=" * 60)
        if self.editor.attach == ATTACH_SSH:
            self._start_ssh_container()
        if self.launch_ide:
            if self.editor.attach != ATTACH_SSH:
                self._warn_bridges()
            opened, message = open_in_devcontainer(self.folder, self.editor, self.ws_hash)
            print(message)
            if not opened:
                # Said where the user looks, not only on a terminal nobody may be watching (the Web UI's server).
                lines = [line.strip() for line in message.splitlines() if line.strip()]
                publish(Notification(session_id=self.session_id, severity="medium", kind="editor",
                                     title=f"{self.editor.name} did not open on the session",
                                     reasons=lines[:6], workspace=self.workspace_path),
                        self.layout.notifications)

    def _warn_bridges(self) -> None:
        """
        What the Dev Containers extension will forward from this computer: the
        SSH agent's keys and the git and Docker credentials its helpers hold
        for the hosts this session is likely to meet. Said in the terminal
        (with the keys' comments) and as a notification (hosts only), never
        refused: the user decides.
        """
        found = bridges.exposure(self.editor, Path(self.workspace_path), self.config.git.hosts)
        print(bridges.warning(self.editor, found))
        if found.any():
            publish(Notification(session_id=self.session_id, severity="medium", kind="editor",
                                 title=f"{self.editor.name}'s Dev Containers can hand the container your credentials",
                                 reasons=found.summary(), workspace=self.workspace_path),
                    self.layout.notifications)

    def _start_ssh_container(self) -> None:
        editor = self.editor
        if self.launch_ide and sshremote.editor_has_extension(editor) is False:
            minimum = f" {editor.remote_extension_min} or later" if editor.remote_extension_min else ""
            print(f"Warning: {editor.name} does not have {editor.remote_extension}{minimum} "
                  f"({editor.remote_extension_name}), which it needs to attach: "
                  f"{install_extension_command(editor)}")
        try:
            container = sshremote.start_container(Path(self.folder), self._devcontainer_file())
            self.container_id = container
            if self.launch_ide:
                print(sshremote.prepare_editor_server(container, editor,
                                                      session_extensions(self.agents, editor, self.config.extensions),
                                                      self._ssh_editor_settings()))
            if self.config.lock_installs:
                print(sshremote.lock_extensions(container, editor))
            for change in sshremote.ensure_ssh_config(sshremote.client_key(self.layout.base)):
                print(f"SSH: {change}")
            if self.launch_ide:
                for change in sshremote.ensure_remote_platform(editor, ssh_host(self.ws_hash)):
                    print(f"{editor.name}: {change}")
        except (sshremote.SSHRemoteError, OSError) as e:
            raise SessionError(f"{editor.name}: {e}") from e

    def _ssh_editor_settings(self) -> dict:
        """
        The editor settings of the devcontainer.json cactus just wrote, as an
        SSH remote's machine settings, and no ports forwarded on their own, as
        with the Dev Containers extensions' portsAttributes: the user forwards
        what they need from the editor's Ports view. With lock_installs, no
        extension update either; VS Code takes that setting (an application
        one) from the user's own settings only, so what holds is the locked
        folder (sshremote.lock_extensions), not this.
        """
        generated = json.loads(self._devcontainer_file().read_text(encoding="utf-8"))
        return {**generated["customizations"]["vscode"]["settings"],
                "remote.portsAttributes": generated.get("portsAttributes", {}),
                "remote.autoForwardPorts": False,
                **({"extensions.autoUpdate": False} if self.config.lock_installs else {})}

    def wait(self) -> None:
        """Block until Ctrl+C, SIGTERM, or the stop request `cactus stop` writes."""
        def on_sigterm(_sig, _frame):
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, on_sigterm)
        stop_request = self.layout.stop_request_file(self.session_id)
        print("\nSession active. Press Ctrl+C to stop.")
        try:
            while True:
                if stop_request.exists():
                    stop_request.unlink(missing_ok=True)
                    break
                if self._channel:
                    self.handle_requests()
                self.handle_alerts()
                self._sync_login()
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            # A second Ctrl+C must not interrupt the teardown.
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            signal.signal(signal.SIGTERM, signal.SIG_IGN)

    def stop(self) -> None:
        """Tear down. Idempotent, and safe after a partial start()."""
        if self._stopped:
            return
        self._stopped = True
        if not self._owns_workspace:  # refused before it started: nothing here is this session's
            return
        print("\nStopping session...")

        # The monitor first: the final report covers what it did not get to.
        for part in (self.monitor, self.budget, self.limits, self._rotator, self._phone):
            if part:
                try:
                    part.stop()
                except Exception as e:  # whatever a watcher's last pass raises, the credential files below still go
                    print(f"Warning: {type(part).__name__} did not stop cleanly: {e}")
        # Credentials and tokens first, under the lock: a renewal still running
        # sees _stopped and writes nothing after this, and nothing below (the
        # login sync reads files the container wrote) can keep them on disk.
        with self._lock:
            delete_credential_files(self.aws_dir)
            remove_git_tokens(self.layout.git_dir(self.session_id))
        print("Credential files deleted.")
        for state in self._states:
            if state.direct and state.credentials:
                print(f"[{state.name}] direct credentials: Cactus cannot revoke them; {direct_validity(state)}.")
        try:
            self._sync_login()  # a refresh in the last second must reach the shared copy
            self._report_git_findings()
            teardown_container(self.workspace_path, self.ws_hash, self.session_dir,
                               recreated=self.editor.recreates_container)
            close_editor_window(self.folder, self.ws_hash, self.editor)
            # Last, with the container gone: nothing can write to the
            # transcripts any more, and everything copied is checked once more.
            self._stop_journal()
            self._finish_clone()
            if self.budget:
                self.budget.final()  # the session's last count, for the UI
        finally:
            # Only now: `cactus stop` waits for this file to go, and a new start
            # on this workspace is refused while it exists. Removed earlier, a
            # start right after the stop reopened the editor on the window that
            # was still closing, and no container came up.
            self.layout.active_file(self.ws_hash).unlink(missing_ok=True)

        self.metadata.end_time = _now()
        if self.metadata.access_key_ids:
            save_metadata(self.metadata, self.session_dir)
            print(f"Session {self.session_id} ended. Metadata: {self.session_dir / 'meta.json'}")
            if self.config.analysis.auto:
                self._schedule_auto_report()
            else:
                # No report runs by default: the command, and how long CloudTrail
                # usually needs before it has anything to say. Nothing more.
                print(f"Activity report: cactus scan {self.session_id} (in ~5 min)")
        elif self.config.no_aws:
            # No credentials on purpose: the record is kept (the git review and
            # "start again" need it). CloudTrail has nothing on the session, but
            # its chat, requests and refused connections can still be reviewed,
            # at once: there is no CloudTrail delay to wait for.
            save_metadata(self.metadata, self.session_dir)
            print(f"Session {self.session_id} ended. Metadata: {self.session_dir / 'meta.json'}")
            if self.config.analysis.auto:
                self._schedule_auto_report(delay=0)
            else:
                print(f"Activity report (the chat and the requests; no AWS credentials): cactus scan {self.session_id}")
        else:  # a start that never got credentials leaves no record
            shutil.rmtree(self.layout.git_dir(self.session_id), ignore_errors=True)
            try:
                self.session_dir.rmdir()
            except OSError:
                pass

    # --- internals ---------------------------------------------------------

    def _own_credentials(self, profiles: list[str]) -> None:
        """
        The `no_role` profiles with no role to assume: no role named for them
        and no role_arn of their own (IAM Identity Center, whose role trusts
        only SSO; credential_process). Their own credentials reach the
        container as they are (`config.direct`), as the only way to use them
        without a cactus role. Read from ~/.aws/config, no AWS call. A session
        policy the start itself names for one of them is refused, since it
        could not apply; the configuration's simply does not, and the plan
        says so before anything is confirmed.

        Raises:
            SessionError: such a policy; a source named without the role it
                would assume (`/n@SOURCE` with no `:ROLE`).
        """
        options = self.metadata.start_options or {}
        for profile in profiles:
            rule = self.config.own_role(profile)
            if rule is None or rule.role or self.config.is_direct(profile):
                continue
            try:
                scoped = botocore.session.Session(profile=profile).get_scoped_config()
            except BotoCoreError:
                continue  # an unknown profile: its own resolution says what is wrong
            if scoped.get("role_arn"):
                continue
            if rule.source:
                raise SessionError(
                    f"profile {profile!r} has no role_arn: name the role {rule.source!r} assumes in its account "
                    f"(-p {profile}:ROLE/n@{rule.source}, or no_role's role), or leave the source out to use the "
                    f"profile's own credentials")
            named = chosen_policies(profile, list(options.get("permissions") or []),
                                    list(options.get("policy_files") or []))
            if named:
                raise SessionError(
                    f"profile {profile!r} has no role to assume (no role_arn: IAM Identity Center or "
                    f"credential_process), so without the cactus role it hands over its own credentials, with no "
                    f"session policy: {', '.join(named)} cannot apply. Leave the policy out, name a role of its "
                    f"account (-p {profile}:ROLE/n@SOURCE), or use the cactus role (no -n, /n).")
            self.config.direct.append(profile)

    def _source_without_its_role(self, profile: str) -> bool:
        """
        True when `profile` is the source of its own `no_role` entry (`-p
        '*:ROLE/n@SOURCE'` matches SOURCE too) and its account has no such
        role: it then only assumes the role for the others and is left out,
        with a message. With the role (an organization that has it in the
        management account too) it is a session profile like the others, on
        that role assumed from itself. Read with the profile's own
        credentials (iam:GetRole) before anything is confirmed; when that
        cannot tell, the profile stays and the AssumeRole decides.
        """
        rule = self.config.own_role(profile)
        if not rule or rule.source != profile or not rule.role or self.config.is_direct(profile):
            return False
        try:
            boto3.Session(profile_name=profile, region_name=self.config.region).client("iam").get_role(
                RoleName=rule.role)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") != "NoSuchEntity":
                return False
            print(f"Left out: {profile}, which assumes {rule.role} for the others: its own account has no such role")
            return True
        except BotoCoreError:
            return False
        return False

    @staticmethod
    def _available_profiles() -> list[str]:
        """Host profiles from ~/.aws/config and ~/.aws/credentials (no AWS call)."""
        try:
            return list(boto3.session.Session().available_profiles)
        except BotoCoreError:
            return []

    def _prepare_profile(self, profile: str, spec: Any, grants: Optional[list[dict[str, Any]]] = None) -> ProfileState:
        boto_session = boto3.Session(profile_name=profile, region_name=self.config.region)
        rule = self.config.own_role(profile)
        own_role = profile_role(profile, rule) if rule else None
        if own_role:  # AssumeRole is made where the profile makes it, or from the source its entry names
            sts = boto3.Session(profile_name=own_role.source, region_name=self.config.region).client("sts")
            external_id = own_role.external_id
        else:
            sts, external_id = boto_session.client("sts"), None
        caller = own_role.source if own_role else profile
        try:
            identity = sts.get_caller_identity()
        except (ClientError, BotoCoreError) as e:
            if _sso_expired(e):
                raise SessionError(f"your AWS SSO session for profile {caller!r} has expired. Run: aws sso login") from e
            raise
        if own_role:
            role_arn = own_role.role_arn
            account_id = role_arn.split(":")[4]
            which = "the profile's own role" if own_role.switched else f"from {own_role.source}"
            print(f"[{profile}] caller: {identity['Arn']}, assuming {role_arn} ({which}; no cactus "
                  f"role: the session policy is the only limit within that role's own permissions)")
        else:
            account_id = self.profile_accounts.get(profile) or identity["Account"]
            role_arn = build_role_arn(account_id, self.config.role_for(profile))
            print(f"[{profile}] caller: {identity['Arn']}")
        host_role = own_role if own_role and not own_role.switched else None

        # iam:GetPolicy is needed only to turn policy *names* into ARNs.
        iam = None
        if any(not r.startswith("arn:") for r in spec.managed):
            iam = (role_session(host_role, self.session_id, self.config.region) if host_role else boto_session).client("iam")
        try:
            policy = resolve_policy(spec, account_id, iam, grants,
                                    self._deny_statements + self._account_deny(account_id))
        except PolicyError as e:
            raise SessionError(f"profile {profile!r}: {e}") from e

        # The session name identifies the session, not the user (see
        # `session_role_name`); who the user is travels as the source identity
        # when STS lets it, and is read back from CloudTrail either way.
        params = AssumeRoleParams(
            role_arn=role_arn,
            session_name=session_role_name(self.session_id),
            policy_arns=policy.managed_arns,
            inline_policy=policy.inline_document or None,
            source_identity=(self.profile_identities[profile] if profile in self.profile_identities
                             else source_identity_for(identity["Arn"])),
            external_id=external_id,
        )
        if params.source_identity is None:
            print(f"  [{profile}] not declaring a source identity: {username_from_arn(identity['Arn'])!r} is not "
                  f"a value STS accepts unchanged, and a truncated or rewritten one would neither be true nor "
                  f"match a trust policy that binds it to the caller. The report will use the AssumeRole event.")
        state = ProfileState(
            name=profile,
            sts=sts,
            account_id=account_id,
            caller_arn=identity["Arn"],
            region=boto_session.region_name or "us-east-1",
            policy=policy,
            params=params,
            host_role=host_role,
        )
        self.metadata.profiles.append(profile)
        self.metadata.accounts.append(account_id)
        self.metadata.roles[profile] = params.role_arn
        self.metadata.regions[profile] = state.region
        self.metadata.session_policies[profile] = policy.to_dict()
        return state

    @staticmethod
    def _direct_session(profile: str, region: Optional[str]) -> Any:
        """A new boto3 session on a direct profile: its credentials resolved afresh, as any AWS tool would."""
        return boto3.Session(profile_name=profile, region_name=region)

    def _prepare_direct(self, profile: str) -> ProfileState:
        """
        `direct` (discouraged): the profile's own credentials - an IAM
        Identity Center permission set's, a role_arn profile's, a
        credential_process's - resolved on the host and delivered as they
        are. The one exception to session-policy-narrowed credentials,
        chosen by the user for an account without a cactus role or an
        administrator role to assume: no role is assumed, so there is no
        session policy, nothing to grant and nothing to revoke. Only
        expiring credentials are delivered (profile_credentials refuses
        long-term keys). Nothing is issued here; `_assume` resolves them.
        """
        boto_session = self._direct_session(profile, self.config.region)
        try:
            identity = boto_session.client("sts").get_caller_identity()
        except (ClientError, BotoCoreError) as e:
            if _sso_expired(e):
                raise SessionError(f"your AWS SSO session for profile {profile!r} has expired. Run: aws sso login") from e
            raise
        print(f"[{profile}] caller: {identity['Arn']}, DIRECT: these credentials reach the container as they are "
              f"(no role assumed, no session policy)")
        state = ProfileState(
            name=profile, sts=None, account_id=identity["Account"], caller_arn=identity["Arn"],
            region=boto_session.region_name or "us-east-1",
            policy=ResolvedPolicy(managed_arns=[], inline_document="", deny_statements=[]),
            params=AssumeRoleParams(role_arn=identity["Arn"], session_name=""),
            direct=True,
        )
        self.metadata.profiles.append(profile)
        self.metadata.accounts.append(state.account_id)
        self.metadata.roles[profile] = identity["Arn"]
        self.metadata.regions[profile] = state.region
        self.metadata.direct.append(profile)
        return state

    def _refresh_direct(self, state: ProfileState) -> bool:
        """
        A direct profile's credentials, resolved again from a new session (an
        SSO permission set's are fetched again with the host's SSO login).
        False when they are the ones the container already has.
        """
        try:
            credentials = profile_credentials(self._direct_session(state.name, self.config.region))
        except ValueError as e:
            raise SessionError(f"profile {state.name!r} (direct): {e}") from e
        if state.credentials and credentials.access_key_id == state.credentials.access_key_id:
            return False
        state.credentials = credentials
        self.metadata.access_key_ids.append(credentials.access_key_id)
        self.metadata.access_keys.setdefault(state.name, []).append(credentials.access_key_id)
        self.metadata.source_identities[state.name] = None
        self.metadata.caller_arns[state.name] = state.caller_arn
        print(f"  [{state.name}] direct credentials obtained, expire at {credentials.expiration} (cannot be revoked)")
        return True

    def _guard_broad_profiles(self) -> None:
        """
        What each profile's role allows and denies on its own, read before any
        credentials are issued, and the session's denies that follow:

        - a role whose effective permissions (session policy AND role) include
          IAM escalation actions (iam:PassRole, iam:CreateRole, policy
          rewrites; an AdministratorAccess session on an AdministratorAccess
          role, typically) gets the `medium` guard offered, and in any case a
          deny on changing that same role (escalation.role_protection_deny):
          rewriting it would drop its own denies or the revocation entries;
        - the `sts:AssumeRole*` deny is left out only where the role denies
          both assuming roles and changes to itself (the role template does:
          templates/cactus-agent-role.yaml), so it costs no room in the session
          policy for nothing. A profile's own role (`no_role`) always keeps it.

        On the terminal the user is asked about `medium` (default yes);
        without one (the Web UI, --yes) it is applied, and recorded in
        meta.json so the UI can show it. A level chosen for this session (`-g`,
        or the Web UI's slider) is the user's own decision and is left alone:
        they were told what the session can do before it started, and `-g off`
        means off; the role's protection is added all the same. A check that
        cannot run (no IAM permission on the host profile) is reported and
        changes nothing: every session keeps the AssumeRole deny then.
        """
        chosen = bool((self.metadata.start_options or {}).get("escalation_guard"))
        level = self.config.escalation_guard.session_level
        broad: dict[str, list[str]] = {}
        self_denies: dict[str, set[str]] = {}
        guarded = [s for s in self._states if not s.direct]  # a direct profile has no session policy to deny in
        for state in guarded:
            # Two checks, each a safety net on its own: neither may stop a start.
            try:
                self_denies[state.name] = role_self_denies(self._iam_client(state), state.params.role_arn)
            except Exception as e:
                print(f"  [{state.name}] could not read what the role denies on its own ({e!r}); "
                      f"the sts:AssumeRole* deny stays in the session policy.")
            try:
                actions = effective_escalation_actions(self._iam_client(state), state.policy, state.params.role_arn)
            except Exception as e:
                print(f"  [{state.name}] could not check the effective IAM permissions ({e!r}); "
                      f"the escalation guard stays {level}.")
                continue
            if actions:
                broad[state.name] = actions
        raised = False
        if broad and not chosen and ESCALATION_LEVELS_ORDER.index(level) < ESCALATION_LEVELS_ORDER.index("medium"):
            print("\nThese profiles can escalate their own privileges (allowed by both the session policy and the role):")
            for profile, actions in broad.items():
                print(f"  {profile}: {', '.join(actions)}")
            raised = self._confirm("Enable escalation guard medium on them (no iam:PassRole, no role creation, "
                                   "no policy rewrite)?", default=True)
            if not raised:
                print("Escalation guard left as configured; the roles themselves cannot be changed by the session.")
        medium = inline_deny_statements("medium", enabled=True)
        for state in guarded:
            deny = [*medium, *self._account_deny(state.account_id)] if raised and state.name in broad \
                else list(state.policy.deny_statements)
            denied = self_denies.get(state.name)
            role_kept = denied is not None and set(ROLE_PROTECTION_CHECKED) <= denied
            if role_kept:
                self._role_kept.add(state.name)
            if denied is not None and "sts:AssumeRole" in denied and role_kept \
                    and not self.config.uses_profile_role(state.name):
                deny = [d for d in deny if d.get("Sid") != ASSUME_ROLE_DENY_SID]
            if state.name in broad and not role_kept and guard_level(deny) != "medium" and guard_level(deny) != "high":
                deny = [*deny, role_protection_deny(state.params.role_arn)]
            if deny == state.policy.deny_statements:
                continue
            try:
                state.policy = replace(state.policy, deny_statements=deny).with_grants(state.policy.grants)
            except PolicyError as e:
                raise SessionError(f"profile {state.name!r}: the session's denies do not fit ({e})") from e
            state.params.inline_policy = state.policy.inline_document or None
            self.metadata.session_policies[state.name] = state.policy.to_dict()
        if raised:
            self.metadata.guard_raised = broad
            print(f"Escalation guard medium enabled on: {', '.join(broad)}")

    def _account_deny(self, account_id: str) -> list[dict[str, Any]]:
        """
        The denies after the guard's: the exfiltration guard's (written for the
        profile's account), the remote instances' (`extra_deny`) and, with
        mcp_only, the one that leaves AWS only to the AWS MCP Server.
        """
        own = exfiltration_deny(account_id, self.config.exfiltration_guard)
        return [*own, *self.extra_deny.get(account_id, []), *([MCP_ONLY_DENY] if self.config.mcp_only else [])]

    def _confirm(self, question: str, default: bool = False) -> bool:
        if self.assume_yes:
            return True
        try:
            answer = input(f"\n{question} {'[Y/n]' if default else '[y/N]'} ").strip().lower()
        except EOFError:
            raise SessionError("no terminal to confirm the policies on; pass --yes to skip the prompt") from None
        return answer in ("y", "yes") or (default and not answer)

    def _assume(self, state: ProfileState) -> bool:
        """
        AssumeRole for one profile, asking STS to stamp the caller's identity on
        the session. True when new credentials were issued (a direct profile's
        may be unchanged: `_refresh_direct`).

        A source identity is the only part of a session's identity that the
        session itself cannot choose, so it is worth asking for; but setting one
        needs `sts:SetSourceIdentity` in the role's trust policy. Where it is
        missing the request is refused with a message naming the action, and the
        session is created without it - the report then falls back to the
        AssumeRole event in CloudTrail, which is just as trustworthy
        (identity.py). The attempt is made once per profile: after the first
        refusal the parameter is dropped for good, so renewals and grants do not
        pay for it again.
        """
        if state.direct:
            return self._refresh_direct(state)
        try:
            state.credentials = assume_role(state.sts, state.params)
        except ClientError as e:
            if not (state.params.source_identity and is_source_identity_denied(e)):
                raise
            if not state.source_identity_refused:
                state.source_identity_refused = True
                print(f"  [{state.name}] sts:SetSourceIdentity was refused on {state.params.role_arn}; "
                      f"continuing without a source identity. The report identifies the user from the "
                      f"AssumeRole event in CloudTrail instead.\n"
                      f"    The usual cause is not a missing permission but a trust policy that grants "
                      f"sts:SetSourceIdentity in a statement conditioned on sts:RoleSessionName: that key is "
                      f"absent when AWS authorises SetSourceIdentity, so the condition is false and the grant "
                      f"does not apply - while plain AssumeRole, where the key is present, keeps working. "
                      f"Put sts:SetSourceIdentity in its own statement (templates/cactus-agent-role.yaml does; "
                      f"see docs/aws-setup.md, Design notes).")
            state.params.source_identity = None
            state.credentials = assume_role(state.sts, state.params)

        self.metadata.access_key_ids.append(state.credentials.access_key_id)
        self.metadata.access_keys.setdefault(state.name, []).append(state.credentials.access_key_id)
        self.metadata.source_identities[state.name] = state.credentials.source_identity
        self.metadata.caller_arns[state.name] = state.caller_arn
        size = state.credentials.packed_policy_size
        if size is not None and size >= PACKED_SIZE_WARN_PERCENT:
            print(f"  Warning [{state.name}]: session policy uses {size}% of the packed size limit")
        stamped = f", source identity {state.credentials.source_identity}" if state.credentials.source_identity else ""
        print(f"  [{state.name}] credentials obtained, expire at {state.credentials.expiration}{stamped}")
        return True

    def _write_credentials(self) -> None:
        if self._stopped:
            return  # a renewal that finished after stop() deleted the files must not bring them back
        model_access = None
        if self._agent_profile:
            write_credential_file(self._agent_profile.credentials, self.aws_dir / f"{self._agent_profile.name}.json")
            model_access = (self._agent_profile.name, self._agent_profile.region)
        if self.credentials_revoked:
            return  # revoked: the session's files stay deleted, whatever renews
        for state in self._states:
            write_credential_file(state.credentials, self.aws_dir / f"{state.name}.json")
        if self._states or model_access:
            write_aws_config([s.name for s in self._states], self.aws_dir, self.config.default_profile, model_access,
                             regions={s.name: s.region for s in self._states})

    def _expirations(self) -> list[datetime]:
        """What the rotator renews: the session's profiles (until revoked) and the agent's Bedrock profile."""
        states = [] if self.credentials_revoked else self._states
        return [s.credentials.expiration for s in states] + ([self._agent_profile.credentials.expiration] if self._agent_profile else [])

    def _start_rotation(self) -> None:
        profiles = [s.name for s in self._states] + ([self._agent_profile.name] if self._agent_profile else [])
        watch = LoginWatch(profiles=profiles, config=lambda: botocore.session.get_session().full_config,
                           warn=self._login_ending, renewed=self._login_renewed,
                           botocore_session=lambda name: botocore.session.Session(profile=name))
        self._rotator = CredentialRotator(
            renew=self._renew_credentials,
            expiration=min(self._expirations()),
            renewal_threshold=self.config.debug_renewal_seconds or DEFAULT_RENEWAL_THRESHOLD,
            on_tick=watch.check,
        )
        self._rotator.start()

    def _login_ending(self, profiles: list[str], command: str, expires_at: datetime) -> None:
        """LoginWatch: the SSO login behind these profiles ends within half an hour."""
        if self._stopped:
            return
        if self.credentials_revoked:  # only the agent's own profile is still renewed
            profiles = [p for p in profiles if self._agent_profile and p == self._agent_profile.name]
            if not profiles:
                return
        minutes = max(0, int((expires_at - datetime.now(timezone.utc)).total_seconds() // 60))
        local = expires_at.astimezone().strftime("%H:%M")
        title = f"AWS SSO login for {', '.join(profiles)} ends in {minutes} min ({local})"
        print(f"\n{title}. Run `{command}`: the session's credentials are renewed as soon as you do; "
              f"otherwise they stop renewing and lapse within the hour"
              f"{' (direct profiles: when their own credentials expire)' if set(profiles) & set(self.metadata.direct) else ''}.")
        publish(Notification(session_id=self.session_id, severity="medium", kind="login", title=title,
                             reasons=[f"Run: {command}", "The session's credentials are renewed as soon as you do."],
                             workspace=self.workspace_path), self.layout.notifications)

    def _login_renewed(self, profiles: list[str]) -> None:
        """LoginWatch: the user signed in again; renew these profiles' credentials now, not in up to 45 minutes."""
        renewed: list[str] = []
        with self._lock:
            if self._stopped:
                return
            items: list[Any] = [s for s in ([] if self.credentials_revoked else self._states) if s.name in profiles]
            if self._agent_profile and self._agent_profile.name in profiles:
                items.append(self._agent_profile)
            for item in items:
                try:  # as in _renew_credentials: one failure must not keep the others' credentials off disk
                    if item is self._agent_profile:
                        if self._renew_agent_profile():
                            renewed.append(item.name)
                    elif self._assume(item):
                        renewed.append(item.name)
                except Exception as e:
                    print(f"\nCannot renew credentials for {item.name}: {e}")
            if not renewed:
                return
            save_metadata(self.metadata, self.session_dir)
            self._write_credentials()
        print(f"\nAWS SSO login renewed for {', '.join(renewed)}: the session's credentials were rotated.")
        publish(Notification(session_id=self.session_id, severity="info", kind="login",
                             title=f"AWS SSO login renewed for {', '.join(renewed)}",
                             reasons=["The session's credentials were rotated."], workspace=self.workspace_path),
                self.layout.notifications)

    def _start_agent_profile(self) -> None:
        """
        auth `bedrock`: the host profile prepared for the agent, copied into
        the container's AWS config; the managed settings that point the agent
        at it are written with the others (_write_managed, agents.py).

        Everything on the AWS side (the identity's permissions, model access,
        the Marketplace subscription, Anthropic's use-case form) is the user's,
        done beforehand: nothing is assumed, enabled or subscribed here. The
        profile is resolved on the host to its temporary credentials, which
        alone reach the container; its configuration, SSO cache and keys do
        not. Renewed with the session's profiles; deleted at stop.
        """
        if not self.config.auth.bedrock or not self.agents:  # the editor's own AI has its own sign-in
            return
        auth = self.config.auth
        boto_session = boto3.Session(profile_name=auth.agent_profile, region_name=auth.region)
        region = auth.region or boto_session.region_name or self.config.region or "us-east-1"
        try:
            credentials = profile_credentials(boto_session)
            identity = boto_session.client("sts", region_name=region).get_caller_identity()
        except ValueError as e:
            raise SessionError(f"auth.agent_profile {auth.agent_profile!r}: {e}") from e
        except (ClientError, BotoCoreError) as e:
            if _sso_expired(e):
                raise SessionError(f"your AWS SSO session for profile {auth.agent_profile!r} has expired. "
                                   f"Run: aws sso login --profile {auth.agent_profile}") from e
            raise SessionError(f"auth.agent_profile {auth.agent_profile!r}: {e}") from e
        self._agent_profile = AgentProfile(name=auth.agent_profile, boto_session=boto_session, region=region,
                                           credentials=credentials)
        self.metadata.agent_auth.update({"profile": auth.agent_profile, "caller_arn": identity["Arn"],
                                         "account_id": identity["Account"], "region": region, "model": auth.model,
                                         "access_keys": [credentials.access_key_id]})
        self.layout.ensure_dirs(self.aws_dir)
        print(f"{agents_title(self.agents)} on Amazon Bedrock: profile {auth.agent_profile} ({identity['Arn']}) in {region}, "
              f"copied into the container with its temporary credentials, renewed with the session.")

    def _renew_agent_profile(self) -> bool:
        """Fresh credentials of the agent's profile, if botocore refreshed them; False when they are unchanged."""
        credentials = profile_credentials(self._agent_profile.boto_session)
        if credentials.access_key_id == self._agent_profile.credentials.access_key_id:
            return False
        self._agent_profile.credentials = credentials
        self.metadata.agent_auth.setdefault("access_keys", []).append(credentials.access_key_id)
        return True

    def _renew_credentials(self) -> Optional[datetime]:
        """
        Rotator callback: renew every profile close to expiration. Returns the
        earliest expiration across profiles, so a profile whose renewal failed
        is retried on the next tick while the others are left alone.
        """
        threshold = self.config.debug_renewal_seconds or DEFAULT_RENEWAL_THRESHOLD
        now = time.time()
        renewed = False
        with self._lock:
            due = [s for s in ([] if self.credentials_revoked else self._states)
                   if now >= s.credentials.expiration.timestamp() - threshold]
            if self._agent_profile and now >= self._agent_profile.credentials.expiration.timestamp() - threshold:
                due.append(self._agent_profile)
            for item in due:
                try:
                    if item is self._agent_profile:
                        renewed = self._renew_agent_profile() or renewed
                    else:
                        renewed = self._assume(item) or renewed
                except Exception as e:  # botocore raises RuntimeError too: one failure must not lose the others' renewal
                    if _sso_expired(e):
                        print(f"\nCannot renew credentials for {item.name}: your AWS SSO session has expired.")
                        print("Run `aws sso login` in another terminal; renewal is retried automatically.")
                    else:
                        print(f"\nCannot renew credentials for {item.name}: {e}")

            if not renewed:
                return None
            save_metadata(self.metadata, self.session_dir)
            self._write_credentials()
            return min(self._expirations())

    @property
    def ai_title(self) -> str:
        """Who the session's rules are for, as the text says it: the agents, or the editor's own AI."""
        return agents_title(self.agents) if self.agents else f"{self.editor.name}'s own AI"

    def _logins(self) -> list[LoginOwner]:
        """The logins this session shares: each agent's with `auth: login`, and the editor's own AI's (Kiro)."""
        owners: list[LoginOwner] = [] if self.config.auth.bedrock else list(self.agents)
        return owners + ([self._editor_login] if self._editor_login else [])

    def _shared_login(self, agent: LoginOwner) -> Path:
        """
        A login shared between workspaces (claude-auth/.credentials.json,
        codex-auth/auth.json, kiro-auth/kiro-auth-token.json).
        """
        return self.layout.agent_auth(agent) / agent.login_file

    def _adopt_login(self, agent: LoginOwner) -> None:  # an agent's with auth `login`, or the editor's
        """The newest login among the workspaces' copies and the host's own becomes the shared one; see login.py."""
        try:
            adopted = refresh_shared_login(self._shared_login(agent), self.layout.workspaces, agent)
        except Exception as e:  # the workspaces' copies were written by containers: never fatal
            print(f"Warning: cannot refresh the shared {agent.title} login: {e}")
            return
        if adopted:
            print(f"{agent.title} login: using the newer one found at {adopted}")

    def _sync_login(self) -> None:
        """
        Keep each shared login and this workspace's copy equal (newest wins);
        see login.py. With `auth: bedrock` the agents have no sign-in of
        their own, so none of theirs is copied into the workspace.
        """
        for agent in self._logins():
            try:
                sync_login(self._shared_login(agent),
                           self.layout.agent_data_dir(self.ws_hash, agent) / agent.login_file, agent)
            except Exception as e:  # the copy was written by the container: whatever is in it, never fatal
                if agent.name not in self._login_warned:
                    self._login_warned.add(agent.name)
                    print(f"\nWarning: cannot sync the {agent.title} login with {self._shared_login(agent).parent}: {e}")

    # --- the agent's managed directory, cactus-perm, the journal -----------

    def _write_managed(self) -> None:
        """
        The agent's managed files (agents.py): the session's instructions
        (ask_access, or mcp_only's way to AWS alone), the journal's hooks,
        Bedrock, the MCP servers. Rewritten when a grant changes the table of
        permissions.
        """
        instructions = editor_instructions = None
        budget = budget_context(self.config.budget, self.agents, self.config.analysis.monitor_minutes,
                                aws=not self.config.no_aws)
        if self.config.ask_access and not self.config.no_aws:
            instructions = editor_instructions = render_context(
                self.session_id, self._states, self.config.default_profile, self.grants,
                git_remotes=self.git.remotes, egress_hosts=self.egress.allow if self.egress else None,
                agent_profile=self.config.auth.agent_profile, agent_title=self.ai_title, budget=budget,
                allowed_tools=self.config.session_allowed_tools,
                push_branches=self.config.git.push_branches if self.clone else None, aws_mcp=self.config.aws_mcp)
        elif self.config.aws_mcp:
            # No permission requests, so none of the AWS rules above: only the way to AWS.
            instructions = "\n".join([f"# Session {self.session_id}", "", "## AWS access", "",
                                      *aws_mcp_lines([s.name for s in self._states]), ""])
        elif self.config.no_aws and budget:
            # No AWS rules to give, but the token budget is checked all the
            # same: the agents are told it. Only theirs: without AWS the
            # budget is tokens only, which the editor's own AI does not
            # record, and its files are mounted only with requests on.
            instructions = render_budget_context(self.session_id, budget)
        if self._read_only:
            instructions = "\n".join([instructions or f"# Session {self.session_id}",
                                      *read_only_lines([target for _host, target in self._read_only])])
        if self.extra_context:
            instructions = "\n".join([instructions or f"# Session {self.session_id}", *self.extra_context])
        self.instructions_text = instructions
        bedrock = None
        if self._agent_profile:
            bedrock = BedrockAccess(self._agent_profile.name, self._agent_profile.region, self.config.auth.model)
        servers = self._mcp_servers()
        context_dir = self.layout.context_dir(self.session_id)
        self.layout.ensure_dirs(context_dir)
        # One directory for every agent, mounted as each one's managed directory:
        # their files have different names (agents.py).
        for agent in self.agents:
            for name, content in managed_files(agent, instructions, bedrock,
                                               allowed_tools=self.config.session_allowed_tools,
                                               choice=self.config.models.get(agent.name),
                                               lock_installs=self.config.lock_installs,
                                               mcp_servers=servers).items():
                # The container user is mapped to the host user, like the credential files.
                atomic_write(context_dir / name, content, 0o600)
        # And the editor's own AI (Kiro's, Cursor's), with or without an agent next to it:
        # each file is a mount of its own, which a rename would leave behind.
        for name, content in editor_ai_files(self.editor.key, editor_instructions,
                                             lock_installs=self.config.lock_installs,
                                             mcp_servers=servers).values():
            write_in_place(context_dir / name, content, 0o600)

    def _mcp_servers(self) -> list[McpServer]:
        """The config's MCP servers and, with mcp_only, the AWS MCP Server on the session's profiles."""
        if not self.config.aws_mcp or not self._states:
            return list(self.config.mcp_servers)
        return [*self.config.mcp_servers, aws_mcp_server([s.name for s in self._states], self._states[0].region)]

    @staticmethod
    def _journal_event(event: dict[str, Any]) -> None:
        """A tool call refused by allowed_tools: said where the session runs (tamper events are the analysis's)."""
        if event.get("kind") == "refused":
            print(f"\nTool call refused (allowed_tools): {clean_text(str(event.get('tool_name') or '(unnamed)'))[:200]}")

    def _open_record_channel(self) -> None:
        """cactus-record, the agents' hook command, copied where the container mounts it read-only."""
        bin_dir = self.layout.bin_dir(self.session_id)
        self.layout.ensure_dirs(bin_dir)
        command = bin_dir / RECORD_COMMAND_NAME
        shutil.copyfile(CONTAINER_BIN_DIR / RECORD_COMMAND_NAME, command)
        try:
            command.chmod(0o755)
        except (OSError, NotImplementedError):
            pass

    def _start_journal(self) -> None:
        """The host's copy of the chat (journal.py), from before the container starts."""
        self.journal = Journal(
            [(agent, self.layout.agent_data_dir(self.ws_hash, agent)) for agent in self.agents],
            self.layout.journal_dir(self.session_id),
            self.layout.record_dir(self.session_id), self.layout.record_ack_dir(self.session_id),
            on_event=self._journal_event, allowed_tools=self.config.session_allowed_tools, gate=self.tool_gate)
        if self.config.session_allowed_tools is not None:
            print(f"Allowed tools: {', '.join(self.config.session_allowed_tools) or 'none'}; any other tool call is "
                  "refused before it runs.")
        self.journal.baseline()
        self.journal.start()
        print(f"Chat journal: every prompt and tool call is recorded on the host before it runs, and the "
              f"transcripts are copied to {self.layout.journal_dir(self.session_id)} (the container cannot reach it).")

    def _stop_journal(self) -> None:
        if not self.journal:
            return
        # A transcript changed after it was copied is not raised here: agents
        # rewrite and compact their own history, and the AI analysis (when it
        # is on) weighs what the change took away (journal.py).
        summary = self.journal.stop()
        self.metadata.journal = {"dir": str(self.layout.journal_dir(self.session_id)), **summary.to_dict()}

    # --- live monitoring ---------------------------------------------------

    def _start_monitor(self) -> None:
        """analysis.monitor_minutes: triage the new activity every N minutes (monitor.py)."""
        minutes = self.config.analysis.monitor_minutes
        if not minutes:
            return
        self.monitor = Monitor(self, minutes, self._alerts.put)
        self.monitor.start()
        model = "Amazon Nova Micro" if self.config.analysis.bedrock else "Claude Haiku in the analysis sandbox"
        print(f"Live monitoring: every {minutes} min, windows with AWS activity, permission requests or refused "
              f"connections are checked by {model}, and the git files your machine would run by Cactus itself; "
              f"you are alerted only on anomalies.")

    def _start_budget(self) -> None:
        """budget: count the agents' tokens every minute, and the AWS spend the monitor estimates (budget.py)."""
        budget = self.config.budget
        if not budget.enabled:
            return
        self.budget = BudgetWatch(self, self._alerts.put)
        self.budget.start()
        parts = []
        if budget.agent_tokens is not None and not self.agents:
            print(f"Budget: budget.agent_tokens counts nothing in this session: {self.ai_title} records no token use.")
        elif budget.agent_tokens is not None:
            parts.append(f"{budget.agent_tokens:,} agent tokens")
        if budget.aws_usd is not None:
            if self.budget.aws_checked:
                parts.append(f"${budget.aws_usd:,.2f} of AWS spend, estimated by the live monitor")
            elif self.config.no_aws:
                print("Budget: budget.aws_usd does not apply, this session has no AWS access.")
            else:
                print("Budget: budget.aws_usd is not checked in this session: the AWS spend is estimated by live "
                      "monitoring, which is off (analysis.monitor_minutes, --scan every=).")
        if parts:
            then = ("the session stops (tokens) or loses its AWS credentials (AWS)" if budget.enforce
                    else "you are alerted and decide")
            print(f"Budget: {' and '.join(parts)}; over it, {then}.")
        if self.budget.aws_checked:
            # Said when it is turned on, not only in the documentation: the figure is easy to over-trust.
            print("Budget: the AWS spend is an approximate estimate at on-demand list prices, from the session's own "
                  "management events in CloudTrail (in its profiles' regions and us-east-1): the resources agents "
                  "start most are priced from the AWS Price List, the rest by the monitor's model. It misses data events "
                  "(S3 objects, Lambda invocations, DynamoDB items...), usage billed without a call (data transfer, "
                  "storage over time, requests), resources other services start for you, discounts and the free "
                  "tier. Check the AWS Billing console; limits that must hold belong in AWS Budgets or a spend limit "
                  "(docs/budget.md#what-the-aws-estimate-does-not-see).")

    def _start_limits(self) -> None:
        """The agents' usage limits: told, and resumed when they reset, by the user's leave or resume.local."""
        own = not self.agents and self.editor.key in ("kiro", "cursor")
        if not self.watch_limits or self.config.auth.bedrock or \
                not (own or any(a.name in ("claude-code", "codex") for a in self.agents)):
            return
        self.limits = LimitWatch(self, self._alerts.put)
        self.limits.start()
        if own:
            # Nothing tells cactus the editor's AI reached its limit; its CLI, used in the container, can be resumed.
            print(f"Usage limits: {self.editor.name}'s own AI is not watched. If you use its CLI in the container, "
                  f"cactus start --continue {self.workspace_path} --at TIME carries its latest conversation on then.")
            return
        print("Usage limits: when the agent reaches its plan's limit you are told"
              + (", and it resumes by itself when the limit resets (resume.local)." if self.config.resume.local
                 else ", and asked whether to resume it when the limit resets."))

    def _start_phone(self) -> None:
        """channel.notify: what this session publishes, and the requests waiting here, on the mobile device too."""
        channel = self.config.channel
        if not (channel.enabled and channel.notify):
            return
        try:
            messenger = connect_channel(channel.type, ChannelStore(self.layout.channel))
        except ChannelError as e:
            print(f"Channel: {e}; notifications stay on this computer.")
            return
        self._phone = NotificationForwarder(
            messenger, self.layout.notifications, self.session_id,
            self.layout.requests_dir(self.session_id) if self._channel else None, self.workspace_path)
        self._phone.start()
        print(f"Channel: this session's notifications go to {messenger.title} too (answers stay on this computer).")

    def request_stop(self) -> None:
        """Ask this session to stop, as `cactus stop` does: the terminal's loop, or the Web UI's server, sees it."""
        atomic_write(self.layout.stop_request_file(self.session_id), "", 0o600)

    def drain_alerts(self) -> list[Notification]:
        """The monitor's alerts not shown yet (the terminal and the UI each take them from here)."""
        alerts = []
        while True:
            try:
                alerts.append(self._alerts.get_nowait())
            except queue.Empty:
                return alerts

    def handle_alerts(self, prompt_input=input) -> int:
        """
        The terminal's side of an alert: show it, and offer to revoke the
        session's AWS credentials (the container keeps running). Never
        decides for the user: no terminal, or --yes, means only the message.
        """
        alerts = self.drain_alerts()
        for alert in alerts:
            print(desktop_hint(alert))
        limits = [a for a in alerts if a.kind == "limit" and "resume" in a.actions]
        if limits and self.limits and not self.assume_yes:
            self._offer_resume(limits[-1], prompt_input)
        alerts = [a for a in alerts if a.kind not in ("limit", "resume")]
        # A budget alert offers what it names (budget.py); the monitor's, the revocation.
        offered = {action for a in alerts if a.kind == "budget" for action in a.actions}
        if offered and not self.assume_yes:
            self._offer_budget_actions(offered, prompt_input)
            return len(alerts)
        monitor = [a for a in alerts if a.kind != "budget"]
        if monitor and self._states and not self.credentials_revoked and not self.assume_yes:
            try:
                answer = prompt_input("Revoke this session's AWS credentials now? The container keeps running. [y/N] ")
            except EOFError:
                answer = ""
            if answer.strip().lower() in ("y", "yes"):
                for warning in self.revoke_credentials():
                    print(f"  Warning: {warning}")
        return len(alerts)

    def _offer_resume(self, alert: Notification, prompt_input) -> None:
        """An agent at its usage limit: resume it when the limit resets, at another time, or not. The user decides."""
        from .limits import hhmm, parse_when

        try:
            at = datetime.fromisoformat(str(alert.details.get("resume_at")))
        except ValueError:
            at = None
        when = hhmm(at) if at else "a time you give"
        try:
            answer = prompt_input(f"Resume the agent at {when}? [Enter: yes, a time like 18:30 or +2h, n: no] ")
        except EOFError:
            answer = "n"
        answer = answer.strip().lower()
        if answer in ("n", "no"):
            print("Not resumed: the Web UI and VS Code can still set it.")
            return
        try:
            moment = at if (answer in ("", "y", "yes") and at) else parse_when(answer)
        except ValueError as e:
            print(f"Not resumed: {e}.")
            return
        self.limits.schedule(moment, "user")

    def _offer_budget_actions(self, actions: set[str], prompt_input) -> None:
        """A session over its budget: stop it, revoke its AWS credentials, or carry on. The user decides."""
        revoke = "revoke" in actions and self._states and not self.credentials_revoked
        choices = "[s] stop the session" + (", [r] revoke its AWS credentials" if revoke else "")
        try:
            answer = prompt_input(f"Over budget: {choices}, or Enter to carry on: ").strip().lower()
        except EOFError:
            answer = ""
        if answer in ("s", "stop"):
            self.request_stop()
        elif revoke and answer in ("r", "revoke"):
            for warning in self.revoke_credentials():
                print(f"  Warning: {warning}")

    def _prepare_network(self) -> None:
        """
        The workspace's own Docker network and, with `egress: allowlist`, the
        proxy that is its only way out (egress.py). An allowlist session never
        falls back to an open network: when the internal network or the proxy
        cannot be set up, the start stops.
        """
        allowlist = self.config.egress.allowlist
        if ensure_network(self.network, internal=allowlist):
            print(f"Network: {self.network}" + (" (internal: no way out but the egress proxy)" if allowlist else ""))
        elif allowlist:
            raise SessionError(
                f"egress allowlist: cannot create the internal network {self.network}. Is Docker running? "
                f"A container of an earlier session may still be attached: cactus stop {self.workspace_path}")
        else:
            wanted, self.network = self.network, None
            message = ("could not create a Docker network: the container uses Docker's default bridge, where "
                       "the other containers on it, other sessions' included, can reach its ports (the "
                       "editor's server and the agent's IDE connection among them).")
            print(f"Warning: {message}")
            publish(Notification(session_id=self.session_id, severity="medium", kind="network",
                                 title="The session runs on Docker's shared network",
                                 reasons=[message, f"Stop the session and start it again once {wanted} can be created "
                                          f"(docker network ls: Docker may have run out of address pools)."],
                                 workspace=self.workspace_path),
                    self.layout.notifications)
            return
        if not allowlist:
            return
        # Hosts the user approved for this workspace in earlier sessions (`a` to a network request).
        approved = saved_hosts(self.layout.workspace_egress_file(self.ws_hash))
        try:
            self.egress = start_proxy(self.ws_hash, self.network, egress_policy(self.config, approved),
                                      self.layout.egress_dir(self.session_id))
        except EgressError as e:
            raise SessionError(f"egress allowlist: {e}") from e
        self.metadata.egress = self.egress.to_dict()
        if approved:
            print(f"Egress: approved for this workspace earlier: {', '.join(approved)} "
                  f"({self.layout.workspace_egress_file(self.ws_hash)})")
        model = ("" if not self.agents else "Bedrock, " if self.config.auth.bedrock
                 else f"{agents_title(self.agents)} sign-in and API, ")
        ai = " (and its own AI)" if self.editor.own_ai else ""
        print(f"Egress: allowlist through {self.egress.name}: AWS, {model}{self.editor.name}{ai}"
              f"{', package registries' if self.config.egress.packages else ''}"
              f"{', ' + ', '.join(self.config.egress.allow + self.config.git.hosts) if self.config.egress.allow or self.config.git.hosts else ''}. "
              f"Refusals are logged to {self.egress.log_file}")

    def _prepare_clone(self) -> None:
        """
        git.clone: copy the workspace's repository for the session; the copy
        is the folder the container and the editor open (gitclone.py).
        """
        destination = self.layout.clones / f"{self.ws_hash}-{self.session_id}" / Path(self.workspace_path).name
        try:
            self.clone = create_clone(Path(self.workspace_path), destination)
        except CloneError as e:
            raise SessionError(f"git.clone: {e}") from e
        self.folder = str(destination)
        check_workspace_location(destination.resolve(), Path.home().resolve())
        print(f"Git clone mode: the container works on a copy, {destination} (at {self.clone.head[:12]}"
              f"{', branch ' + self.clone.branch if self.clone.branch else ''}); your workspace is not mounted. "
              f"Branches come back only when you approve them: {', '.join(self.config.git.push_branches)}.")
        for note in self.clone.notes:
            print(f"  Note: {note}")
        if not self.config.ask_access or self.config.no_aws:
            print("  Warning: without cactus-perm in the container (ask_access, AWS access) the agent cannot ask "
                  "for a push; its branches are saved in your repository when the session ends.")

    def _finish_clone(self) -> None:
        """The copy's branches saved under refs/cactus/<session id>/ in the workspace's repository; the copy deleted."""
        if self.clone is None:
            return
        clone, self.clone = self.clone, None
        for _request, fetched in self._pushes.values():  # asked for, never answered
            drop_incoming(clone, fetched)
        try:
            saved = finish_clone(clone, self.session_id)
        except CloneError as e:
            print(f"Warning: the branches of the copy could not be saved ({e}); the copy was deleted.")
            return
        if saved:
            print(f"Git clone mode: {len(saved)} branch(es) of the session saved in {clone.source}: "
                  f"{', '.join(saved)} (git log <ref>; delete with git update-ref -d <ref>).")
        self.metadata.git = {**(self.metadata.git or {}), "saved_refs": saved}

    def _prepare_git(self) -> None:
        """
        The container's git config, and its HTTPS tokens when `git.credentials`
        names any (gitaccess.py). Tokens are read here, before any AWS call, so
        a broken token file stops the start.
        """
        try:
            self.git = prepare_git(self.config.git, self.layout.git_dir(self.session_id))
        except (GitAccessError, OSError) as e:
            raise SessionError(f"git: {e}") from e
        self.metadata.git = {**self.git.to_dict(), **({"clone": self.clone.to_dict()} if self.clone else {})}
        print(self.git.describe())
        self._warn_shared_remotes()
        self._note_extensions()

    def _note_extensions(self) -> None:
        """
        Extensions beyond the built-in ones, named at the start.

        VS Code's git integration is off in the container (gitaccess.py), but an
        extension running there can still ask the VS Code on this machine for
        the account signed in here. VS Code asks the user to allow that the
        first time and remembers the answer, so the moment to think about it is
        when the session starts, not when the dialog appears.
        """
        extra = [e for e in added(self.config.extensions)
                 if e not in builtin_extensions(*self.agents, editor=self.editor)]
        if extra:
            editor = self.editor.name
            print(f"Extensions added to this session: {', '.join(extra)}. One can ask your {editor} for the "
                  f"GitHub account you are signed in with (it asks you to allow it once); add only extensions you "
                  f"would trust with it.")

    def _open_channel(self) -> None:
        sid = self.session_id
        self.layout.ensure_dirs(self.layout.bin_dir(sid), self.layout.requests_dir(sid), self.layout.responses_dir(sid))
        command = self.layout.bin_dir(sid) / PERM_COMMAND
        shutil.copyfile(CONTAINER_BIN_DIR / PERM_COMMAND, command)
        try:
            command.chmod(0o700)
        except (OSError, NotImplementedError):
            pass
        self._channel = RequestChannel(
            self.layout.requests_dir(sid), self.layout.responses_dir(sid), self.layout.permission_log(sid),
        )

    def handle_requests(self, prompt_input=input, open_editor=None) -> int:
        """
        One pass over the requests directory: validate each request, show it,
        ask, apply the answer. Returns the number of requests handled.

        Approval widens the profile's inline session policy, re-assumes the
        role at once and rewrites its credential file; `A` also persists the
        statements for future sessions on this workspace; `E` opens the
        statements in the user's editor first (`open_editor`, default
        `$EDITOR`) and asks again. The container is answered whatever
        happens, so `cactus-perm wait` never hangs.
        """
        handled = 0
        for incoming in self._channel.pending():
            handled += 1
            self._handle_request(incoming, prompt_input, open_editor)
        return handled

    def prepare_request(self, incoming: Incoming) -> tuple[Any, ProfileState, list[Grant], ResolvedPolicy]:
        """
        Read a request and work out what approving it would do: the profile,
        the earlier grants it gives back, and the resulting session policy.

        Raises:
            RequestError: it cannot be read or applied as sent (the agent is
                told what to fix and send again).
            PolicyError: the resulting inline policy would not fit AssumeRole.
        """
        if incoming.error:
            raise RequestError(incoming.error)
        if self.credentials_revoked:
            raise RequestError("the user revoked this session's AWS credentials; nothing can be granted")
        direct = [s.name for s in self._states if s.direct]
        if isinstance(incoming.data, dict) and incoming.data.get("profile") in direct:
            raise RequestError(f"profile {incoming.data['profile']} runs on its own credentials (direct): it has no "
                               f"session policy, so nothing can be granted on it")
        request = parse_request(incoming.id, incoming.data, [s.name for s in self._states if not s.direct])
        state = next(s for s in self._states if s.name == request.profile)
        mine = {g.id: g for g in self.grants if g.profile == state.name}
        removed = [mine[i] for i in request.remove if i in mine]
        unknown = [i for i in request.remove if i not in mine]
        if unknown:
            request.notes.append(f"remove: no granted permission {', '.join(unknown)} on profile {state.name}; ignored")
        remaining = without_statements(state.policy.grants, [st for g in removed for st in g.statements])
        try:
            candidate = state.policy.with_grants(remaining + request.statements)
        except PolicyError as e:
            raise PolicyError(f"{e}. Send a smaller request (fewer or narrower statements), or give back "
                              f"permissions you no longer need with \"remove\": [<request id>]") from e
        return request, state, removed, candidate

    def prepare_network_request(self, incoming: Incoming) -> NetworkRequest:
        """
        Read a `network` request: hosts for the egress allowlist.

        Raises:
            RequestError: it cannot be read or applied as sent: the session's
                network is open, a host is on the deny list (approving it would
                change nothing), or every host is already allowed (the proxy's
                403 then had another reason, which it gave).
        """
        if incoming.error:
            raise RequestError(incoming.error)
        if self.egress is None or self.egress.config_file is None:
            raise RequestError("this session's network is not an allowlist: there is no host to grant")
        request = parse_network_request(incoming.id, incoming.data)
        denied = [h for h in request.hosts if egress_matches(h, self.egress.policy.get("deny", []))]
        if denied:
            raise RequestError(f"{', '.join(denied)}: on the deny list (a host name anyone can own under an "
                               "allowed domain), which comes before the allowlist; only the user's configuration "
                               "can lift it (egress.undeny)")
        allowed = self.egress.policy.get("allow", [])
        if all(egress_matches(h, allowed) for h in request.hosts):
            raise RequestError(f"{', '.join(request.hosts)}: already on the allowlist; the proxy's 403 says why "
                               "it refused (a port other than 443, a private address)")
        request.notes += [f"{h}: already on the allowlist" for h in request.hosts if egress_matches(h, allowed)]
        return request

    @_one_change_at_a_time
    def _handle_request(self, incoming: Incoming, prompt_input, open_editor=None,
                        checks: Optional[CheckOutcome] = None) -> None:
        """
        Show one request, ask, apply the answer.

        `checks` is the Access Analyzer outcome when the caller already ran it
        (the Web UI shows it next to the request as soon as it is ready); the
        checks then do not run again and nothing but the answer is asked for.
        """
        if request_type(incoming.data) == TYPE_NETWORK:
            self._handle_network_request(incoming, prompt_input)
            return
        if request_type(incoming.data) == TYPE_GIT_PUSH:
            self._handle_push_request(incoming, prompt_input)
            return
        channel = self._channel
        # `e` opens the configured editor (config `editor`, e.g. vim), else the
        # $VISUAL/$EDITOR/nano/vi fallback; tests inject their own open_editor.
        if open_editor is None:
            def open_editor(path):
                return run_editor(path, self.config.editor)
        try:
            request, state, removed, candidate = self.prepare_request(incoming)
        except (RequestError, PolicyError) as e:
            # Never a decision: only a request that cannot be read or applied as sent.
            message = f"could not be applied as sent: {e}. Fix it and send it again."
            print(f"\nPermission request {incoming.id} returned to the agent: {e}")
            channel.log(incoming.id, STATUS_REJECTED, str(e), extra={"raw": _clip_raw(incoming.data)})
            channel.respond(incoming.id, STATUS_REJECTED, message)
            return

        # What the agent asked stays on record as such; `request` may become
        # the user's edited version, and the log and the answer carry the diff.
        original = request
        warnings = original_warnings = check_request(request)
        removing = [describe_grant(g) for g in removed]
        rerun_checks = checks is None

        # IAM Access Analyzer, before anything is shown for approval (only when
        # the analysis is enabled). Its automatic fix is offered first, so what
        # the user approves is already corrected.
        outcome = checks if checks is not None else self._check_policy(state, request.statements, request, warnings)
        analyzer_fixed = False
        if rerun_checks and outcome.fixed_statements is not None:
            print(format_request(request, state.account_id, warnings, len(candidate.inline_document),
                                 INLINE_POLICY_MAX_CHARS, outcome.describe(), removing))
            print("Proposed fix:\n" + (statements_diff(request.statements, outcome.fixed_statements) or "  (none)"))
            if ask_fix(prompt_input):
                fixed = self._apply_analyzer_fix(state, request, outcome.fixed_statements, removed)
                if fixed is not None:
                    request, candidate = fixed
                    warnings = check_request(request)
                    review = outcome.review  # the fix only deletes: the review of the request still stands
                    outcome = self._check_policy(state, request.statements)
                    outcome.review = review
                    analyzer_fixed = True
                    print("Access Analyzer's fix applied.")

        analyzer_lines = outcome.describe()
        base = without_statements(state.policy.grants, [st for g in removed for st in g.statements])
        while True:
            print(format_request(request, state.account_id, warnings, len(candidate.inline_document),
                                 INLINE_POLICY_MAX_CHARS, analyzer_lines, removing))
            answer = ask(prompt_input)
            if answer != "edit":
                break
            outcome_edit = edit_statements(request, open_editor)
            if outcome_edit.error:
                print(f"Edit not applied ({outcome_edit.error}); the statements are unchanged.")
                continue
            if not outcome_edit.changed:
                print("No change.")
                continue
            try:
                candidate = state.policy.with_grants(base + outcome_edit.request.statements)
            except PolicyError as e:
                print(f"Edit not applied ({e}); the statements are unchanged.")
                continue
            request = outcome_edit.request
            warnings = check_request(request)
            analyzer_lines = self._check_policy(state, request.statements).describe() if rerun_checks else []
            print("Your changes:\n" + (statements_diff(original.statements, request.statements) or "  (back to the request as sent)"))

        # The statements may differ from the request for two reasons: the user
        # rewrote them (`e`), or they accepted Access Analyzer's correction.
        # The agent plans with what was granted, so the answer says which.
        diff = statements_diff(original.statements, request.statements)
        edited = bool(diff)
        changed_by = "Access Analyzer's correction, accepted by the user" if analyzer_fixed else "the user"
        # Log entries keep the agent's request and warnings; an edit is recorded next to them.
        edit_record = {"edited": True, "edited_statements": request.statements, "edited_warnings": warnings,
                       "diff": diff, "changed_by": "access_analyzer" if analyzer_fixed else "user"} if edited else {}
        # What Access Analyzer said about what is actually being granted, so the
        # report can show that the check ran and what it found.
        edit_record["policy_check"] = outcome.to_dict()
        if removed:
            edit_record["removed"] = [g.id for g in removed]

        if answer in ("deny", "no-terminal"):
            message = "denied by the user" if answer == "deny" else "denied: no terminal on the host to answer on"
            print(f"Request {request.id}: {message}.")
            channel.log(request.id, STATUS_DENIED, message, original, original_warnings, answer, extra=edit_record)
            channel.respond(request.id, STATUS_DENIED, message + ". Do not repeat the request.")
            return

        try:
            candidate = self._protect_role(state, candidate)
        except PolicyError as e:
            # Never the grant without its protection: the user saw a policy that keeps the session's role.
            message = f"not granted: the deny on changing the session's own role must go with it and does not fit ({e})"
            print(f"Request {request.id}: {message}.")
            channel.log(request.id, STATUS_DENIED, message, original, original_warnings, answer, extra=edit_record)
            channel.respond(request.id, STATUS_DENIED, message + ". Ask for less.")
            return
        previous = state.policy
        failed: Optional[Exception] = None
        # The policy changes under the lock, rollback included: a renewal in
        # between would otherwise write credentials with a policy taken back.
        with self._lock:
            if self.credentials_revoked:
                # Revoked while the question was open (revoke_credentials does not wait for it): nothing to grant.
                revoked = "the user revoked this session's AWS credentials; nothing can be granted"
                print(f"Request {request.id}: {revoked}.")
                channel.log(request.id, STATUS_REJECTED, revoked, original, original_warnings, answer, extra=edit_record)
                channel.respond(request.id, STATUS_REJECTED, revoked)
                return
            state.policy = candidate
            state.params.inline_policy = candidate.inline_document
            try:
                self._assume(state)
                self._write_credentials()
            except (ClientError, BotoCoreError) as e:
                state.policy = previous
                state.params.inline_policy = previous.inline_document
                failed = e
        if failed is not None:
            message = f"AssumeRole with the new policy failed ({failed}); the session keeps its previous policy"
            print(f"Request {request.id}: {message}.")
            channel.log(request.id, STATUS_REJECTED, message, original, original_warnings, answer, extra=edit_record)
            channel.respond(request.id, STATUS_REJECTED, message)
            return

        # Permissions given back: gone from the new credentials; saved ones go
        # from the workspace, and the credentials issued before are revoked.
        removal_notes: list[str] = []
        if removed:
            saved = [st for g in removed if g.scope == "workspace" for st in g.statements]
            if saved:
                warning = self._unsave_grants(state.name, saved)
                if warning:
                    removal_notes.append(warning)
            self.grants = [g for g in self.grants if g not in removed]
            # Everything issued before the credentials just written, by STS's clock (revoke.issued_at).
            warning = self._revoke_older_credentials(state, self._issued_at(state))
            if warning:
                removal_notes.append(warning)
            for note in removal_notes:
                print(f"  Warning: {note}")

        if answer == "always" and request.statements:
            path = self.layout.workspace_policy_file(self.ws_hash, state.name)
            try:
                save_grant(path, request.statements)
                print(f"Saved to {path} (merged into every future session on this workspace).")
            except (PolicyError, OSError) as e:  # granted for this session anyway
                answer = "session"
                print(f"Warning: could not save the grant to {path} ({e}); it applies to this session only.")
        if request.statements:
            self.grants.append(Grant(
                id=request.id, profile=state.name, statements=list(request.statements),
                scope="workspace" if answer == "always" else "session", reason=request.reason, granted_at=_now(),
            ))
        self.metadata.session_policies[state.name] = state.policy.to_dict()
        save_metadata(self.metadata, self.session_dir)
        self._write_managed()
        for warning in candidate.warnings:
            print(f"  Warning [{state.name}]: {warning}")

        scope = "this session" if answer == "session" else "this session and every future session on this workspace"
        propagation = (
            "The AWS CLI uses the new permission immediately; SDK-based tools and MCP servers pick it up when "
            "they refresh their cached credentials or after a restart."
        )
        gave_back = (f" Taken back as you asked: {', '.join(g.id for g in removed)}." if removed else "")
        if edited:
            # The agent must plan with what was granted, not with what it asked for.
            message = (
                f"approved WITH CHANGES for {scope} (profile {state.name}): the statements were changed by "
                f"{changed_by} before being granted. The permission granted is the 'statements' field of this "
                f"answer, not the request you sent; use only that. Diff, requested -> granted:\n{diff}\n{propagation}"
                f"{gave_back}"
            )
        else:
            message = f"approved for {scope} (profile {state.name}). {propagation}{gave_back}"
        how = f", changed by {changed_by}" if edited else ""
        print(f"Request {request.id}: approved ({scope}{how}); new credentials written for {state.name}.")
        channel.log(request.id, STATUS_APPROVED, message, original, original_warnings, answer,
                    extra={**edit_record, "inline_policy_chars": len(candidate.inline_document),
                           **({"removal_warnings": removal_notes} if removal_notes else {})})
        channel.respond(request.id, STATUS_APPROVED, message,
                        extra={"edited": edited, **({"statements": request.statements, "diff": diff} if edited else {}),
                               **({"removed": [g.id for g in removed]} if removed else {})})

    def prepare_push_request(self, incoming: Incoming) -> tuple[PushRequest, Any]:
        """
        Read a `git-push` request and bring the branch from the session's copy
        into a ref of its own in the workspace's repository, with its diff
        (gitclone.fetch). Done once per request; the user's branches do not move.

        Raises:
            RequestError: not in clone mode, a branch the user does not allow,
                or one the copy does not have.
        """
        if incoming.id in self._pushes:
            return self._pushes[incoming.id]
        if incoming.error:
            raise RequestError(incoming.error)
        if self.clone is None:
            raise RequestError("this session works on the workspace itself (git.clone is off): commit there, "
                               "there is nothing to push")
        request = parse_push_request(incoming.id, incoming.data)
        if not valid_branch(request.branch):
            raise RequestError(f"{request.branch!r} is not a branch name")
        patterns = self.config.git.push_branches
        if not push_allowed(request.branch, patterns):
            raise RequestError(f"{request.branch} is not a branch you may push: the user allows "
                               f"{', '.join(patterns) or 'none'}. Commit on a branch with such a name")
        try:
            fetched = fetch_branch(self.clone, request.branch, request.id)
        except CloneError as e:
            raise RequestError(f"{request.branch}: {e}") from e
        self._pushes[incoming.id] = (request, fetched)
        return request, fetched

    def _handle_push_request(self, incoming: Incoming, prompt_input) -> None:
        """
        A `git-push` request: show the commits and the diff, and on approval
        move the user's branch to the agent's commit (gitclone.push: a new
        branch, or a fast-forward of one that is not checked out).
        """
        channel = self._channel
        try:
            request, fetched = self.prepare_push_request(incoming)
        except RequestError as e:
            print(f"\nPush request {incoming.id} returned to the agent: {e}")
            channel.log(incoming.id, STATUS_REJECTED, str(e), extra={"raw": _clip_raw(incoming.data)})
            channel.respond(incoming.id, STATUS_REJECTED, f"could not be applied as sent: {e}. Fix it and send it again.")
            return
        self._pushes.pop(incoming.id, None)
        target = (f"fast-forwards {request.branch} from {fetched.current[:12]}" if fetched.current
                  else f"creates {request.branch}")
        print(format_push_request(request, target, fetched.commits, fetched.stat, fetched.diff, fetched.truncated,
                                  fetched.ref))
        record = {"commit": fetched.commit, "base": fetched.base, "commits": fetched.commits[:MAX_PUSH_LOGGED],
                  "stat": fetched.stat[-4000:]}
        try:
            answer = ask_push(prompt_input)
            if answer in ("deny", "no-terminal"):
                message = "denied by the user" if answer == "deny" else "denied: no terminal on the host to answer on"
                print(f"Request {request.id}: {message}.")
                channel.log(request.id, STATUS_DENIED, message, request, request.notes, answer, extra=record)
                channel.respond(request.id, STATUS_DENIED, message + ". Do not repeat the request.")
                return
            try:
                push_branch(self.clone, request.branch, fetched)
            except CloneError as e:
                print(f"Request {request.id}: not pushed: {e}.")
                channel.log(request.id, STATUS_REJECTED, str(e), request, request.notes, answer, extra=record)
                channel.respond(request.id, STATUS_REJECTED, f"not pushed: {e}")
                return
        finally:
            drop_incoming(self.clone, fetched)
        message = (f"approved: {request.branch} in the user's repository is now {fetched.commit[:12]} "
                   f"({len(fetched.commits)} commit(s)). The user pushes it on from there.")
        print(f"Request {request.id}: pushed; {request.branch} is {fetched.commit[:12]} in {self.clone.source}.")
        channel.log(request.id, STATUS_APPROVED, message, request, request.notes, answer, extra=record)
        channel.respond(request.id, STATUS_APPROVED, message, extra={"branch": request.branch, "commit": fetched.commit})

    def _handle_network_request(self, incoming: Incoming, prompt_input) -> None:
        """
        A `network` request: show the hosts, ask, and on approval add them to
        the proxy's allowlist, which it reads again at its next connection.
        `a` also saves them for the workspace's later sessions.
        """
        channel = self._channel
        try:
            request = self.prepare_network_request(incoming)
        except RequestError as e:
            print(f"\nNetwork request {incoming.id} returned to the agent: {e}")
            channel.log(incoming.id, STATUS_REJECTED, str(e), extra={"raw": _clip_raw(incoming.data)})
            channel.respond(incoming.id, STATUS_REJECTED, f"could not be applied as sent: {e}. Fix it and send it again.")
            return
        warnings = check_network_request(request)
        print(format_network_request(request, warnings))
        answer = ask_network(prompt_input)
        if answer in ("deny", "no-terminal"):
            message = "denied by the user" if answer == "deny" else "denied: no terminal on the host to answer on"
            print(f"Request {request.id}: {message}.")
            channel.log(request.id, STATUS_DENIED, message, request, warnings, answer)
            channel.respond(request.id, STATUS_DENIED, message + ". Do not repeat the request.")
            return
        try:
            added = allow_hosts(self.egress, request.hosts)
        except OSError as e:
            message = f"the proxy's allowlist could not be updated ({e}); nothing changed"
            print(f"Request {request.id}: {message}.")
            channel.log(request.id, STATUS_REJECTED, message, request, warnings, answer)
            channel.respond(request.id, STATUS_REJECTED, message)
            return
        if answer == "always":
            path = self.layout.workspace_egress_file(self.ws_hash)
            try:
                save_hosts(path, request.hosts)
                print(f"Saved to {path} (allowed in every future session on this workspace).")
            except OSError as e:  # allowed for this session anyway
                answer = "session"
                print(f"Warning: could not save the hosts to {path} ({e}); they apply to this session only.")
        self.metadata.egress = {**self.egress.to_dict(),
                                "approved": list(dict.fromkeys((self.metadata.egress or {}).get("approved", []) + added))}
        save_metadata(self.metadata, self.session_dir)
        self._write_managed()
        scope = "this session" if answer == "session" else "this session and every future session on this workspace"
        message = (f"approved for {scope}: {', '.join(request.hosts)} reachable through the proxy now "
                   "(HTTPS, port 443). Nothing needs restarting.")
        print(f"Request {request.id}: approved ({scope}); the proxy allows {', '.join(request.hosts)}.")
        channel.log(request.id, STATUS_APPROVED, message, request, warnings, answer)
        channel.respond(request.id, STATUS_APPROVED, message, extra={"hosts": request.hosts})

    # --- taking permissions back -------------------------------------------

    @_one_change_at_a_time
    def remove_grants(self, grant_ids: Optional[list[str]] = None) -> list[str]:
        """
        Take granted permissions away mid-session: those in `grant_ids`, or all
        of them. The container keeps running.

        For each profile concerned the role is re-assumed without the removed
        statements and the credential file rewritten; a grant saved for the
        workspace is also removed from its file, so later sessions do not get
        it back. The credentials issued before that moment are then revoked
        (revoke.py), so a copy of them cannot keep the permission either.

        Returns:
            Warnings for the user: a revocation that failed (those credentials
            stay valid until they expire), a workspace file that could not be
            updated.

        Raises:
            SessionError: an unknown grant, credentials already revoked, or the
                AssumeRole with the reduced policy failed (nothing changed for
                that profile, nor for the ones after it).
        """
        if self.credentials_revoked:
            raise SessionError("this session's AWS credentials were revoked; there is nothing left to remove")
        wanted = None if grant_ids is None else set(grant_ids)
        unknown = (wanted or set()) - {g.id for g in self.grants}
        if unknown:
            raise SessionError(f"no granted permission {', '.join(sorted(unknown))} in this session")
        chosen = [g for g in self.grants if wanted is None or g.id in wanted]

        warnings: list[str] = []
        for profile in dict.fromkeys(g.profile for g in chosen):
            state = next(s for s in self._states if s.name == profile)
            mine = [g for g in chosen if g.profile == profile]
            removed = [st for g in mine for st in g.statements]
            previous = state.policy
            failed: Optional[Exception] = None
            with self._lock:  # as in _handle_request: no renewal between the change and its rollback
                if self.credentials_revoked:  # revoked meanwhile: every credential is gone already
                    raise SessionError("this session's AWS credentials were revoked; there is nothing left to remove")
                state.policy = previous.with_grants(without_statements(previous.grants, removed))
                state.params.inline_policy = state.policy.inline_document
                try:
                    self._assume(state)
                    self._write_credentials()
                except (ClientError, BotoCoreError) as e:
                    state.policy = previous
                    state.params.inline_policy = previous.inline_document
                    failed = e
            if failed is not None:
                raise SessionError(f"AssumeRole without the removed permissions failed for {profile} ({failed}); "
                                   f"the session keeps them") from failed

            saved = [st for g in mine if g.scope == "workspace" for st in g.statements]
            if saved:
                warning = self._unsave_grants(profile, saved)
                if warning:
                    warnings.append(warning)
            self.grants = [g for g in self.grants if g not in mine]
            self.metadata.session_policies[profile] = state.policy.to_dict()
            warning = self._revoke_older_credentials(state, self._issued_at(state))
            if warning:
                warnings.append(warning)
            revoked = "" if warning else " and the previous credentials revoked"
            print(f"[{profile}] {len(mine)} granted permission(s) removed; new credentials written{revoked}.")
            if self._channel:
                for grant in mine:
                    self._channel.log(grant.id, "revoked", f"permission removed by the user ({grant.scope})",
                                      extra={"statements": grant.statements, "revocation_failed": bool(warning)})

        save_metadata(self.metadata, self.session_dir)
        if self.config.ask_access:
            self._write_managed()
        return warnings

    def revoke_credentials(self) -> list[str]:
        """
        End the session's AWS access and leave the container running: renewal
        stops, the credential files are deleted (the AWS CLI in the container
        fails from then on), permission requests are refused, and every
        credential issued so far is revoked in AWS.

        Not one change at a time (_changes): a permission question open in the
        terminal holds that lock until it is answered, and a revocation (the
        budget's enforce, the phone) must not wait for it. `_lock` is enough:
        an approval or a removal checks `credentials_revoked` under it.

        Returns:
            Warnings: profiles whose credentials could not be revoked in AWS
            (they stay valid until they expire, at most one hour).
        """
        # Under the lock: a renewal in progress finishes first, and every key it
        # issued is older than the cutoff, so it is revoked below with the rest.
        with self._lock:
            if self.credentials_revoked:  # here, not before the lock: two revocations at once revoke once
                return []
            # Past the latest credentials by STS's clock as well as by the host's, whichever is later: a
            # host clock that is behind must not leave the newest ones valid (revoke.issued_at).
            now = cutoff_now()
            cutoffs = {s.name: max([now] + ([self._issued_at(s) + timedelta(seconds=1)] if s.credentials else []))
                       for s in self._states}
            self.credentials_revoked = True
            for state in self._states:
                try:
                    (self.aws_dir / f"{state.name}.json").unlink(missing_ok=True)
                except OSError as e:
                    print(f"Warning: cannot delete the credential file of {state.name}: {e}")
        if self._rotator and not self._agent_profile:  # the agent's Bedrock access keeps renewing
            self._rotator.stop()
        warnings = [w for w in (self._revoke_older_credentials(s, cutoffs[s.name]) for s in self._states) if w]
        if remove_git_tokens(self.layout.git_dir(self.session_id)):
            warnings.append("git tokens removed from the container; revoke them at the git host too if they may "
                            "have been copied (the container could read them)")
        if self._agent_profile:
            print(f"AWS credentials of the session revoked; the container keeps running with only "
                  f"{agents_title(self.agents)}'s own Bedrock profile {self._agent_profile.name} (stop the session to end "
                  f"that too).")
        else:
            print("AWS credentials revoked; the container keeps running without AWS access.")
        if self._channel:
            self._channel.log("session", "revoked", "the user revoked the session's AWS credentials",
                              extra={"revocation_failed": [w for w in warnings]})
        return warnings

    def _protect_role(self, state: ProfileState, candidate: ResolvedPolicy) -> ResolvedPolicy:
        """
        A grant that lets the session change its own role gets the deny on that
        (escalation.role_protection_deny), as the start gives it to a role that
        allows IAM changes: the start only looked at what the role allowed then.
        Not when the role denies it on its own, or the guard already does.

        Raises:
            PolicyError: the deny does not fit beside the grant. The grant is
                not made without it: the session could then drop its own
                denies, the revocation's included.
        """
        deny = candidate.deny_statements
        if state.name in self._role_kept or guard_level(deny) in ("medium", "high") \
                or any(d.get("Sid") == ROLE_PROTECTION_SID for d in deny) \
                or not broad_iam_actions([{"Statement": candidate.grants}], tuple(ROLE_PROTECTION_CHECKED)):
            return candidate
        protected = replace(candidate, deny_statements=[*deny, role_protection_deny(state.params.role_arn)])
        return protected.with_grants(candidate.grants)

    @staticmethod
    def _issued_at(state: ProfileState) -> datetime:
        """When STS issued the profile's current credentials, by its own clock."""
        return issued_at(state.credentials.expiration, state.params.duration_seconds)

    def _revoke_older_credentials(self, state: ProfileState, cutoff: datetime) -> Optional[str]:
        """Deny this session's credentials issued before `cutoff`; a warning when that fails."""
        if state.direct:
            return f"[{state.name}] direct credentials cannot be revoked: {direct_validity(state)}"
        role_name = state.params.role_arn.rsplit("/", 1)[-1]
        try:
            with role_lock(self.layout.base, state.params.role_arn):
                revoke_older_credentials(self._iam_client(state), role_name, state.params.session_name, cutoff)
        except (RevokeError, ClientError, BotoCoreError, OSError) as e:
            return (f"[{state.name}] the credentials issued before {cutoff.isoformat()} could not be revoked in AWS "
                    f"and stay valid until they expire (at most one hour): {e}")
        return None

    def _prune_revocations(self, state: ProfileState) -> None:
        """
        Tidy the role's CactusRevokedSessions before using it: the entries left
        by earlier revocations deny nothing once their credentials have expired
        (an hour at most), and the policy goes when none is left. Best effort,
        on the host with the user's own credentials: a start never fails
        because of it, and a user without the IAM permissions (who could not
        have revoked anything either) is not told about it.
        """
        role_name = state.params.role_arn.rsplit("/", 1)[-1]
        try:
            with role_lock(self.layout.base, state.params.role_arn):
                outcome = prune_expired(self._iam_client(state), role_name)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") not in ("AccessDenied", "AccessDeniedException"):
                print(f"  [{state.name}] could not tidy {REVOKE_POLICY_NAME} on {role_name}: {e}")
            return
        except Exception as e:  # never let housekeeping stop a session from starting
            print(f"  [{state.name}] could not tidy {REVOKE_POLICY_NAME} on {role_name}: {e}")
            return
        if outcome in ("pruned", "deleted"):
            what = "deleted (nothing in it could still match)" if outcome == "deleted" else "expired entries removed"
            print(f"  [{state.name}] {REVOKE_POLICY_NAME} on {role_name}: {what}")

    def _iam_client(self, state: ProfileState) -> Any:
        """
        IAM with the host profile: the user's own Identity Center credentials,
        never the session's. Revocation and its cleanup are the host's job;
        the container and the cactus role have no IAM permission for them.
        A `no_role` entry naming a role or a source: that role, assumed from
        the source on the host without the session policy, as the profile
        itself would be the role it switches to.
        """
        if state.host_role:
            return role_session(state.host_role, self.session_id, self.config.region).client("iam")
        return boto3.Session(profile_name=state.name, region_name=self.config.region).client("iam")

    def _unsave_grants(self, profile: str, statements: list[dict[str, Any]]) -> Optional[str]:
        """Remove statements from the workspace's saved grants; a warning when the file cannot be updated."""
        path = self.layout.workspace_policy_file(self.ws_hash, profile)
        try:
            remaining = without_statements(load_grants(path), statements)
            if remaining:
                atomic_write(path, json.dumps({"Version": "2012-10-17", "Statement": remaining}, indent=2) + "\n", 0o600)
            else:
                path.unlink(missing_ok=True)
        except (PolicyError, OSError) as e:
            return f"[{profile}] could not update {path} ({e}); later sessions on this workspace still get the permission"
        return None

    def _check_policy(self, state: ProfileState, statements: list[dict[str, Any]], request: Any = None,
                      warnings: Optional[list[str]] = None) -> CheckOutcome:
        """
        Run the configured Access Analyzer checks on a request's statements and,
        given the `request`, the AI review (review.py).

        The client is built on the session's own host profile, so the checks are
        made with the user's credentials in the account the grant is for.
        Anything that goes wrong lands in `outcome.errors`: a check that cannot
        run must not stop the user from answering the request.
        """
        config = self.config.policy_validation
        if not self.checks_enabled or not statements:
            return CheckOutcome()
        outcome = CheckOutcome()
        if config.validate or config.check_access_not_granted:
            if state.name not in self._analyzer_clients:
                self._analyzer_clients[state.name] = client_for_profile(state.name, state.region)
            outcome = run_checks(statements, config, client_factory=lambda: self._analyzer_clients[state.name])
        if request is not None:
            outcome.review, error = self._ai_review(state, request, warnings or [])
            if error:
                outcome.errors.append(f"AI review: {error}")
        return outcome

    def chat_sources(self) -> list[tuple[Path, Agent]]:
        """
        Where the analyses read the chat while the session runs: the host's
        journal (journal.py), not the agents' own transcripts, which the
        container can rewrite. (directory, agent) for each agent.
        """
        if self.journal:
            return chat_sources(self.layout.journal_dir(self.session_id) / TRANSCRIPTS_DIR, self.agents)
        return [(self.layout.agent_data_dir(self.ws_hash, agent), agent) for agent in self.agents]

    @property
    def checks_enabled(self) -> bool:
        """
        Checks on permission requests - the AI review, and the Access Analyzer
        checks policy_validation turns on: only when the AI analysis is enabled
        (analysis.auto_minutes, off by default). A remote session keeps the
        computer's choice (`request_checks`) without the scan at its end, which
        runs on the computer once its records are back.
        """
        return self.config.analysis.auto if self.request_checks is None else self.request_checks

    def _ai_review(self, state: ProfileState, request: Any, warnings: list[str]) -> tuple[Optional[dict[str, Any]], Optional[str]]:
        """
        The AI review of a request: (review, None), or (None, why it did not run).

        Reads the user's own messages from the workspace's transcript, so the
        review can compare the request with the task the user actually gave.
        """
        from .analyzer import AnalysisError, analysis_sandbox
        from .bedrock import BedrockError, analysis_client
        from .review import build_evidence, run_review, run_review_on_bedrock, session_chat

        policy = {"account": state.account_id, "role": state.params.role_arn.rsplit("/", 1)[-1],
                  "managed": [describe_managed(a) for a in state.policy.managed_arns],
                  "inline": describe_inline(state.policy)}
        try:
            chat = session_chat(self.chat_sources(), self.metadata.start_time, self.layout.journal_dir(self.session_id))
            evidence = build_evidence(request, warnings, policy, chat)
            print(f"AI review of request {request.id} running (up to a few minutes)...")
            if self.config.analysis.bedrock:
                return run_review_on_bedrock(evidence, *analysis_client(self.config)), None
            sandbox = analysis_sandbox(self.config, self.layout)
            return run_review(evidence, self.session_dir / f"review-{request.id}", sandbox.image,
                              sandbox.token_file, sandbox.login_file, egress=analysis_policy(self.config),
                              agent=sandbox.agent, bedrock=sandbox.bedrock,
                              other_logins_from=sandbox.other_logins), None
        except (AnalysisError, BedrockError) as e:
            return None, str(e)
        except Exception as e:  # advisory: never in the way of the answer
            return None, repr(e)

    def _prepare_review_sandbox(self) -> None:
        """Build the analysis sandbox image now, not while the user waits on a request (first time only)."""
        from .analyzer import AnalysisError, analysis_sandbox, ensure_image

        sandbox = analysis_sandbox(self.config, self.layout)
        try:
            ensure_image(sandbox.image, context=sandbox.context, ca=sandbox.ca)
        except AnalysisError as e:
            print(f"Warning: the AI review of permission requests will not run: {e}")

    def _apply_analyzer_fix(
        self, state: ProfileState, request: Any, fixed_statements: list[dict[str, Any]],
        removed: Optional[list[Grant]] = None,
    ) -> Optional[tuple[Any, Any]]:
        """
        The request with Access Analyzer's corrected statements, re-validated
        exactly like one that arrived from the container.

        A fix is not trusted because it came from AWS: it goes back through
        `parse_statements` and through the policy's own size and shape checks,
        so an approved grant can only ever be something a request could have
        asked for. None means the fix did not survive that, and the original
        request stands.
        """
        try:
            statements = parse_statements(fixed_statements, request.id)
            base = without_statements(state.policy.grants, [st for g in removed or [] for st in g.statements])
            candidate = state.policy.with_grants(base + statements)
        except (RequestError, PolicyError) as e:
            print(f"Access Analyzer's fix was not applied ({e}); the request is unchanged.")
            return None
        return replace(request, statements=statements), candidate

    def _schedule_auto_report(self, delay: Optional[int] = None) -> None:
        """
        Optional O1: run `cactus scan` on its own after the session ends.

        A detached background process sleeps `analysis.auto_minutes` (to let
        CloudTrail catch up; `delay` minutes instead when given) and then produces
        the report, so the foreground command returns at once. Its output goes to
        auto-report.log in the session directory. If it cannot be launched, the
        manual command is printed instead.
        """
        delay = self.config.analysis.auto_minutes if delay is None else delay
        print(schedule_report(self.session_dir, self.session_id, delay, self.config_path, self.config.org))

    def _report_git_findings(self) -> None:
        try:
            self.metadata.git_findings = review_git_state(self.workspace_path, self._git_state_at_start,
                                                          self.agent_homes(), self.editor.attach != ATTACH_SSH)
        except Exception as e:  # the workspace was written by the container: the stop must still remove it
            print(f"\nWarning: the git review failed ({e}); check this workspace's .git and the agent and editor "
                  f"files in it before running git, an agent or an editor here on your host.")


def schedule_report(session_dir: Path, session_id: str, delay: int, config_path: Optional[Path] = None,
                    org: Optional[str] = None) -> str:
    """
    `cactus scan` of a session in a detached process that waits `delay`
    minutes first (time for CloudTrail), so the caller returns at once; its
    output in auto-report.log. What to tell the user, the manual command if it
    could not start. Used at a session's end, and when a remote session's
    records come back (the instance scans nothing: remote.py).
    """
    log_path = session_dir / "auto-report.log"
    cmd = [sys.executable, "-m", "cactus", "scan", session_id, "--after", str(max(0, int(delay)) * 60)]
    if config_path is not None:
        cmd += ["--config", str(config_path)]
    if org:  # the detached run must see the same organization settings
        cmd += ["--org", org]
    try:
        log = open(log_path, "w", encoding="utf-8")
    except OSError:
        log = subprocess.DEVNULL
    try:
        subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            **detached(),  # survive this process exiting
        )
    except OSError as e:
        return f"Could not start the automatic analysis ({e}); run it yourself: cactus scan {session_id}"
    finally:
        if log not in (subprocess.DEVNULL, None) and hasattr(log, "close"):
            log.close()
    when = f"scheduled in ~{delay} min (analysis.auto_minutes)" if delay > 0 else "started"
    return (f"Automatic analysis {when}. Result: {session_dir / 'report.md'}, log: {log_path}. "
            f"Turn it off with analysis.auto_minutes: 0.")


def review_git_state(workspace_path: str, state_at_start: set[str] | list[str],
                     agent_homes: Sequence[tuple[Path, Agent]] = (), own_devcontainer: bool = True) -> list[str]:
    """
    Diff what runs outside the container against the session start (gitguard.py),
    print what is new and return it.

    Nothing is moved or deleted: a legitimate `git init` plus `git remote add`
    looks the same as a malicious one, and a task may well call for a
    `.vscode/tasks.json`. The user gets the list and decides. Shared by the
    normal stop and by `cactus stop` after a crashed session, whose container
    wrote to the workspace just the same. `own_devcontainer`: the workspace's
    `.devcontainer` is cactus's, written at start and read-only inside (Dev
    Containers); over SSH it is reviewed like any other.
    """
    findings = introduced(snapshot_state(Path(workspace_path), agent_homes, own_devcontainer), state_at_start)
    if findings:
        print("\n" + "=" * 60)
        print("GIT REVIEW: this session added or changed files that run")
        print("OUTSIDE ITS CONTAINER: git on your host, an agent or editor")
        print("you open on this folder there, the next session here:")
        print("=" * 60)
        for line in describe_findings(findings):
            print(line)
        print("\nReview them before running git, an agent or an editor on this workspace on your host,")
        print("and before the next session here.")
    return sorted(findings)


def _clip_raw(data: Any) -> Optional[str]:
    """A rejected request's content for the log, bounded."""
    if data is None:
        return None
    try:
        return json.dumps(data, ensure_ascii=True)[:2000]
    except (TypeError, ValueError):
        return str(data)[:2000]


# How long the session window's extension gets to close the window (it looks
# every half second) before the container it runs in is removed.
WINDOW_CLOSE_GRACE = 2.0
# How long an editor that recreates the container (launcher.Editor) gets to do
# so before the stop looks for it again.
RECREATE_GRACE = 6.0
# How long `cactus stop` waits for a terminal session to see its stop request
# before interrupting it with SIGTERM (Unix).
STOP_SIGNAL_AFTER = 3.0


def teardown_container(workspace_path: str, ws_hash: str, session_dir: Optional[Path] = None,
                       recreated: bool = False) -> None:
    """
    Remove the workspace's container (so the next start rebuilds) and its network.

    With the session's directory, the editor window is asked to close first
    (STOP_MARKER, read by the session window's extension in the container), so
    it closes instead of showing a lost connection. The same on every platform.
    `recreated`: the editor brings the container up again from devcontainer.json
    while its window closes (Cursor). That one cannot start (its network goes
    next) and is removed too, instead of being left until the next session.
    """
    container_id = find_container_by_workspace(workspace_path)
    if container_id:
        if session_dir is not None and (session_dir / CONTROL_DIR).is_dir():
            try:
                atomic_write(session_dir / CONTROL_DIR / STOP_MARKER, "", 0o644)
                time.sleep(WINDOW_CLOSE_GRACE)
            except OSError:
                pass  # the window then shows the lost connection instead
        if remove_container(container_id):
            print(f"Container {container_id[:12]} removed.")
        else:
            print(f"Warning: could not remove container {container_id[:12]}; remove it manually.")
        if recreated:
            time.sleep(RECREATE_GRACE)
            again = find_container_by_workspace(workspace_path)
            if again and remove_container(again):
                print(f"Container {again[:12]}, created again by the editor, removed.")
    stop_proxy(ws_hash)  # egress: allowlist; nothing to do otherwise
    remove_network(network_name(ws_hash))


def stop_workspace(workspace_path: str, layout: Optional[Layout] = None, timeout: float = 30) -> bool:
    """
    `cactus stop`: signal the running session, or clean up after a dead one.

    Returns:
        True if something was stopped or cleaned up.
    """
    workspace_path = os.path.abspath(workspace_path)
    layout = layout or Layout()
    ws_hash = workspace_hash(workspace_path)
    active_file = layout.active_file(ws_hash)
    active = read_active(active_file)

    if active and process_alive(int(active["pid"])):
        print(f"Stopping session {active['session_id']} (pid {active['pid']})...")
        # A request file first: the Web UI's server runs other sessions too,
        # and a signal would stop all of them. A terminal session waiting at a prompt (a permission
        # request, the revoke offer) does not look at the file until it is
        # answered: on Unix SIGTERM interrupts the prompt after a moment.
        atomic_write(layout.stop_request_file(active["session_id"]), "", 0o600)
        pid = int(active["pid"])
        signal_at = time.time() + STOP_SIGNAL_AFTER
        deadline = time.time() + timeout
        while active_file.exists() and time.time() < deadline:
            if signal_at and time.time() >= signal_at and not active.get("api"):
                signal_at = 0
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
            time.sleep(0.5)
        if not active_file.exists():
            print(f"Session {active['session_id']} stopped.")
            return True
        if process_alive(pid):
            # Cleaning up under a live session would let its renewals write
            # credentials again after "stopped": leave everything to it.
            print("Warning: the session has not stopped yet: it may be waiting for an answer in its terminal. "
                  "Answer there (or press Ctrl+C there); it stops right after.")
            return False
        print("Warning: the session did not stop in time; cleaning up anyway.")

    # No live process: clean up whatever a crashed session left behind.
    active_file.unlink(missing_ok=True)
    teardown_container(workspace_path, ws_hash, layout.session_dir(active["session_id"]) if active else None)
    crashed = load_metadata(layout.session_dir(active["session_id"])) if active else None
    for agent in session_agents(crashed):
        try:  # a login refreshed after the crash is still worth keeping
            sync_login(layout.agent_auth(agent) / agent.login_file,
                       layout.agent_data_dir(ws_hash, agent) / agent.login_file, agent)
        except Exception as e:  # the workspace's copy was written by the container
            print(f"Warning: cannot sync the {agent.title} login: {e}")

    recover_clones(workspace_path, ws_hash, layout)

    if active:
        session_dir = layout.session_dir(active["session_id"])
        delete_credential_files(layout.aws_dir(active["session_id"]))
        remove_git_tokens(layout.git_dir(active["session_id"]))
        metadata = load_metadata(session_dir)
        if metadata and not metadata.end_time:
            # The session never got to its own git review, and its container
            # could write to the workspace just the same: the review the
            # normal stop runs. Advice only, so a failure does not stop the
            # clean-up.
            try:
                homes = [(layout.agent_data_dir(ws_hash, agent), agent) for agent in session_agents(metadata)]
                metadata.git_findings = review_git_state(workspace_path, metadata.git_state_at_start, homes,
                                                         metadata.attach != ATTACH_SSH)
            except Exception as e:
                print(f"Warning: the git review failed ({e}); check this workspace's .git before running git here.")
            metadata.end_time = _now()
            save_metadata(metadata, session_dir)
        print(f"Cleaned up after session {active['session_id']}.")
        return True

    print("No active session on this workspace.")
    return False


MAX_PUSH_LOGGED = 50


def recover_clones(workspace_path: str, ws_hash: str, layout: Layout) -> None:
    """
    git.clone: the copies a session that died left of this workspace, its
    branches saved and the copy deleted, as its own stop would have. Called
    with no session alive on the workspace.
    """
    try:
        leftovers = sorted(p for p in layout.clones.glob(f"{ws_hash}-cactus-*") if p.is_dir() and not p.is_symlink())
    except OSError:
        return
    for directory in leftovers:
        session_id = directory.name[len(ws_hash) + 1:]
        meta = load_metadata(layout.session_dir(session_id))
        head = ((meta.git or {}).get("clone") or {}).get("head", "") if meta else ""
        clone = GitClone(source=Path(workspace_path), path=directory / Path(workspace_path).name, head=head)
        try:
            saved = finish_clone(clone, session_id)
            if saved:
                print(f"Saved the branches of session {session_id}'s copy: {', '.join(saved)}")
        except CloneError as e:
            print(f"Warning: the branches of session {session_id}'s copy could not be saved ({e}); it was deleted.")
        gitclone_remove(directory)


def clean_up_orphans(layout: Optional[Layout] = None) -> list[Notification]:
    """
    End the sessions whose host process is gone without ending them: the
    container still runs, but nothing answers its hooks (every prompt and
    tool call is refused), renews its credentials or tears it down. A
    process killed from outside does that: `kill -9`, a machine that shut
    down, WSL stopping background processes. Run by the Web UI's server when
    it starts; `cactus stop <workspace>` does the same for one workspace.

    Returns:
        One notification per session cleaned up, also published for the
        Web UI and VS Code.
    """
    layout = layout or Layout()
    done = []
    for active_file in sorted(layout.workspaces.glob("*/active.json")):
        active = read_active(active_file)
        if not active or not isinstance(active.get("session_id"), str) \
                or not re.fullmatch(r"cactus-[0-9a-f]{16}", active["session_id"]):
            continue
        try:
            pid = int(active["pid"])
        except (TypeError, ValueError):
            continue
        if pid == os.getpid() or process_alive(pid):
            continue
        meta = load_metadata(layout.session_dir(active["session_id"]))
        if meta is None or not meta.workspace_path:
            continue
        print(f"Session {meta.session_id} lost its process (pid {pid}); ending it.")
        stop_workspace(meta.workspace_path, layout)
        owner = "the Web UI's server" if active.get("api") else "its terminal"
        notice = Notification(
            session_id=meta.session_id, severity="medium", kind="session", workspace=meta.workspace_path,
            title="A cactus session ended without its host process",
            reasons=[f"The process that ran it ({owner}, pid {pid}) stopped without ending it, so its container "
                     f"refused every prompt and tool call. The container was removed and the credentials deleted: "
                     f"start the session again from Sessions."])
        publish(notice, layout.notifications)
        done.append(notice)
    return done


def permission_summary(meta: SessionMetadata) -> list[str]:
    """
    What a session could do, one `profile=Policy[+Policy][+inline]` entry per
    profile: the managed policies it was started with (AWS managed ones by
    name) and whether an inline file was added. Grants approved mid-session are
    not part of it. Falls back to the requested `-p` values for a session that
    never got as far as resolving its policies; [] means no AWS access.
    """
    if meta.session_policies or meta.direct:
        entries = []
        for profile in meta.profiles or list(meta.session_policies):
            if profile in meta.direct:
                entries.append(f"{profile}=direct")
                continue
            policy = meta.session_policies.get(profile) or {}
            parts = [describe_managed(arn) for arn in policy.get("managed") or []]
            if policy.get("inline_file"):
                parts.append("inline")
            entries.append(f"{profile}={'+'.join(parts) or 'grants only'}")
        return entries
    options = meta.start_options or {}
    return [] if options.get("no_aws") else list(options.get("permissions") or [])


def list_sessions(layout: Layout, limit: int = 10) -> list[SessionMetadata]:
    """Most recent sessions first, for `cactus scan` without an id."""
    if not layout.sessions.is_dir():
        return []
    found = []
    for entry in layout.sessions.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            metadata = load_metadata(entry)
            if metadata:
                found.append(metadata)
    found.sort(key=lambda m: m.start_time, reverse=True)
    return found[:limit]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
