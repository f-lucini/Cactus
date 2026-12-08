"""
Session lifecycle: scope the profiles' credentials down (or assume the
optional cactus role), deliver them, rotate, clean up.
"""

import copy
import fnmatch
import functools
import hashlib
import json
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import boto3
import botocore.session
from botocore.exceptions import (BotoCoreError, ClientError, CredentialRetrievalError, SSOTokenLoadError,
                                 UnauthorizedSSOTokenError)

from . import credsd
from .config import (DEFAULT_CONFIG_PATH, OWN_ROLE, PROFILE_PATTERN, Config, GitConfig, Layout, added,
                     builtin_extensions, session_extensions)
from .context import aws_mcp_lines, own_folder_lines, read_only_lines, render_budget_context, render_context
from .credentials import (
    DEFAULT_RENEWAL_THRESHOLD,
    LIFETIME_MARGIN,
    MAX_SCOPE_LAYERS,
    SCOPED_DURATION,
    AssumeRoleParams,
    CredentialRotator,
    ScopeError,
    SessionCredentials,
    assume_role,
    atomic_write,
    delete_credential_files,
    has_long_term_keys,
    is_scope_refused,
    is_source_identity_denied,
    model_credentials,
    profile_credentials,
    renewal_threshold,
    role_session_name,
    scoped_credentials,
    scoped_duration,
    session_token,
    source_identity_for,
    write_aws_config,
    write_credential_file,
    write_in_place,
)
from .revoke import (
    REVOKE_POLICY_NAME,
    RevokeError,
    cutoff_now,
    issued_at,
    prune_expired,
    revoke_older_credentials,
    role_lock,
)
from .devcontainer import (
    CLAUDE_WRAPPER_NAME,
    CONTAINER_BIN_DIR,
    CONTROL_DIR,
    STOP_MARKER,
    PERM_COMMAND,
    RECORD_COMMAND_NAME,
    DockerfileError,
    devcontainer_file,
    devcontainer_image,
    ensure_devcontainer_image,
    ensure_user_image,
    ensure_network,
    image_identity,
    read_user_dockerfile,
    check_workspace_location,
    read_only_mounts,
    ensure_mount_sources,
    extra_ca,
    find_container_by_workspace,
    container_image,
    network_name,
    remove_container,
    remove_network,
    running_container,
    workspace_hash,
    write_devcontainer_json,
)
from .agents import (AGENTS, CLAUDE_CODE, CODEX, Agent, BedrockAccess, McpServer, agents_title, aws_mcp_server,
                     editor_ai_files, managed_files)
from .egress import (
    CREDENTIALS_KEY as EGRESS_CREDENTIALS_KEY,
    EgressError,
    EgressSetup,
    allow_hosts,
    analysis_policy,
    matches as egress_matches,
    replace_policy,
    save_hosts,
    saved_hosts,
    session_policy as egress_policy,
    signin_blocklist,
    start_proxy,
    stop_proxy,
)
from .destructive import destructive_deny, destructive_lines, destructive_spare
from .escalation import ESCALATION_LEVELS_ORDER, inline_deny_statements
from .exfiltration import exfiltration_deny
from .gitaccess import (CREDENTIALS_FILE as GIT_CREDENTIALS_FILE, HELPER as GIT_HELPER,
                        KNOWN_HOSTS_FILE as GIT_KNOWN_HOSTS_FILE, SSH_KEY_FILE as GIT_SSH_KEY_FILE, GitAccessError,
                        GitSetup, prepare as prepare_git, remove_tokens as remove_git_tokens, ssh_remote_hosts)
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
from .canaries import CanaryWatch
from .limits import LimitWatch
from .notify import Notification, desktop_hint, publish, resolve_signins
from .journal import TRANSCRIPTS_DIR, Journal, chat_sources
from .launcher import (ATTACH_DEV_CONTAINER, ATTACH_SSH, close_editor_window, editor_named, editor_version, install_extension_command,
                       open_in_devcontainer, ssh_host)
from .login import EDITOR_LOGINS, HostLoginWriter, LoginOwner, has_login, refresh_shared_login, sync_login
from . import bridges, cleanup, sshremote
from .permissions import (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_GIVEN_BACK,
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
    clean_line,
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
from .policycheck import (CheckOutcome, Troubleshooting, client_for_profile, run_checks, troubleshoot,
                          troubleshooter_client)
from .ssologin import LoginWatch, profile_session, sso_profile, sso_region
from .policies import (
    INLINE_POLICY_MAX_CHARS,
    MAX_GUARD_LAYERS,
    MCP_ONLY_DENY,
    TOKEN_UTILIZATION_WARN_PERCENT,
    compose_role_inline,
    resolve_ceiling,
    PolicyError,
    ResolvedPolicy,
    describe_inline,
    describe_managed,
    escalation_actions,
    expand_profiles,
    fill_guard_room,
    is_readonly,
    load_grants,
    load_inline_file,
    resolve_policy,
    save_grant,
    select_spec,
)


SSO_EXPIRED_CODES = {"ExpiredToken", "ExpiredTokenException"}


class SessionError(Exception):
    """A user-facing error: message only, no traceback."""


def _sso_region_of(boto_session: Any, profile: str) -> Optional[str]:
    """The region of the profile's SSO sign-in (ssologin.sso_region), or None (not SSO, or unreadable)."""
    try:
        return sso_region(profile, boto_session._session.full_config)
    except (AttributeError, BotoCoreError):
        return None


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
    regions: dict[str, str] = field(default_factory=dict)  # profile -> region used for STS
    session_policies: dict[str, Any] = field(default_factory=dict)  # profile -> ResolvedPolicy.to_dict()
    # Every key the container got, all profiles: the session's events in
    # CloudTrail carry the user's own identity, so these keys are what tells
    # them from the user's other work.
    access_key_ids: list[str] = field(default_factory=list)
    access_keys: dict[str, list[str]] = field(default_factory=dict)  # profile -> keys issued
    # profile -> the ARN of the host principal whose credentials were scoped
    # down (the user's Identity Center session). Written by the tool on the
    # host, so the agent cannot influence it.
    caller_arns: dict[str, str] = field(default_factory=dict)
    # The optional cactus role: profile -> the role ARN assumed for it (none: scoped credentials),
    # the source identity STS stamped on it, and the RoleSessionName (`session-<id>`).
    roles: dict[str, str] = field(default_factory=dict)
    source_identities: dict[str, Optional[str]] = field(default_factory=dict)
    role_session_name: Optional[str] = None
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
    # The images the session ran on, what it takes to tell later exactly what
    # was in the container: the tools image, the user's layer (with its
    # Dockerfile's digest) and the editor's, each {name, id, created}, and the
    # container's own image id (`container`). Also what tells cleanup.py an
    # image was used recently.
    images: dict[str, Any] = field(default_factory=dict)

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
    no_role: Optional[bool] = None,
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

    `exfiltration_guard` is a level.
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


# How often a running session compares the host's own Claude Code login with the shared one (auth.host_login).
HOST_LOGIN_SECONDS = 30

# What a running session can change (Session.reconfigure): its AWS access, which lives in the credential
# files and the policies the host scopes them with, both renewed every few minutes anyway. The rest is
# fixed when the container starts (agents, editor, image, mounts, network, git clone mode, analyses,
# budget, mcp_only, whose MCP server the agents load at their start) and changes only at the next start.
LIVE_CONFIG_FIELDS = ("profiles", "role_name", "roles", "ceiling", "region", "policies", "escalation_guard",
                      "destructive_guard", "destructive_tag", "profile_guards")
NOTHING_CHANGES_AWS = "nothing changes for the session's AWS access"
# Beside it, what the container's git and the egress proxy read again at each use: the session's git config,
# tokens and key (a directory mount: a file replaced there is what git reads next), the push check's branches
# (read on the host), and the allowlist's own lists (the proxy reads its file at each connection). Not
# git.clone, nor the egress mode: the container's folder and network are set when it starts.
LIVE_GIT_FIELDS = ("identity", "name", "email", "credentials", "ssh_key", "host_config", "push_branches")
LIVE_EGRESS_FIELDS = ("allow", "deny", "undeny", "packages")
# The start options (start_options' keys, the Web UI's fields) that stand for them, and their `-s` keys.
LIVE_OPTIONS = {"permissions", "policy_files", "roles", "no_role", "region", "escalation_guard",
                "exfiltration_guard", "settings", "create_workspace",
                "git_identity", "git_tokens", "git_credentials", "git_ssh_key", "git_ssh_key_file", "git_host_config",
                "git_push_branches", "egress_allow", "egress_deny", "egress_undeny", "egress_packages"}
LIVE_SETTINGS = {"profiles", "role_name", "roles", "ceiling", "region", "policies", "escalation_guard",
                 "destructive_guard", "destructive_tag", "egress.exfiltration_guard", "profile_guards",
                 *(f"git.{name}" for name in LIVE_GIT_FIELDS), *(f"egress.{name}" for name in LIVE_EGRESS_FIELDS)}


def options_needing_restart(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """
    The options that differ between a running session's start options and the ones asked for, among those
    a running session cannot change: what to stop and start again for. Settings (`-s KEY=VALUE`) are
    compared by key, those of the live keys left out.
    """
    def fixed_settings(options: dict[str, Any]) -> list[str]:
        return sorted(item for item in options.get("settings") or []
                      if item.split("=", 1)[0].rstrip("+").strip() not in LIVE_SETTINGS)

    def given(value: Any) -> Any:
        return None if value in (None, [], {}, "") else value

    changed = [key for key in sorted(set(old) | set(new))
               if key not in LIVE_OPTIONS and given(old.get(key)) != given(new.get(key))]
    changed += [f"-s {item.split('=', 1)[0].rstrip('+')}" for item in
                sorted(set(fixed_settings(old)) ^ set(fixed_settings(new)))]
    return list(dict.fromkeys(changed))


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
    if options.get("git_ssh_key_file"):  # a key of this session's own, in place of the config's
        items.append(f"git.ssh_key={json.dumps(options['git_ssh_key_file'])}")
    if options.get("git_clone") is not None:
        items.append(f"git.clone={json.dumps(options['git_clone'])}")
    if options.get("git_push_branches"):
        # Instead of the config's: the default (agent/*) is no list to add to.
        items.append(f"git.push_branches={json.dumps(list(options['git_push_branches']))}")
    return items


def scope_description(session_id: str) -> str:
    """
    The ScopedSessionDescription of a session's credentials: CloudTrail logs it
    with every GetScopedCredentials call, so the issue of a session's keys can
    be told from the user's other scoped sessions. It proves nothing about who
    ran the session (the caller writes it): that comes from the call's own
    userIdentity (identity.py). The session's id alone, without the `cactus-`
    prefix: nothing in what AWS records needs to name the tool.
    """
    return session_id.removeprefix("cactus-")


def model_scope_description(session_id: str) -> str:
    """
    The description of the agent's model credentials (auth `bedrock`): the
    session's, told apart, so the report never takes their issue (a refused
    one, which it matches by description) for the session's AWS access.
    """
    return f"{scope_description(session_id)}-model"


def sts_client(boto_session: Any, region: str) -> Any:
    """
    STS on `region`'s own endpoint (botocore's default since the SDKs moved to
    regional STS endpoints): the global endpoint refuses GetScopedCredentials,
    so a region is always given, even for a profile that names none.
    """
    return boto_session.client("sts", region_name=region)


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
    """auth `bedrock`: the host profile the agent signs in to Bedrock with, scoped down to calling models in the container."""

    name: str
    boto_session: Any
    region: str
    credentials: SessionCredentials
    # Narrowed to calling models (credentials.MODEL_ACCESS_POLICY); False: STS refused to scope
    # the profile, which is then copied with all its permissions, as the start said.
    scoped: bool = True


@dataclass
class ProfileState:
    """One host profile turned into one container profile."""

    name: str
    # The host profile's own session: its credentials are what is scoped down,
    # resolved afresh by botocore (an SSO permission set's with the host's login).
    boto_session: Any
    account_id: str
    caller_arn: str
    region: str
    policy: ResolvedPolicy
    credentials: Optional[SessionCredentials] = None
    # An IAM user's profile (long-term keys): the session token its credentials are scoped from, reused while it lasts.
    iam_user: bool = False
    source: Optional[SessionCredentials] = None
    # On the optional cactus role: what AssumeRole is called with (None: scoped credentials), and
    # whether the trust policy refused sts:SetSourceIdentity (asked once, then dropped).
    role: Optional[AssumeRoleParams] = None
    source_identity_refused: bool = False
    # On a role whose guards are scoped onto its session: what AssumeRole itself returned (the
    # container gets `credentials`, the last layer). Their issue time is the layers' too.
    role_credentials: Optional[SessionCredentials] = None
    # Served by AWS Credential Daemon (credsd.py): its credential, whose sign-in the rotator watches.
    credsd: Optional[Any] = None
    credsd_status: Optional[str] = None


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


def _same_access(old: ProfileState, new: ProfileState) -> bool:
    """Whether credentials issued for `new` would be what `old` holds: same account, region, role and layers."""
    if (old.account_id, old.region, old.role is None) != (new.account_id, new.region, new.role is None):
        return False
    if old.role and (old.role.role_arn != new.role.role_arn or old.policy.managed_arns != new.policy.managed_arns
                     or old.policy.inline_document != new.policy.inline_document):
        return False
    try:
        return old.policy.layers() == new.policy.layers()
    except PolicyError:
        return False


def layer_client(state: ProfileState, credentials: SessionCredentials) -> Any:
    """STS on a layer's credentials, in the profile's region: the next layer is scoped from them, on the host."""
    return boto3.Session(aws_access_key_id=credentials.access_key_id,
                         aws_secret_access_key=credentials.secret_access_key,
                         aws_session_token=credentials.session_token, region_name=state.region).client("sts")


@dataclass(frozen=True)
class SecondaryRole:
    """A discouraged `roles:` choice resolved: the role, the host profile that assumes it, its external id."""

    role_arn: str
    source: str
    external_id: Optional[str] = None


def secondary_role(profile: str, choice: Any) -> Optional[SecondaryRole]:
    """
    `roles:` `own` (the profile's own role_arn, assumed from its
    source_profile, as the AWS CLI would, with the session policy added) or
    {role, source} (a role of the profile's account, assumed from another
    profile: the management account's OrganizationAccountAccessRole, say).
    Read from ~/.aws/config, no AWS call.

    Raises:
        SessionError: what this cannot reproduce (no role_arn or source, an MFA prompt), or no account.
    """
    config = botocore.session.Session(profile=profile).get_scoped_config()
    if choice == OWN_ROLE:
        if not config.get("role_arn"):
            return None  # no role of its own (an SSO permission set's): its credentials, scoped, as -n always did
        if not config.get("source_profile") or config.get("mfa_serial"):
            raise SessionError(f"profile {profile!r}: roles `own` needs a role_arn reached from a source_profile, "
                               f"without mfa_serial")
        return SecondaryRole(str(config["role_arn"]), str(config["source_profile"]), config.get("external_id"))
    if config.get("role_arn"):
        account = str(config["role_arn"]).split(":")[4] if str(config["role_arn"]).count(":") >= 5 else ""
    else:
        account = str(config.get("sso_account_id") or "")
    if not re.fullmatch(r"\d{12}", account):
        raise SessionError(f"profile {profile!r}: roles {{role, source}} needs the profile's account in "
                           f"~/.aws/config (a role_arn or sso_account_id)")
    return SecondaryRole(f"arn:aws:iam::{account}:role/{choice['role']}", choice["source"])


def caller_name(caller_arn: str) -> str:
    """
    Whose credentials a profile scopes down, for tables:

        arn:aws:sts::123:assumed-role/AWSReservedSSO_Admin_x/jane.doe -> AWSReservedSSO_Admin_x/jane.doe
    """
    return caller_arn.split(":assumed-role/", 1)[-1] if ":assumed-role/" in caller_arn else caller_arn.rsplit(":", 1)[-1]


def valid_until(state: ProfileState) -> str:
    """How long a profile's last scoped credentials stay valid, whatever the session does."""
    until = state.credentials.expiration.astimezone().strftime("%H:%M %Z") if state.credentials else "they expire"
    return f"a copy stays valid until {until}"


def credentials_source(state: ProfileState) -> str:
    """The table's credentials column: the role assumed, or whose credentials are scoped down."""
    if state.role:
        return f"role {state.role.role_arn.rsplit('/', 1)[-1]} (from {caller_name(state.caller_arn)})"
    return f"scoped: {caller_name(state.caller_arn)}"


def format_policy_table(states: list[ProfileState]) -> list[str]:
    """profile -> account -> whose credentials -> named policies -> inline file, for the confirmation prompt."""
    rows = [("Profile", "Account", "Credentials", "Session policies (named)", "Inline")]
    for state in states:
        managed = ", ".join(describe_managed(a) for a in state.policy.managed_arns) or "-"
        rows.append((state.name, state.account_id, credentials_source(state), managed,
                     describe_inline(state.policy)))
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]) - 1)]
    lines = []
    for i, row in enumerate(rows):
        lines.append("  ".join([*(cell.ljust(w) for cell, w in zip(row, widths, strict=False)), row[-1]]))
        if i == 0:
            lines.append("-" * len(lines[0]))
    return lines


class Session:
    """One session: scope the profiles' credentials down, feed the container, rotate, tear down."""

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
        # The images lock (cleanup.hold_images), held from the images' build until the session is marked active.
        self._images_hold: Optional[int] = None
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

        self._states: list[ProfileState] = []
        # The profile the agent signs in to Bedrock with (auth `bedrock`), renewed with the others.
        self._agent_profile: Optional[AgentProfile] = None
        # The chat as the host records it (journal.py), from the container's start to the stop.
        self.journal: Optional[Journal] = None
        self._rotator: Optional[CredentialRotator] = None
        self._login_watch: Optional[LoginWatch] = None
        self._channel: Optional[RequestChannel] = None
        # The rotator thread and a granted request both scope new credentials and rewrite files.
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
        self._ssh_hosts: list[str] = []  # the workspace's SSH remotes (gitaccess.ssh_remote_hosts)
        self._egress_granted: list[str] = []  # hosts the user approved for the allowlist in this session
        self.changed_other = False  # the last reconfigure changed git or the allowlist
        # auth.host_login: share: the host's own Claude Code login kept alive (login.py).
        # Claude Code's and Codex's; Kiro's IAM Identity Center refresh token is not single-use.
        self._host_login = {agent.name: HostLoginWriter(agent=agent) for agent in (CLAUDE_CODE, CODEX)}
        self._host_login_checked = 0.0
        self._host_login_said: list[str] = []
        self._expired_warned: set[str] = set()  # the profiles whose expired SSO login was notified, once
        self._daemons_checked = float("-inf")  # the last look at AWS Credential Daemon's sign-ins (_watch_daemons)
        # Permissions granted on top of the configured policies (the workspace's
        # saved ones, then this session's approvals), and whether the user has
        # revoked the session's AWS credentials altogether.
        self.grants: list[Grant] = []
        # What the agent gave back on its own (a request with `remove` and no statements), applied at once:
        # the grant as it was, with the request and when, for the Web UI's Permissions page.
        self.given_back: list[dict[str, Any]] = []
        self.credentials_revoked = False
        # One Access Analyzer client per profile, built on first use: the
        # checks run on every request and must not pay for a new session each time.
        self._analyzer_clients: dict[str, Any] = {}
        # Access Troubleshooter's answers, per (request, authorization ID, region): read once per request.
        self._troubleshooting: dict[tuple[str, str, str], Troubleshooting] = {}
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
        # canaries: (experimental): the decoys planted in the container and the host's token, watched (canaries.py).
        self.canaries: Optional[CanaryWatch] = None
        # channel.notify: the session's own chat on the mobile device (localchat.py), for a session the Web UI's
        # server runs: it sets the hooks through which the chat's answers take the server's own paths.
        self._phone: Optional[Any] = None
        self.phone_hooks: Optional[Any] = None
        # The checks on each request, run once however many ask (the Web UI's panel, the session's chat).
        self._checks_lock = threading.Lock()
        self._checks_done: dict[str, list[Any]] = {}
        # Whether permission requests are checked, when not analysis.auto's choice (remotehost.py).
        self.request_checks: Optional[bool] = None
        # Lines added to the agent's managed instructions (a remote session's: where its replies go).
        self.extra_context: list[str] = []
        # The folder is the user's own, mounted (a local session); a remote session's is a copy (remotehost.py).
        self.own_folder = True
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

        # Snapshot of everything that runs outside the container (git on the
        # host, agents and editors opened on the folder there, the next
        # session's agent home), diffed at stop.
        self._git_state_at_start = snapshot_state(Path(self.workspace_path), self.agent_homes(),
                                                  own_devcontainer=self.editor.attach != ATTACH_SSH)

        self.metadata = SessionMetadata(
            session_id=self.session_id,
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
            specs = {p: select_spec(p, self.config.policies) for p in profiles}
            for spec in specs.values():
                if spec.inline_file:
                    load_inline_file(spec.inline_file)
            # Statements granted with `A` in earlier sessions on this workspace.
            grants = {p: load_grants(self.layout.workspace_policy_file(self.ws_hash, p)) for p in specs}
        except PolicyError as e:
            raise SessionError(str(e)) from e
        if self.config.auth.bedrock and self.config.auth.agent_profile in profiles:
            raise SessionError(f"profile {self.config.auth.agent_profile!r} is auth.agent_profile, copied into "
                               f"the container as it is: it cannot also be a session profile")
        self._prepare_git()
        print(f"Profiles: {', '.join(profiles)}")

        # Identity and policy per profile. Still no credentials issued.
        for profile in profiles:
            self._states.append(self._prepare_profile(profile, specs[profile], grants[profile]))
            if grants[profile]:
                self.grants.append(Grant(
                    id=f"saved-{profile}", profile=profile, statements=list(grants[profile]), scope="workspace",
                    reason="saved for this workspace by an earlier approval ('always')",
                ))
        self._refuse_shared_roles(self._states)

        self._guard_broad_profiles()

        ceiling = ("your own permissions in each account remain the ceiling" if not any(s.role for s in self._states)
                   else "the ceiling: your own permissions, or the cactus role's where one is assumed")
        print(f"\nSession policies ({ceiling}):")
        for line in format_policy_table(self._states):
            print("  " + line)
        for state in self._states:
            for warning in state.policy.warnings:
                print(f"  Warning [{state.name}]: {warning}")
        if not self._confirm("Start the session with these policies?"):
            raise SessionError("aborted by the user")

        for state in self._states:
            if state.role:
                print(f"Assuming {state.role.role_arn} for {state.name}")
                self._prune_revocations(state)
            else:
                print(f"Scoping down {caller_name(state.caller_arn)} for {state.name}")
            try:
                self._scope(state)
            except ScopeError as e:
                login = state.credsd.login_command() if state.credsd else f"aws sso login --profile {state.name}"
                raise SessionError(f"profile {state.name!r}: {e}. Run: {login}") from e
            except ValueError as e:  # profile_credentials: no credentials, or a session token with no expiration
                raise SessionError(f"profile {state.name!r}: {e}") from e
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") not in ("AccessDenied", "AccessDeniedException"):
                    raise
                if state.role:
                    raise SessionError(
                        f"profile {state.name!r}: sts:AssumeRole on {state.role.role_arn} was refused ({e}).\n"
                        f"The role must exist in that account and trust your principal with a session name like "
                        f"session-* (templates/cactus-agent-role.yaml; docs/aws-setup.md, A cactus role)."
                    ) from e
                raise SessionError(
                    f"profile {state.name!r}: sts:GetScopedCredentials was refused ({e}).\n"
                    f"Your permission set (or an SCP) must allow sts:GetScopedCredentials: it is how Cactus narrows "
                    f"your own credentials for the agent (docs/aws-setup.md). Cactus before 0.2 assumed "
                    f"CactusAgentRole by default: to keep using it, set role_name: CactusAgentRole (or -r)."
                ) from e

        self._build_image()
        self._prepare_network()

        # The agent's model access, then its managed directory and the request
        # channel: the directories must exist before the container starts, or
        # Docker creates them as root.
        self._start_agent_profile()
        if self.config.ask_access:
            self._open_channel()
            if self.checks_enabled and not self.config.analysis.bedrock:  # Nova needs no container
                self._prepare_review_sandbox()
            with_rules, without = editor_ai_files(self.editor.key, ""), editor_ai_files(self.editor.key, None)
            names = [a.instructions_file for a in self.agents] + [
                name for path, (name, _) in with_rules.items() if path not in without]
            files = "".join(f", {self.layout.context_dir(self.session_id) / n}" for n in names)
            print(f"{PERM_COMMAND}: enabled ({self.ai_title} {'get' if len(self.agents) > 1 else 'gets'} "
                  f"the session's rules as managed instructions{files}, and can ask for extra "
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
        self._start_canaries()
        self._start_phone()
        self._open_editor(f"SESSION {self.session_id} STARTED")

    def _start_without_aws(self) -> None:
        """
        The `-p none` / `profiles: []` path: the container and the git review,
        without AWS.

        No credentials are scoped, no credential file is written and ~/.aws is not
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
        self._start_canaries()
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
        if self._images_hold is None:  # no cleanup removes what is checked here before the session is marked active
            self._images_hold = cleanup.hold_images(self.layout)
        try:
            ca = extra_ca(self.layout.ca_file)
        except (ValueError, OSError) as e:
            raise SessionError(str(e)) from e
        _built, message = ensure_devcontainer_image(image, self.config.agent_cli, self.config.tools, self.agents,
                                                    self.config.aws_mcp, ca)
        print(message)
        images: dict[str, Any] = {"tools": image_identity(image)}
        if self.config.dockerfile:
            # The user's own layer: what they asked for, so a failure stops the start.
            try:
                content = read_user_dockerfile(self.layout.dockerfile(self.config.dockerfile))
                image, message = ensure_user_image(image, self.config.dockerfile, content)
            except DockerfileError as e:
                raise SessionError(f"dockerfile {self.config.dockerfile}: {e}") from e
            print(message)
            images["user"] = {**(image_identity(image) or {"name": image}), "dockerfile": self.config.dockerfile,
                              "dockerfile_sha256": hashlib.sha256(content.encode()).hexdigest()}
        self._image = image
        if self.launch_ide and self.editor.attach == ATTACH_SSH and editor_version(self.editor)[1]:
            editor_image, message = sshremote.ensure_editor_image(
                image, self.editor, session_extensions(self.agents, self.editor, self.config.extensions))
            print(message)
            self._image = editor_image or image
            if editor_image:
                images["editor"] = image_identity(editor_image)
        self.metadata.images = {role: value for role, value in images.items() if value}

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
            blocked_hosts=signin_blocklist(self.config),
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
        # Live from here on (live_sessions), which keeps a cleanup away: the images lock can go.
        cleanup.release(self._images_hold)
        self._images_hold = None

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
            self._launch_editor()

    def _launch_editor(self) -> bool:
        """The editor window on the container (prepared already); a failure is said as a notification too."""
        opened, message = open_in_devcontainer(self.folder, self.editor, self.ws_hash)
        print(message)
        if not opened:
            # Said where the user looks, not only on a terminal nobody may be watching (the Web UI's server).
            lines = [line.strip() for line in message.splitlines() if line.strip()]
            publish(Notification(session_id=self.session_id, severity="medium", kind="editor",
                                 title=f"{self.editor.name} did not open on the session",
                                 reasons=lines[:6], workspace=self.workspace_path),
                    self.layout.notifications)
        return opened

    def handle_editor_request(self) -> None:
        """
        The Web UI's Reopen editor: the window again on the same container,
        after the user closed it. Closing the window ends nothing (the agent
        may still be working, and a window reload closes it too), so the
        session runs until it is stopped; this gives the window back without
        a stop and a new start. A session started with no editor has none to
        reopen: its container and extensions were never prepared for one.
        """
        request = self.layout.editor_request_file(self.session_id)
        if not request.exists():
            return
        request.unlink(missing_ok=True)
        if not self.launch_ide or self._stopped:
            print("Reopen editor: this session was started with no editor (--ide none).")
            return
        print(f"Reopening {self.editor.name} on the session...")
        self._launch_editor()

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
            try:
                for change in sshremote.ensure_ssh_config(sshremote.client_key(self.layout.base)):
                    print(f"SSH: {change}")
            except (sshremote.SSHRemoteError, OSError) as e:
                # With no editor to open (--ide none, the Web UI's tick, a schedule) the entry is only a
                # convenience: on WSL without the Windows side (a service, a cron job) it cannot be written,
                # and the session's shell does not need it.
                if self.launch_ide:
                    raise
                print(f"Note: no SSH entry for {editor.name} ({e}); the session's shell does not need one")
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
                self.handle_editor_request()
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
        cleanup.release(self._images_hold)  # a start that failed before it was marked active
        self._images_hold = None
        if not self._owns_workspace:  # refused before it started: nothing here is this session's
            return
        print("\nStopping session...")

        # The monitor first: the final report covers what it did not get to.
        for part in (self.monitor, self.budget, self.limits, self.canaries, self._rotator, self._phone):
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
            if state.credentials and not self.credentials_revoked:
                if state.role:
                    print(f"[{state.name}] role credentials: {valid_until(state)}, unless revoked "
                          f"(the Web UI's Revoke, during the session).")
                else:
                    print(f"[{state.name}] scoped credentials cannot be revoked apart from your own session; "
                          f"{valid_until(state)}.")
        try:
            self._sync_login(final=True)  # a refresh in the last second must reach the shared copy, and the host
            self._report_git_findings()
            self._record_container_image()
            teardown_container(self.workspace_path, self.ws_hash, self.session_dir,
                               recreated=self.editor.recreates_container)
            close_editor_window(self.folder, self.ws_hash, self.editor)
            # Last, with the container gone: nothing can write to the
            # transcripts any more, and everything copied is checked once more.
            self._stop_journal()
            self._finish_clone()
            if self.budget:
                self.budget.final()  # the session's last count, for the UI
            if self.canaries:
                self.canaries.final()  # the journal is complete now; CloudTrail is the report's
                self.canaries.flush()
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
        self._auto_cleanup()

    def _record_container_image(self) -> None:
        """The image the container ran on (Dev Containers' own, per workspace), before it goes: images.container."""
        try:
            container_id = self.container_id or find_container_by_workspace(self.workspace_path)
            image = container_image(container_id) if container_id else None
        except (OSError, subprocess.SubprocessError):
            image = None
        if image:
            self.metadata.images["container"] = image

    def _auto_cleanup(self) -> None:
        """
        `cleanup.auto`: the work images no session can use again, or none
        used in `cleanup.images_days` (cleanup.py), once this session is
        gone and no other runs. Advice-free housekeeping: it never fails a stop.
        """
        if not self.config.cleanup.auto or live_sessions(self.layout):
            return
        try:
            result = cleanup.clean(self.layout, self.config.cleanup.images_days, say=lambda _line: None)
        except Exception as e:  # docker unreachable, an image that would not go: the next stop tries again
            print(f"Note: the automatic cleanup of the work images did not run ({e}).")
            return
        if result.get("removed"):
            print(f"Cleanup: removed {len(result['removed'])} work image(s) no session can use or used in "
                  f"{self.config.cleanup.images_days} days (cactus sweep; cleanup: in the settings).")

    # --- internals ---------------------------------------------------------

    @staticmethod
    def _available_profiles() -> list[str]:
        """Host profiles from ~/.aws/config and ~/.aws/credentials (no AWS call)."""
        try:
            return list(boto3.session.Session().available_profiles)
        except BotoCoreError:
            return []

    def _prepare_profile(self, profile: str, spec: Any, grants: Optional[list[dict[str, Any]]] = None,
                         config: Optional[Config] = None, record: bool = True) -> ProfileState:
        """
        Who the profile is and the policy its credentials get, before any is
        issued: its caller (whose temporary credentials are scoped down), its
        account, and the session's layers, the named policies read from IAM
        with the profile's own credentials.

        `config`: the one to read (a change while the session runs, reconfigure); the session's by default.
        `record`: write the profile into meta.json now (reconfigure records it once every profile is ready).
        """
        config = config or self.config
        boto_session = profile_session(profile, config.region)
        # No --region, no `region:` in the file, none on the profile: its SSO sign-in's region, not us-east-1.
        region = boto_session.region_name or _sso_region_of(boto_session, profile) or "us-east-1"
        choice = config.role_for(profile)
        # The discouraged choices (`own`, {role, source}): the AssumeRole is made from another profile.
        secondary = secondary_role(profile, choice) if choice == OWN_ROLE or isinstance(choice, dict) else None
        if secondary is None and (choice == OWN_ROLE or isinstance(choice, dict)):
            choice = None  # `own` on a profile with no role_arn: its own credentials, scoped
        caller = profile_session(secondary.source, config.region) if secondary else boto_session
        try:
            identity = sts_client(caller, region).get_caller_identity()
        except (ClientError, BotoCoreError) as e:
            if _sso_expired(e):
                who = secondary.source if secondary else profile
                raise SessionError(f"your AWS SSO session for profile {who!r} has expired. Run: aws sso login") from e
            # Only the credential_process failing is the daemon's refusal: an AWS error (throttling, the
            # network) came after it served, and a sign-in would not fix it.
            daemon = (credsd.source_of(profile, self._profile_config(profile))
                      if not secondary and isinstance(e, CredentialRetrievalError) else None)
            if daemon is not None:
                raise SessionError(f"profile {profile!r}: AWS Credential Daemon did not serve credential "
                                   f"{daemon.credential!r} ({credsd.without_log(str(e))}). Sign in with: "
                                   f"{daemon.login_command()}") from e
            raise
        account_id = secondary.role_arn.split(":")[4] if secondary else identity["Account"]
        role_name = (secondary.role_arn.rsplit("/", 1)[-1] if secondary else choice) or None
        if secondary:
            print(f"[{profile}] caller: {identity['Arn']}, assuming {secondary.role_arn} from {secondary.source} "
                  f"(not a cactus role: its own permissions are the ceiling)")
            boto_session = caller
        else:
            print(f"[{profile}] caller: {identity['Arn']}" + (f", cactus role {role_name}" if role_name else ""))

        # iam:GetPolicy/GetPolicyVersion read the named policies (all but `readonly`), and a named ceiling.
        ceiling_ref = config.ceiling_for(profile) if not role_name else None
        named_ceiling = bool(ceiling_ref) and not ceiling_ref.endswith(".json") and not is_readonly(ceiling_ref)
        iam = boto_session.client("iam") if named_ceiling or any(not is_readonly(r) for r in spec.managed) else None
        guarded = config.for_profile(profile)  # the guards' levels for this profile (profile_guards)
        deny = inline_deny_statements(guarded.escalation_guard.level, guarded.escalation_guard.inline)
        try:
            ceiling = resolve_ceiling(ceiling_ref, account_id, iam) if ceiling_ref else None
            policy = resolve_policy(spec, account_id, iam, grants,
                                    self._denies(deny, account_id, guarded, bool(role_name), ceiling),
                                    role=bool(role_name), ceiling=ceiling)
        except PolicyError as e:
            raise SessionError(f"profile {profile!r}: {e}") from e
        if role_name and config.ceiling_for(profile):
            policy.warnings.append("ceiling: not applied on a cactus role, whose own policy is the ceiling")
        daemon = None if secondary else self._credential_daemon(profile, policy, bool(role_name))
        if daemon is not None:
            policy = daemon[1]

        role = None
        if role_name:
            # Who the user is travels as the source identity, when the trust policy lets it be set (a role
            # that is not a cactus role is asked for none: its trust policy would refuse it).
            role = AssumeRoleParams(
                role_arn=secondary.role_arn if secondary else
                f"arn:{identity['Arn'].split(':')[1]}:iam::{account_id}:role/{role_name}",
                session_name=role_session_name(self.session_id), policy_arns=list(policy.managed_arns),
                inline_policy=policy.inline_document or None,
                source_identity=None if secondary else source_identity_for(identity["Arn"]),
                external_id=secondary.external_id if secondary else None, host_source=secondary is not None)
        state = ProfileState(name=profile, boto_session=boto_session, account_id=account_id,
                             caller_arn=identity["Arn"], region=region, policy=policy,
                             iam_user=not role and has_long_term_keys(boto_session), role=role,
                             credsd=daemon[0] if daemon else None)
        if state.iam_user:
            print(f"[{profile}] long-term keys: a session token of them (sts:GetSessionToken, 12 hours) is scoped "
                  f"down; the keys stay here. Without MFA that token cannot call IAM, so neither can the agent.")
        if record:
            self._record_profile(state)
        return state

    def _credential_daemon(self, profile: str, policy: ResolvedPolicy,
                           role: bool) -> Optional[tuple["credsd.CredsdSource", ResolvedPolicy]]:
        """
        A profile served by AWS Credential Daemon (credsd.py): its credential, and the policy with the guard
        layers its scoped layers leave (none of them count on a cactus role, whose session is a new one).
        None for any other profile.

        Raises:
            SessionError: the daemon cannot be asked, its policies refuse the call Cactus makes on what it
                serves (GetScopedCredentials, or AssumeRole on a role), or its layers leave Cactus too few.
        """
        source = credsd.source_of(profile, self._profile_config(profile))
        if source is None:
            return None
        policy, said = _daemon_policy(profile, source, _daemon_boundary(profile, source), policy, role)
        print(f"[{profile}] {said}")
        return source, policy

    @staticmethod
    def _profile_config(profile: str) -> dict[str, Any]:
        """A host profile's settings in the AWS config; {} when botocore cannot read it (its own calls say why)."""
        try:
            found = botocore.session.get_session().full_config.get("profiles", {}).get(profile, {})
        except Exception:
            return {}
        return found if isinstance(found, dict) else {}

    def _record_profile(self, state: ProfileState) -> None:
        """A profile in meta.json: once in the list (a change while running keeps the earlier ones, for the report)."""
        if state.name not in self.metadata.profiles:
            self.metadata.profiles.append(state.name)
            self.metadata.accounts.append(state.account_id)
        self.metadata.regions[state.name] = state.region
        self.metadata.session_policies[state.name] = state.policy.to_dict()
        if state.role:
            self.metadata.roles[state.name] = state.role.role_arn
            self.metadata.role_session_name = state.role.session_name

    @staticmethod
    def _refuse_shared_roles(states: list[ProfileState]) -> None:
        """
        One profile per role: every role profile of a session is the same role session (`session-<id>`,
        what the trust policy and the report expect), so a revocation on one, which IAM matches by that
        name, would deny the other's credentials too, and their entries would overwrite each other.

        Raises:
            SessionError: two profiles resolve to the same role ARN.
        """
        seen: dict[str, str] = {}
        for state in states:
            if not state.role:
                continue
            first = seen.setdefault(state.role.role_arn, state.name)
            if first != state.name:
                raise SessionError(
                    f"profiles {first!r} and {state.name!r} both assume {state.role.role_arn}: a session takes one "
                    f"profile per role (their revocations in IAM would deny each other's credentials). Keep one, or "
                    f"give the other its own credentials, scoped (roles: {{{state.name}: null}})")

    def _guard_broad_profiles(self, states: Optional[list[ProfileState]] = None,
                              config: Optional[Config] = None) -> None:
        """
        A session policy that allows IAM escalation actions (iam:PassRole,
        iam:CreateRole, policy rewrites: `admin`, typically) gets the `medium`
        guard offered, read from the session layer alone: the user's own
        permissions are the ceiling, and a policy that allows escalation is
        taken to mean it.

        On the terminal the user is asked (default yes); without one (the Web
        UI, --yes) it is applied, and recorded in meta.json so the UI can show
        it. A level chosen for this session (`-g`, or the Web UI's slider) is
        the user's own decision and is left alone: they were told what the
        session can do before it started, and `-g off` means off.
        """
        states = self._states if states is None else states
        config = config or self.config
        if (self.metadata.start_options or {}).get("escalation_guard"):
            return
        medium_at = ESCALATION_LEVELS_ORDER.index("medium")
        # A profile whose level profile_guards sets was decided by the user, as `-g` is for them all.
        broad = {s.name: actions for s in states
                 if "escalation_guard" not in config.guards_for(s.name)
                 and ESCALATION_LEVELS_ORDER.index(config.for_profile(s.name).escalation_guard.session_level) < medium_at
                 and (actions := escalation_actions(s.policy))}
        if not broad:
            return
        print("\nThese profiles' session policies allow escalating privileges (within your own permissions):")
        for profile, actions in broad.items():
            print(f"  {profile}: {', '.join(actions)}")
        if not self._confirm("Enable escalation guard medium on them (no iam:PassRole, no role creation, "
                             "no policy rewrite)?", default=True):
            print("Escalation guard left as configured.")
            return
        medium = inline_deny_statements("medium", enabled=True)
        for state in states:
            if state.name not in broad:
                continue
            try:
                state.policy = state.policy.with_denies(self._denies(medium, state.account_id,
                                                                     config.for_profile(state.name), bool(state.role),
                                                                     state.policy.ceiling or None))
                if state.role:
                    state.role.inline_policy = state.policy.inline_document or None
            except PolicyError as e:
                raise SessionError(f"profile {state.name!r}: the session's denies do not fit ({e})") from e
            self.metadata.session_policies[state.name] = state.policy.to_dict()
        self.metadata.guard_raised = broad
        print(f"Escalation guard medium enabled on: {', '.join(broad)}")

    def _account_deny(self, account_id: str, config: Optional[Config] = None,
                      role: bool = False) -> list[dict[str, Any]]:
        """
        The denies after the guard's: the exfiltration guard's (written for the
        profile's account), the remote instances' (`extra_deny`), with
        mcp_only the one that leaves AWS only to the AWS MCP Server, and the
        destructive guard's (`role`: a profile on a role, with more room).
        """
        return account_deny(account_id, config or self.config, self.extra_deny, self.ws_hash, role)

    def _denies(self, head: list[dict[str, Any]], account_id: str, config: Optional[Config] = None,
                role: bool = False, ceiling: Optional[list[dict[str, Any]]] = None) -> list[dict[str, Any]]:
        """Every deny of a profile: `head`, the escalation guard's, then the rest (session_denies)."""
        return session_denies(head, account_id, config or self.config, self.extra_deny, self.ws_hash, role, ceiling)

    def _aws_rules(self) -> list[str]:
        """The agent's instructions on the destructive guard and the ceiling, when the session has them."""
        names = [s.name for s in self._states] or list(self.config.profiles)
        by_level: dict[str, list[str]] = {}
        for name in names:
            by_level.setdefault(self.config.for_profile(name).destructive_guard, []).append(name)
        if len(by_level) <= 1:
            lines = destructive_lines(next(iter(by_level), self.config.destructive_guard), self.ws_hash,
                                      self.config.destructive_tag)
        else:  # profile_guards sets it on some profiles only: each level's lines name them
            lines = [line.replace("- ", f"- On {', '.join(profiles)}: ", 1)
                     for level, profiles in by_level.items()
                     for line in destructive_lines(level, self.ws_hash, self.config.destructive_tag)]
        if any(s.policy.ceiling for s in self._states):
            lines.append("- A ceiling set by the user limits these profiles further (`ceiling` in the Inline "
                         "column): a request for anything outside it stays denied even if approved, so do not ask.")
        return lines

    def _confirm(self, question: str, default: bool = False) -> bool:
        if self.assume_yes:
            return True
        try:
            answer = input(f"\n{question} {'[Y/n]' if default else '[y/N]'} ").strip().lower()
        except EOFError:
            raise SessionError("no terminal to confirm the policies on; pass --yes to skip the prompt") from None
        return answer in ("y", "yes") or (default and not answer)

    def _scope(self, state: ProfileState) -> bool:
        """
        New credentials for one profile: the host profile's own temporary
        credentials (resolved afresh, an SSO permission set's with the host's
        login) scoped down by the session's layers, for at most
        SCOPED_DURATION. True when issued.

        Raises:
            ScopeError: the host credentials are about to expire (their renewal
                needs the sign-in).
            ClientError / BotoCoreError: STS refused or failed.
        """
        if state.role:
            return self._assume(state)
        if state.iam_user:
            # GetScopedCredentials refuses long-term keys: a session token of them is scoped instead.
            state.source = session_token(sts_client(state.boto_session, state.region), state.source)
            parent, first = state.source, layer_client(state, state.source)
        else:
            parent, first = profile_credentials(state.boto_session), sts_client(state.boto_session, state.region)
        duration = scoped_duration(parent, SCOPED_DURATION)
        state.credentials = scoped_credentials(first, state.policy.layers(), duration, scope_description(self.session_id),
                                               lambda credentials: layer_client(state, credentials))
        self.metadata.access_key_ids.append(state.credentials.access_key_id)
        self.metadata.access_keys.setdefault(state.name, []).append(state.credentials.access_key_id)
        self.metadata.caller_arns[state.name] = state.caller_arn
        size = state.credentials.token_utilization
        if size is not None and size >= TOKEN_UTILIZATION_WARN_PERCENT:
            print(f"  Warning [{state.name}]: the scoped credentials use {size}% of the session token's size limit")
        print(f"  [{state.name}] credentials obtained, expire at {state.credentials.expiration}")
        return True

    def _assume(self, state: ProfileState) -> bool:
        """
        The optional cactus role: sts:AssumeRole with the profile's own
        credentials on the host, with the session policy as it stands now (a
        grant or a removal changes it) and the user as source identity. Setting
        one needs sts:SetSourceIdentity in the role's trust policy: where it is
        refused, the session goes on without one (the report then reads the
        AssumeRole event), and it is not asked for again.
        """
        params = state.role
        params.inline_policy = state.policy.inline_document or None
        params.policy_arns = list(state.policy.managed_arns)
        sts = sts_client(state.boto_session, state.region)
        try:
            state.credentials = assume_role(sts, params)
        except ClientError as e:
            if not (params.source_identity and is_source_identity_denied(e)):
                raise
            if not state.source_identity_refused:
                state.source_identity_refused = True
                print(f"  [{state.name}] sts:SetSourceIdentity was refused on {params.role_arn}; continuing without "
                      f"a source identity (the report reads the AssumeRole event instead). A trust policy that grants "
                      f"it in a statement conditioned on sts:RoleSessionName never applies: that key is absent when "
                      f"AWS authorises SetSourceIdentity. templates/cactus-agent-role.yaml grants it on its own.")
            params.source_identity = None
            state.credentials = assume_role(sts, params)
        state.role_credentials = state.credentials
        extra = state.policy.layers()
        if extra:
            # The guards did not fit the role's inline policy: they are scoped onto its session. The session
            # name, source identity and issue time carry over, so revocation and the report see the same session.
            # No DurationSeconds: the layers end with the role's session, as STS counted it, whatever the host's
            # clock says (a duration from it could be refused, and would break `_issued_at`).
            role_credentials = state.credentials
            state.credentials = replace(
                scoped_credentials(layer_client(state, role_credentials), extra, None,
                                   scope_description(self.session_id),
                                   lambda credentials: layer_client(state, credentials)),
                source_identity=role_credentials.source_identity)
            # The role's key too: the AssumeRole event that issued it is the user's (identity.py), the
            # GetScopedCredentials calls that follow are the role session's own.
            self.metadata.access_key_ids.append(role_credentials.access_key_id)
            self.metadata.access_keys.setdefault(state.name, []).append(role_credentials.access_key_id)
        self.metadata.access_key_ids.append(state.credentials.access_key_id)
        self.metadata.access_keys.setdefault(state.name, []).append(state.credentials.access_key_id)
        self.metadata.caller_arns[state.name] = state.caller_arn
        self.metadata.source_identities[state.name] = state.credentials.source_identity
        size = state.credentials.token_utilization
        if size is not None and size >= TOKEN_UTILIZATION_WARN_PERCENT:
            print(f"  Warning [{state.name}]: the session policy uses {size}% of its packed size limit")
        stamped = f", source identity {state.credentials.source_identity}" if state.credentials.source_identity else ""
        print(f"  [{state.name}] role credentials obtained, expire at {state.credentials.expiration}{stamped}")
        return True

    @staticmethod
    def _can_outlast(state: ProfileState) -> bool:
        """
        Whether new credentials would end later than the current ones. Not
        while the host's own are about to end and their sign-in is due: each
        issue would be cut to the same end, and the rotator, finding them due
        again on its next tick, would scope every 30 seconds until they lapse.
        An IAM user's session token renews itself ahead (session_token), and a
        role's credentials have a lifetime of their own.
        """
        if state.iam_user or state.role or state.credentials is None:
            return True
        parent = profile_credentials(state.boto_session)
        return parent.expiration.timestamp() - LIFETIME_MARGIN > state.credentials.expiration.timestamp() + 60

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
        self._login_watch = watch  # its profiles follow a change while the session runs (reconfigure)
        def on_tick() -> None:
            try:
                watch.check()
            finally:  # each watch on its own: an SSO check that fails must not silence the daemon's
                self._watch_daemons()

        self._rotator = CredentialRotator(
            renew=self._renew_credentials,
            expiration=min(self._expirations()),
            renewal_threshold=self.config.debug_renewal_seconds or DEFAULT_RENEWAL_THRESHOLD,
            on_tick=on_tick,
            threshold_for=self._renewal_threshold,
        )
        self._rotator.start()

    def _renewal_threshold(self, credentials: Optional[SessionCredentials] = None) -> float:
        """
        How long before expiring credentials are renewed: `debug_renewal_seconds` as set, else the default
        threshold or half their life when that is shorter (renewal_threshold), for `credentials` or the
        soonest of the session's.
        """
        if self.config.debug_renewal_seconds:
            return self.config.debug_renewal_seconds
        if credentials is not None:
            return renewal_threshold(credentials)
        held = [s.credentials for s in ([] if self.credentials_revoked else self._states) if s.credentials]
        if self._agent_profile:
            held.append(self._agent_profile.credentials)
        return min((renewal_threshold(c) for c in held), default=DEFAULT_RENEWAL_THRESHOLD)

    # How often the rotator asks AWS Credential Daemon how its sign-ins stand (`creds list`: no AWS call).
    DAEMON_CHECK_SECONDS = 300

    def _watch_daemons(self) -> None:
        """
        The rotator's tick, for profiles served by AWS Credential Daemon: only the daemon knows when its sign-in
        can no longer renew itself, and says so in `creds list`. Told once per change: an ended or broken sign-in
        at once, `expiring` when it still is at the next check (the daemon renews a session on use, so a short
        `expiring` is no news), an unreachable daemon, and the sign-in back.
        """
        states = [s for s in ([] if self.credentials_revoked or self._stopped else self._states) if s.credsd]
        now = time.monotonic()
        if not states or now - self._daemons_checked < self.DAEMON_CHECK_SECONDS:
            return
        self._daemons_checked = now
        for state in states:
            source, why = state.credsd, ""
            try:
                status = credsd.status(source) or "not listed"
            except credsd.CredsdError as e:
                status, why = "unreachable", str(e)
            previous, state.credsd_status = state.credsd_status, status
            if previous == "expiring-told" and status == "expiring":
                state.credsd_status = previous  # told already, while it lasts
                continue
            if status == previous and status != "expiring":
                continue
            login = source.login_command()
            if status == "unreachable":
                title, severity = f"AWS Credential Daemon is not answering for {state.name}", "high"
                reasons = [why, "The session's credentials stop renewing until it answers again."]
            elif status in credsd.ENDED or status in credsd.BROKEN or status == "not listed":
                title, severity = f"AWS sign-in for {state.name} has ended (AWS Credential Daemon: {status})", "high"
                reasons = [f"Run: {login}", "The session's credentials are renewed as soon as you do."]
            elif status == "expiring" and previous == "expiring":
                title, severity = f"AWS sign-in for {state.name} ends within 15 minutes (AWS Credential Daemon)", "medium"
                reasons = [f"Run: {login}", "Otherwise the session's credentials stop renewing when it ends."]
            elif previous in (None, "expiring") or status == "expiring":
                continue  # fine from the start, a short `expiring` that renewed, or one to look at again
            else:
                print(f"\nAWS Credential Daemon: the sign-in for {state.name} is {status} again.")
                continue
            if status == "expiring":
                state.credsd_status = "expiring-told"  # told once; a later change is news again
            print(f"\n{title}. {' '.join(reasons)}")
            publish(Notification(session_id=self.session_id, severity=severity, kind="login", title=title,
                                 reasons=reasons, workspace=self.workspace_path, details={"profile": state.name}),
                    self.layout.notifications)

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
        print(f"\n{title}. Run `{command}` (or Sign in in the Web UI): the session's credentials are renewed "
              f"as soon as you do; otherwise they stop renewing and lapse when your own credentials do.")
        publish(Notification(session_id=self.session_id, severity="medium", kind="login", title=title,
                             reasons=[f"Run: {command}", "The session's credentials are renewed as soon as you do."],
                             workspace=self.workspace_path, actions=["signin"],
                             details={"profile": command.rsplit(" ", 1)[-1]}), self.layout.notifications)

    def _login_expired(self, profile: str) -> None:
        """A renewal refused for an expired SSO login: said once per profile, with the Web UI's Sign in."""
        if profile in self._expired_warned or self._stopped:
            return
        self._expired_warned.add(profile)
        title = f"AWS SSO login for {profile} has ended: the session's credentials are no longer renewed"
        publish(Notification(session_id=self.session_id, severity="high", kind="login", title=title,
                             reasons=[f"Run: aws sso login --profile {profile}, or Sign in here",
                                      "The credentials are renewed as soon as you sign in again."],
                             workspace=self.workspace_path, actions=["signin"], details={"profile": profile}),
                self.layout.notifications)

    def _login_renewed(self, profiles: list[str]) -> None:
        """
        LoginWatch: the user signed in again; renew these profiles' credentials
        now, not at the next rotation. The reminders to sign in go from the
        banners whatever the renewal does: what they asked for is done.
        """
        renewed: list[str] = []
        self._expired_warned.difference_update(profiles)
        try:
            full_config = botocore.session.get_session().full_config
        except Exception:  # a config botocore cannot read: the profiles' own names still match
            full_config = {}
        names = set(profiles) | {sso_profile(p, full_config) or p for p in profiles}
        resolve_signins(self.layout.notifications, self.session_id, names)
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
                    elif self._scope(item):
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
                             reasons=["The session's credentials were rotated."], workspace=self.workspace_path,
                             read=True), self.layout.notifications)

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
        not. They are scoped down to calling models (MODEL_ACCESS_POLICY) for
        half an hour, as the session's profiles are; a profile STS refuses to
        scope is copied as it is, with a warning. Renewed
        with the session's profiles; deleted at stop.
        """
        if not self.config.auth.bedrock or not self.agents:  # the editor's own AI has its own sign-in
            return
        auth = self.config.auth
        boto_session = profile_session(auth.agent_profile, auth.region)
        region = auth.region or boto_session.region_name or self.config.region or "us-east-1"
        scoped = True
        try:
            parent = profile_credentials(boto_session)
            sts = sts_client(boto_session, region)
            identity = sts.get_caller_identity()
            try:
                credentials = model_credentials(sts, parent, model_scope_description(self.session_id))
            except ClientError as e:
                if not is_scope_refused(e):
                    raise
                credentials, scoped = parent, False
        except (ValueError, ScopeError) as e:
            raise SessionError(f"auth.agent_profile {auth.agent_profile!r}: {e}") from e
        except (ClientError, BotoCoreError) as e:
            if _sso_expired(e):
                raise SessionError(f"your AWS SSO session for profile {auth.agent_profile!r} has expired. "
                                   f"Run: aws sso login --profile {auth.agent_profile}") from e
            raise SessionError(f"auth.agent_profile {auth.agent_profile!r}: {e}") from e
        self._agent_profile = AgentProfile(name=auth.agent_profile, boto_session=boto_session, region=region,
                                           credentials=credentials, scoped=scoped)
        self.metadata.agent_auth.update({"profile": auth.agent_profile, "caller_arn": identity["Arn"],
                                         "account_id": identity["Account"], "region": region, "model": auth.model,
                                         "scoped": scoped, "access_keys": [credentials.access_key_id]})
        self.layout.ensure_dirs(self.aws_dir)
        print(f"{agents_title(self.agents)} on Amazon Bedrock: profile {auth.agent_profile} ({identity['Arn']}) in {region}, "
              + ("scoped down to calling models, renewed with the session." if scoped else
                 "copied into the container with all its permissions, renewed with the session."))
        if not scoped:
            print(f"  Warning: sts:GetScopedCredentials was refused for profile {auth.agent_profile}, so its "
                  f"credentials cannot be narrowed to calling models; allow it, or keep the profile's own "
                  f"permissions to invoking models.")

    def _renew_agent_profile(self) -> bool:
        """
        New credentials for the agent's profile. Scoped: issued again from the
        profile's own, unless those end before the current ones would (their
        refresh needs the sign-in: scoping now would only make shorter ones).
        Copied: only once botocore refreshed them. False when nothing changed.
        """
        profile = self._agent_profile
        parent = profile_credentials(profile.boto_session)
        if profile.scoped:
            if parent.expiration.timestamp() - LIFETIME_MARGIN <= profile.credentials.expiration.timestamp() + 60:
                return False
            credentials = model_credentials(sts_client(profile.boto_session, profile.region), parent,
                                            model_scope_description(self.session_id))
        elif parent.access_key_id == profile.credentials.access_key_id:
            return False
        else:
            credentials = parent
        profile.credentials = credentials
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
                   if now >= s.credentials.expiration.timestamp() - self._renewal_threshold(s.credentials)]
            if self._agent_profile and now >= self._agent_profile.credentials.expiration.timestamp() - threshold:
                due.append(self._agent_profile)
            for item in due:
                try:
                    if item is self._agent_profile:
                        renewed = self._renew_agent_profile() or renewed
                    elif self._can_outlast(item):
                        renewed = self._scope(item) or renewed
                except Exception as e:  # botocore raises RuntimeError too: one failure must not lose the others' renewal
                    if _sso_expired(e):
                        print(f"\nCannot renew credentials for {item.name}: your AWS SSO session has expired.")
                        print("Run `aws sso login` in another terminal (or Sign in in the Web UI); renewal is "
                              "retried automatically.")
                        self._login_expired(item.name)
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

    def _adopt_login(self, agent: LoginOwner, quiet: bool = False,
                     write_back: bool = True) -> None:  # an agent's with auth `login`, or the editor's
        """
        The newest login among the workspaces' copies and (auth.host_login: share) the host's own becomes the
        shared one; see login.py. With `share` Claude Code's is then written back to the host when newer.
        """
        share = self.config.auth.share_host_login
        try:
            adopted = refresh_shared_login(self._shared_login(agent), self.layout.workspaces, agent, host=share)
        except Exception as e:  # the workspaces' copies were written by containers: never fatal
            print(f"Warning: cannot refresh the shared {agent.title} login: {e}")
            return
        if adopted and not quiet:
            print(f"{agent.title} login: using the newer one found at {adopted}")
        if share and write_back and agent.name in self._host_login:
            self._host_login[agent.name].write_back_soon(self._shared_login(agent))

    def _sync_login(self, final: bool = False) -> None:
        """
        Keep each shared login and this workspace's copy equal (newest wins);
        see login.py. With `auth: bedrock` the agents have no sign-in of
        their own, so none of theirs is copied into the workspace.

        With `auth.host_login: share`, every HOST_LOGIN_SECONDS the host's own
        Claude Code and Codex logins are compared too, both ways: one refreshed
        on the host comes in, one refreshed in the container is written back
        (login.py, HostLoginWriter), so neither side's refresh signs the other
        out. `final` (the stop): the write-back is waited for.
        """
        kept = [a for a in self._logins() if a.name in self._host_login] if self.config.auth.share_host_login else []
        host_turn = bool(kept) and (final or time.monotonic() - self._host_login_checked >= HOST_LOGIN_SECONDS)
        if host_turn:
            self._host_login_checked = time.monotonic()
            for agent in kept:  # at stop: written back below, waited for
                self._adopt_login(agent, quiet=True, write_back=not final)
        for agent in self._logins():
            try:
                sync_login(self._shared_login(agent),
                           self.layout.agent_data_dir(self.ws_hash, agent) / agent.login_file, agent)
            except Exception as e:  # the copy was written by the container: whatever is in it, never fatal
                if agent.name not in self._login_warned:
                    self._login_warned.add(agent.name)
                    print(f"\nWarning: cannot sync the {agent.title} login with {self._shared_login(agent).parent}: {e}")
        for agent in kept if final and host_turn else []:
            try:
                self._host_login[agent.name].write_back(self._shared_login(agent))
            except OSError:
                pass
        for writer in self._host_login.values():
            for note in writer.notes:
                if note not in self._host_login_said:
                    self._host_login_said.append(note)
                    print(f"\n{writer.agent.title} login on this computer: {note}")
            for alert in writer.alerts:
                if alert not in self._host_login_said:
                    self._host_login_said.append(alert)
                    print(f"\nWARNING: {writer.agent.title} login on this computer: {alert}")
                    publish(Notification(session_id=self.session_id, severity="high", kind="login",
                                         title=f"{writer.agent.title} on this computer switched to another account",
                                         reasons=[alert], workspace=self.workspace_path), self.layout.notifications)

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
                push_branches=self.config.git.push_branches if self.clone else None, aws_mcp=self.config.aws_mcp,
                aws_rules=self._aws_rules())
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
        from .shadow import is_git_repository

        if self.own_folder and not self.clone and is_git_repository(Path(self.workspace_path)):
            instructions = "\n".join([instructions or f"# Session {self.session_id}", *own_folder_lines()])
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

    def _journal_event(self, event: dict[str, Any]) -> None:
        """
        A tool call refused by allowed_tools: said where the session runs (tamper events are the analysis's).
        Claude Code running without the session's hooks: said there and as a notification. The session goes on
        (the transcripts are still copied); the user decides.
        """
        kind = event.get("kind")
        if kind == "refused":
            print(f"\nTool call refused (allowed_tools): {clean_text(str(event.get('tool_name') or '(unnamed)'))[:200]}")
            return
        if kind == "hooks_blocked":
            title = "Your organization's Claude Code settings let only its own hooks run"
            reasons = [f"They set {clean_text(str(event.get('setting')))[:40]}: the session's hooks do not run in "
                       f"Claude Code, so its prompts and tool calls are not on the host's record before they run. "
                       f"The transcripts are still copied to the journal."]
        elif kind == "unrecorded":
            title = "Claude Code ran a tool call the session's hooks did not record"
            reasons = [f"{clean_text(str(event.get('tool_name') or 'A tool'))[:100]} ran with no record from the "
                       f"session's hook; its line in the transcript is in the journal.",
                       "Claude Code was started past the session's wrapper (its binary by full path, or the "
                       "editor's settings changed in the container), or your organization's settings dropped "
                       "the hooks."]
        else:
            return
        if self.config.session_allowed_tools is not None:
            reasons.append("allowed_tools is not enforced on what runs without the hooks.")
        print(f"\nWarning: {title}. {' '.join(reasons)}")
        publish(Notification(session_id=self.session_id, severity="medium", kind="journal", title=title,
                             reasons=reasons, workspace=self.workspace_path), self.layout.notifications)

    def _open_record_channel(self) -> None:
        """
        cactus-record, the agents' hook command, and cactus-claude, which
        starts Claude Code with those hooks: copied where the container
        mounts them read-only.
        """
        bin_dir = self.layout.bin_dir(self.session_id)
        self.layout.ensure_dirs(bin_dir)
        for name in (RECORD_COMMAND_NAME, CLAUDE_WRAPPER_NAME):
            command = bin_dir / name
            shutil.copyfile(CONTAINER_BIN_DIR / name, command)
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

    def _start_canaries(self) -> None:
        """
        canaries: (experimental): this session's decoys, planted once its
        container is up, and the host's token where the user wrote it; both
        watched while it runs (canaries.py). Nothing about them is printed
        but counts: what was planted stays in the session's canaries.json.
        """
        from .canaries import (TEMPLATES_DIR, Plan, active_tokens, generate, load_templates, read_state, save_plan,
                               wanted_files)

        canaries = self.config.canaries
        plan = Plan()
        if canaries.container_on:
            aws = canaries.container.aws and not self.config.no_aws
            network = canaries.container.network and bool(self.metadata.egress)
            if canaries.container.aws and not aws:
                plan.unavailable.append("aws: this session has no AWS access")
            if canaries.container.network and not network:
                plan.unavailable.append("network: needs egress: allowlist (on an open network, nothing sees a "
                                        "decoy host used)")
            extra, problems = load_templates(self.layout.base / TEMPLATES_DIR)
            for problem in problems:
                print(f"Canaries: a template of yours is left out: {problem}")
            account = next((a for a in self.metadata.accounts if a), None)
            first = self.metadata.profiles[0] if self.metadata.profiles else None
            region = (self.metadata.regions.get(first) if first else None) or self.config.region or "us-east-1"
            made = generate(aws, network, account, region, extra)
            plan.decoys, plan.files = made.decoys, made.files
        # The computer's token, where it is written now (a remote session's instance has none: remote_config).
        plan.host_tokens = active_tokens(self.layout.base)
        if canaries.host_on:
            planted = read_state(self.layout.base)["planted"]
            missing = [p for p in wanted_files(canaries.host, self.config_path or DEFAULT_CONFIG_PATH)
                       if p not in planted]
            if missing:
                print(f"Canaries: the host lines for {', '.join(missing)} are not written yet: `cactus settings canaries` "
                      f"shows them and asks you first.")
        for reason in plan.unavailable:
            print(f"Canaries: {reason}.")
        if plan.empty:
            return
        save_plan(plan, self.session_dir)
        self.canaries = CanaryWatch(self, plan, self._alerts.put,
                                    find_container=lambda: running_container(self.workspace_path))
        self.canaries.start()
        kinds = sorted({d.kind for d in plan.decoys})
        print("Canaries (experimental): "
              + (f"{len(plan.files)} decoy file(s) for the container ({', '.join(kinds)})" if plan.files else "")
              + (", " if plan.files and plan.host_tokens else "")
              + ("your computer's token watched for" if plan.host_tokens else "")
              + "; a use raises a critical alert.")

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
        """
        channel.notify: the session's own chat on the mobile device (localchat.py), its requests answerable
        there too. Only for a session the Web UI's server runs: a terminal's prompt answers alone.
        """
        channel = self.config.channel
        if not (channel.enabled and channel.notify):
            return
        if self.phone_hooks is None:
            print("Channel: channel.notify gives a chat only to a session started from the Web UI or VS Code "
                  "(here the terminal answers the requests): nothing goes to the mobile device.")
            return
        from .localchat import LocalChat

        self._phone = LocalChat(self, self.phone_hooks)
        self._phone.start()

    def checks_for(self, request_id: str, state: ProfileState, request: Any, warnings: list[str]) -> CheckOutcome:
        """The checks on a request (_check_policy), run once however many ask: the Web UI's panel, the chat."""
        digest = hashlib.sha256(json.dumps(request.statements, sort_keys=True, default=str).encode()).hexdigest()
        with self._checks_lock:
            entry = self._checks_done.setdefault(f"{request_id}:{digest}", [threading.Lock(), None])
        with entry[0]:
            if entry[1] is None:
                entry[1] = self._check_policy(state, request.statements, request, warnings)
            return entry[1]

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
        # The workspace's SSH remotes, read before the container runs: a key's host keys are pinned for them.
        self._ssh_hosts = ssh_remote_hosts(Path(self.workspace_path))
        try:
            self.git = prepare_git(self.config.git, self.layout.git_dir(self.session_id), ssh_hosts=self._ssh_hosts)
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

        Approval widens the profile's session policy, scopes new credentials
        at once and rewrites its credential file; `A` also persists the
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
            PolicyError: the resulting session policy would not fit its layer.
        """
        if incoming.error:
            raise RequestError(incoming.error)
        if self.credentials_revoked:
            raise RequestError("the user revoked this session's AWS credentials; nothing can be granted")
        request = parse_request(incoming.id, incoming.data, [s.name for s in self._states])
        state = next(s for s in self._states if s.name == request.profile)
        if request.authorization_id:
            self._troubleshoot(state, request)
        mine = {g.id: g for g in self.grants if g.profile == state.name}
        removed = [mine[i] for i in request.remove if i in mine]
        unknown = [i for i in request.remove if i not in mine]
        if unknown:
            request.notes.append(f"remove: no granted permission {', '.join(unknown)} on profile {state.name}; ignored")
        from .permissions import statement_actions
        asked = [a for st in request.statements if st.get("Effect") == "Allow" for a in statement_actions(st)]
        outside = state.policy.outside_ceiling(asked)
        if outside:
            request.notes.append(f"outside the ceiling (ceiling:), denied even if approved: {', '.join(outside)}")
        guarded = state.policy.guard_denied(asked)
        if guarded:
            request.notes.append(f"denied by this session's guards even if approved (a wildcard: in part): "
                                 f"{', '.join(guarded)}")
        remaining = without_statements(state.policy.grants, [st for g in removed for st in g.statements])
        try:
            candidate = state.policy.with_grants(remaining + request.statements)
        except PolicyError as e:
            raise PolicyError(f"{e}. Send a smaller request (fewer or narrower statements), or give back "
                              f"permissions you no longer need with \"remove\": [<request id>]") from e
        return request, state, removed, candidate

    def _troubleshoot(self, state: ProfileState, request: Any) -> None:
        """
        Read the denial behind a request (its `authorization_id`) with the user's own credentials, on the host:
        what it says goes to the user as warnings (request.notes), never to the container. A request without
        statements gets exactly what the session policy denied, when that is what denied it.

        The answer is kept per request: the Web UI and the phone prepare a request again when it is answered.

        Raises:
            RequestError: no statements were sent and none can be built from the denial.
        """
        region = request.region or state.region
        key = (request.id, request.authorization_id, region)
        found = self._troubleshooting.get(key)
        if found is None:
            # A global service's denials (IAM's) are recorded in us-east-1, whatever the profile's region.
            for where in dict.fromkeys([region, "us-east-1"]):
                try:
                    found = troubleshoot(troubleshooter_client(state.name, where), request.authorization_id)
                except Exception as e:  # advisory: the client could not even be built (no region, no profile)
                    found = Troubleshooting(request.authorization_id, error=clean_line(str(e))[:300])
                if not found.missing:
                    break
            self._troubleshooting[key] = found
        if not request.statements:
            precise = found.statements()
            if precise:
                request.statements = parse_statements(precise, request.id, request.notes)
                request.from_denial = True
                request.notes.append("statements built by the host from the denied call (Access Troubleshooter)")
            elif not request.remove:
                raise RequestError("no permission to grant could be worked out from this authorization ID (what "
                                   "denied the call may be outside this session's policy, or its details are not "
                                   "recorded yet): send the statements, or ask the user")
        request.notes += found.notes(request.statements)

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
                               "allowed domain, or AWS sign-in, whose credentials only the host issues), which "
                               "comes before the allowlist; only the user's configuration can lift it (egress.undeny)")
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
        if not request.statements:
            self._give_back(request, state, removed, candidate)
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
                    # The fix only deletes: the review of the request, or its refusal, still stands.
                    review, refused = outcome.review, outcome.review_refused
                    outcome = self._check_policy(state, request.statements)
                    outcome.review, outcome.review_refused = review, refused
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
            rechecked = self._check_policy(state, request.statements) if rerun_checks else None
            if rechecked is not None:
                # A refused review is about the request and its chat, which the edit does not change: still said.
                rechecked.review_refused = outcome.review_refused
            analyzer_lines = rechecked.describe() if rechecked is not None else [
                line for line in outcome.describe() if line.startswith("AI REVIEW ")]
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

        previous = state.policy
        previous_expiry = state.credentials.expiration if state.credentials else None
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
            try:
                self._scope(state)
                self._write_credentials()
            except (ClientError, BotoCoreError, ScopeError) as e:
                state.policy = previous
                failed = e
        if failed is not None:
            call = "AssumeRole" if state.role else "GetScopedCredentials"
            message = f"{call} with the new policy failed ({failed}); the session keeps its previous policy"
            print(f"Request {request.id}: {message}.")
            channel.log(request.id, STATUS_REJECTED, message, original, original_warnings, answer, extra=edit_record)
            channel.respond(request.id, STATUS_REJECTED, message)
            return

        # Permissions given back: gone from the new credentials; saved ones go
        # from the workspace. A copy of the earlier credentials keeps them until it expires.
        removal_notes: list[str] = []
        if removed:
            saved = [st for g in removed if g.scope == "workspace" for st in g.statements]
            if saved:
                warning = self._unsave_grants(state.name, saved)
                if warning:
                    removal_notes.append(warning)
            self.grants = [g for g in self.grants if g not in removed]
            note, warning = self._earlier_credentials(state, previous_expiry)
            if warning:
                removal_notes.append(note)
            else:
                print(f"  {note}.")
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
        elif original.from_denial:
            message = (f"approved for {scope} (profile {state.name}): the statements were built from the denied "
                       f"call; the permission granted is the 'statements' field of this answer. {propagation}{gave_back}")
        else:
            message = f"approved for {scope} (profile {state.name}). {propagation}{gave_back}"
        how = f", changed by {changed_by}" if edited else ""
        print(f"Request {request.id}: approved ({scope}{how}); new credentials written for {state.name}.")
        channel.log(request.id, STATUS_APPROVED, message, original, original_warnings, answer,
                    extra={**edit_record, "inline_policy_chars": len(candidate.inline_document),
                           **({"removal_warnings": removal_notes} if removal_notes else {})})
        granted = ({"statements": request.statements, "diff": diff} if edited
                   else {"statements": request.statements} if original.from_denial else {})
        channel.respond(request.id, STATUS_APPROVED, message,
                        extra={"edited": edited, **granted, **({"removed": [g.id for g in removed]} if removed else {})})

    def _give_back(self, request: Any, state: ProfileState, removed: list[Grant], candidate: ResolvedPolicy) -> None:
        """
        A request that only gives permissions back (`remove`, no statements): applied at once, never asked.

        It can only narrow the session, so there is nothing for the user to approve, and asking would keep a
        permission the agent no longer wants for as long as nobody answers. What changes for later sessions
        stays the user's: a grant saved for the workspace leaves this session only, its saved copy is removed
        on the Permissions page (Workspace). Recorded in the requests log (`given_back`) and in `given_back`,
        which the Permissions page lists as given back by the agent.
        """
        channel = self._channel
        if not removed:
            message = f"nothing to give back: {'; '.join(request.notes) or 'no grant named'}"
            channel.log(request.id, STATUS_REJECTED, message, request, request.notes)
            channel.respond(request.id, STATUS_REJECTED, message)
            return
        ids = [g.id for g in removed]
        kept = [g.id for g in removed if g.scope == "workspace"]
        previous, previous_expiry = state.policy, state.credentials.expiration if state.credentials else None
        failed: Optional[Exception] = None
        with self._lock:  # as for an approval: no renewal between the change and its rollback
            if self.credentials_revoked:
                revoked = "the user revoked this session's AWS credentials; there is nothing left to give back"
                channel.log(request.id, STATUS_REJECTED, revoked, request)
                channel.respond(request.id, STATUS_REJECTED, revoked)
                return
            state.policy = candidate
            try:
                self._scope(state)
                self._write_credentials()
            except (ClientError, BotoCoreError, ScopeError) as e:
                state.policy = previous
                failed = e
        if failed is not None:
            call = "AssumeRole" if state.role else "GetScopedCredentials"
            message = f"{call} without the permissions given back failed ({failed}); the session keeps them"
            channel.log(request.id, STATUS_REJECTED, message, request)
            channel.respond(request.id, STATUS_REJECTED, message)
            return
        self.grants = [g for g in self.grants if g not in removed]
        at = _now()
        self.given_back += [{"id": g.id, "profile": g.profile, "scope": g.scope, "statements": g.statements,
                             "request_id": request.id, "reason": request.reason, "at": at} for g in removed]
        copies, _ = self._earlier_credentials(state, previous_expiry)
        self.metadata.session_policies[state.name] = state.policy.to_dict()
        save_metadata(self.metadata, self.session_dir)
        self._write_managed()
        message = (f"given back: {', '.join(ids)} taken away now; new credentials written for {state.name}."
                   + (f" {', '.join(kept)} stays saved for later sessions on this workspace: only the user removes "
                      f"a saved permission." if kept else ""))
        print(f"\nRequest {request.id}: the agent gave back {', '.join(ids)} on {state.name}; applied at once "
              f"(it only narrows the session). {copies}")
        channel.log(request.id, STATUS_GIVEN_BACK, message, request, request.notes, "given_back",
                    extra={"removed": ids, "copies_note": copies})
        channel.respond(request.id, STATUS_APPROVED, message, extra={"removed": ids})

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
            # Approved in this session: kept when the allowlist is written again (_rewrite_allowlist).
            self._egress_granted = list(dict.fromkeys([*self._egress_granted, *request.hosts]))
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

    @staticmethod
    def _copies_note(state: ProfileState, expiry: Optional[datetime]) -> str:
        """
        What a copy of the scoped credentials issued before a change can still
        do: STS cannot cancel them apart from the user's own session, so a copy
        keeps what was taken away until it expires. (A role's are revoked:
        _earlier_credentials.)
        """
        until = expiry.astimezone().strftime("%H:%M %Z") if expiry else "they expire"
        return (f"[{state.name}] a copy of the earlier credentials keeps the permission until {until} "
                f"(scoped credentials cannot be revoked apart from your own session)")

    def _earlier_credentials(self, state: ProfileState, previous_expiry: Optional[datetime]) -> tuple[str, bool]:
        """
        After new credentials without what was taken back (a give-back, a removal with a request): a role's
        earlier credentials are revoked in IAM, as remove_grants does; scoped ones cannot be. The note for
        the user, and whether it is a warning (a copy may still use what was taken back).
        """
        if not state.role:
            return self._copies_note(state, previous_expiry), True
        failed = self._revoke_older_credentials(state, self._issued_at(state))
        if failed:
            return failed, True
        return f"[{state.name}] the earlier credentials were revoked in AWS", False

    @_one_change_at_a_time
    def remove_grants(self, grant_ids: Optional[list[str]] = None) -> list[str]:
        """
        Take granted permissions away mid-session: those in `grant_ids`, or all
        of them. The container keeps running.

        For each profile concerned new credentials are scoped without the
        removed statements and the credential file rewritten; a grant saved
        for the workspace is also removed from its file, so later sessions do
        not get it back. A copy of the earlier credentials keeps the
        permission until it expires (at most SCOPED_DURATION): the warnings
        say until when.

        Returns:
            Warnings for the user: how long earlier copies stay valid, a
            workspace file that could not be updated.

        Raises:
            SessionError: an unknown grant, credentials already revoked, or
                scoping with the reduced policy failed (nothing changed for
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
            previous_expiry = state.credentials.expiration if state.credentials else None
            failed: Optional[Exception] = None
            with self._lock:  # as in _handle_request: no renewal between the change and its rollback
                if self.credentials_revoked:  # revoked meanwhile: every credential is gone already
                    raise SessionError("this session's AWS credentials were revoked; there is nothing left to remove")
                state.policy = previous.with_grants(without_statements(previous.grants, removed))
                try:
                    self._scope(state)
                    self._write_credentials()
                except (ClientError, BotoCoreError, ScopeError) as e:
                    state.policy = previous
                    failed = e
            if failed is not None:
                call = "AssumeRole" if state.role else "GetScopedCredentials"
                raise SessionError(f"{call} without the removed permissions failed for {profile} "
                                   f"({failed}); the session keeps them") from failed

            saved = [st for g in mine if g.scope == "workspace" for st in g.statements]
            if saved:
                warning = self._unsave_grants(profile, saved)
                if warning:
                    warnings.append(warning)
            self.grants = [g for g in self.grants if g not in mine]
            self.metadata.session_policies[profile] = state.policy.to_dict()
            if state.role:
                # The role's own way: credentials issued before the new ones are denied in IAM (revoke.py).
                warning = self._revoke_older_credentials(state, self._issued_at(state))
                if warning:
                    warnings.append(warning)
                revoked = "" if warning else " and the previous credentials revoked"
                print(f"[{profile}] {len(mine)} granted permission(s) removed; new credentials written{revoked}.")
                copies = None if warning is None else (previous_expiry.isoformat() if previous_expiry else None)
            else:
                warnings.append(self._copies_note(state, previous_expiry))
                print(f"[{profile}] {len(mine)} granted permission(s) removed; new credentials written.")
                copies = previous_expiry.isoformat() if previous_expiry else None
            if self._channel:
                for grant in mine:
                    self._channel.log(grant.id, "revoked", f"permission removed by the user ({grant.scope})",
                                      extra={"statements": grant.statements, "copies_valid_until": copies})

        save_metadata(self.metadata, self.session_dir)
        if self.config.ask_access:
            self._write_managed()
        if chosen:
            self.notify_agent(f"The user took back granted permission(s) {', '.join(g.id for g in chosen)}: what "
                              f"they allowed is now denied. Ask again with cactus-perm if the task still needs it.")
        return warnings

    @_one_change_at_a_time
    def reconfigure(self, config: Config, options: dict[str, Any]) -> list[str]:
        """
        Change a running session, the container left as it is: its AWS access (_reconfigure_aws), and what
        the container's git and the egress proxy read at each use (LIVE_GIT_FIELDS, LIVE_EGRESS_FIELDS): the
        session's git config, tokens and key, and the allowlist. The git files are written aside first, so
        a token that cannot be read stops the change before anything applies; then the AWS access changes;
        then the git files replace the old ones (one rename each: git never reads half a file) and the proxy's
        list is rewritten. The agent is told what changed (notify_agent).

        Raises:
            SessionError: the change cannot be applied: the session keeps what it had.
        """
        self.changed_other = False
        git_changed = self._git_fields(config.git) != self._git_fields(self.config.git)
        egress_changed = self._egress_fields(config) != self._egress_fields(self.config)
        staged = self._stage_git(config.git) if git_changed else None
        try:
            if self.config.no_aws and config.no_aws:
                self.metadata.start_options = options
                save_metadata(self.metadata, self.session_dir)
                warnings: list[str] = [NOTHING_CHANGES_AWS]
            else:
                warnings = self._reconfigure_aws(config, options)
            aws_changed = warnings != [NOTHING_CHANGES_AWS]
            if not (git_changed or egress_changed):
                if aws_changed:
                    self.notify_agent("The user changed this session's AWS access (profiles, session policies, "
                                      "region or guards) while it runs: read the AWS access table of your "
                                      "instructions again before the next AWS call.")
                return warnings
            for_user: list[str] = []
            notes = self._apply_git(staged, config.git, for_user) if staged is not None else []
            if egress_changed:
                notes += self._apply_egress(config)
        finally:
            if staged is not None:
                shutil.rmtree(staged[0], ignore_errors=True)
        self.changed_other = True
        save_metadata(self.metadata, self.session_dir)
        self._write_managed()
        for note in [*notes, *for_user]:
            print(f"\n{note}")
        if self._channel:
            self._channel.log("session", "reconfigured", "; ".join([*notes, *for_user]), extra={"warnings": warnings})
        self.notify_agent("The user changed this session while it runs: " + " ".join(
            [*notes, *(["Its AWS access changed too."] if aws_changed else [])]) +
            " Your instructions say what applies now: read them again before relying on what changed.")
        return [*(w for w in warnings if w != NOTHING_CHANGES_AWS), *notes, *for_user]

    @staticmethod
    def _git_fields(git: GitConfig) -> tuple:
        return tuple(getattr(git, name) for name in LIVE_GIT_FIELDS)

    @staticmethod
    def _egress_fields(config: Config) -> tuple:
        return tuple(getattr(config.egress, name) for name in LIVE_EGRESS_FIELDS)

    def _stage_git(self, git: GitConfig) -> tuple[Path, GitSetup]:
        """The session's git files for `git`, written aside (tokens read now). Raises SessionError."""
        staging = Path(tempfile.mkdtemp(prefix="git-next-", dir=self.session_dir))
        try:
            return staging, prepare_git(git, staging, ssh_hosts=self._ssh_hosts)
        except (GitAccessError, OSError) as e:
            shutil.rmtree(staging, ignore_errors=True)
            raise SessionError(f"git: {e}; the session keeps what it had") from e

    def _apply_git(self, staged: tuple[Path, GitSetup], git: GitConfig, for_user: list[str]) -> list[str]:
        """
        The staged git files moved over the session's, which the container reads through a directory
        mount (a file replaced in it is what git reads next); what the new config no longer has is deleted.
        The token hosts follow in the allowlist: a new one is added, one no longer named is taken out (unless
        something else allows it). A token taken away may still be in a copy the agent made: said to the user
        (`for_user`), not to the agent.
        """
        staging, setup = staged
        target = self.layout.git_dir(self.session_id)
        names = {p.name for p in staging.iterdir()}
        for name in names:
            os.replace(staging / name, target / name)
        for name in (GIT_CREDENTIALS_FILE, GIT_SSH_KEY_FILE, GIT_KNOWN_HOSTS_FILE, GIT_HELPER):
            if name not in names:
                (target / name).unlink(missing_ok=True)
        old_hosts = set(self.config.git.hosts)
        had_key = bool(self.git and self.git.ssh_key)
        self.git = setup
        self.config = replace(self.config, git=replace(self.config.git, **{n: getattr(git, n) for n in LIVE_GIT_FIELDS}))
        self.metadata.git = {**(self.metadata.git or {}), **setup.to_dict()}
        if self.egress is not None and self.egress.config_file is not None and old_hosts != set(self.config.git.hosts):
            self._rewrite_allowlist()
        taken = sorted(old_hosts - set(self.config.git.hosts))
        if taken or (had_key and not setup.ssh_key):
            what = ", ".join([*(f"the token for {h}" for h in taken), *(["the SSH key"] if had_key and not setup.ssh_key
                                                                          else [])])
            for_user.append(f"Taken out of the session: {what}. The agent could read it while it was there: revoke it "
                            f"where it was issued if it must no longer work.")
        return [setup.describe() + "."]

    def _rewrite_allowlist(self) -> dict[str, Any]:
        """
        The proxy's allowlist written again from the session's config, the hosts saved for the workspace and
        those approved in this session (_egress_granted); the proxy reads it at its next connection. The
        upstream's sign-in stays in the proxy's environment.
        """
        approved = saved_hosts(self.layout.workspace_egress_file(self.ws_hash))
        policy = egress_policy(self.config, [*approved, *self._egress_granted])
        policy.pop(EGRESS_CREDENTIALS_KEY, None)
        replace_policy(self.egress, policy)
        # The record keeps the hosts approved in the session (the agent's instructions and the report list them).
        approved_here = (self.metadata.egress or {}).get("approved")
        self.metadata.egress = {**self.egress.to_dict(), **({"approved": approved_here} if approved_here else {})}
        return policy

    def _apply_egress(self, config: Config) -> list[str]:
        """
        The allowlist's own lists (egress.allow, deny, undeny, packages) changed: the proxy's file is written
        again, which it reads at each connection. The hosts approved earlier (this session's requests and the
        workspace's saved ones) stay. Without the allowlist there is no list to change: the config keeps them
        for the next start.
        """
        egress = replace(self.config.egress, **{n: getattr(config.egress, n) for n in LIVE_EGRESS_FIELDS})
        before, self.config = self.config, replace(self.config, egress=egress)
        if self.egress is None or self.egress.config_file is None:
            return ["Egress lists changed; this session's network is open, so they apply from its next start."]
        try:
            policy = self._rewrite_allowlist()
        except OSError:
            self.config = before  # the proxy still reads the old list
            raise
        return [f"Egress allowlist changed: {len(policy['allow'])} hosts allowed, {len(policy['deny'])} denied "
                f"(the proxy applies it at its next connection)."]

    def _reconfigure_aws(self, config: Config, options: dict[str, Any]) -> list[str]:
        """
        Change a running session's AWS access, the container left as it is: the profiles (added, removed),
        their credentials (scoped or a cactus role), session policies, ceiling and region, and the escalation,
        exfiltration and destructive guards (LIVE_CONFIG_FIELDS, the exfiltration guard's level). Everything
        else of `config` is ignored: the caller refuses a change to it first (options_needing_restart).

        Done as a start does it, then applied at once: every profile is resolved and its new credentials
        issued before anything is written, so a failure changes nothing. A profile whose layers are the same
        keeps its credentials. Grants carry over: the workspace's saved ones (but those the agent gave back)
        and this session's, on the profiles that stay. The new credential files and AWS config replace the
        old ones (a removed profile's file is deleted), the agent's instructions are rewritten, and the change
        is recorded in the requests log. As with a grant taken back, a copy of earlier scoped credentials
        keeps the earlier permissions until it expires, which the warnings say; a role's are revoked in IAM.

        Raises:
            SessionError: the change cannot be applied (no AWS in the session, credentials revoked, a policy
                that does not resolve or fit, STS refused): the session keeps what it had.
        """
        if self.config.no_aws or config.no_aws:
            raise SessionError("AWS access cannot be added to or removed from a running session: stop it and "
                               "start it again (to end it now, revoke its AWS credentials)")
        if self.credentials_revoked:
            raise SessionError("this session's AWS credentials were revoked: start a new session for AWS access")
        new = replace(self.config, **{name: getattr(config, name) for name in LIVE_CONFIG_FIELDS},
                      egress=replace(self.config.egress, exfiltration_guard=config.egress.exfiltration_guard))
        try:
            profiles = expand_profiles(new.profiles, self._available_profiles())
            specs = {p: select_spec(p, new.policies) for p in profiles}
            for spec in specs.values():
                if spec.inline_file:
                    load_inline_file(spec.inline_file)
            saved = {p: load_grants(self.layout.workspace_policy_file(self.ws_hash, p)) for p in profiles}
        except PolicyError as e:
            raise SessionError(str(e)) from e
        if new.auth.bedrock and new.auth.agent_profile in profiles:
            raise SessionError(f"profile {new.auth.agent_profile!r} is auth.agent_profile: it cannot also be a "
                               f"session profile")
        given_back = {p: [st for g in self.given_back if g["profile"] == p and g["scope"] == "workspace"
                          for st in g["statements"]] for p in profiles}
        grants: list[Grant] = []
        for p in profiles:
            # The grants this session holds keep their ids (an `always` one approved here is its request's,
            # which a give-back names), a saved one while the file still has it; what the file holds beyond
            # them (a profile added now, a grant saved by another session) is `saved-<profile>`.
            unclaimed = without_statements(saved[p], given_back[p])
            kept: list[Grant] = []
            for grant in (g for g in self.grants if g.profile == p):
                if grant.scope == "session":
                    kept.append(grant)
                elif not without_statements(grant.statements, unclaimed):
                    unclaimed = without_statements(unclaimed, grant.statements)
                    kept.append(grant)
            if unclaimed:
                earlier = next((i for i, g in enumerate(kept) if g.id == f"saved-{p}"), None)
                if earlier is not None:
                    kept[earlier] = replace(kept[earlier], statements=kept[earlier].statements + unclaimed)
                else:
                    kept.insert(0, Grant(id=f"saved-{p}", profile=p, statements=unclaimed, scope="workspace",
                                         reason="saved for this workspace by an earlier approval ('always')"))
            grants += kept

        before = copy.deepcopy(self.metadata)
        self.metadata.start_options = options
        self.metadata.guard_raised = {}
        old_states = {s.name: s for s in self._states}
        try:
            states = [self._prepare_profile(p, specs[p], [st for g in grants if g.profile == p for st in g.statements],
                                            config=new, record=False) for p in profiles]
            self._refuse_shared_roles(states)
            self._guard_broad_profiles(states, new)
        except BaseException as e:  # whatever failed, the record stays what the session still applies
            self.metadata = before
            if isinstance(e, (ClientError, BotoCoreError)):
                raise SessionError(f"the profiles could not be read ({e}); the session keeps its access") from e
            raise
        # A profile whose credentials would be issued with the same layers keeps the ones it has.
        unchanged = {s.name for s in states if s.name in old_states and _same_access(old_states[s.name], s)}
        states = [old_states[s.name] if s.name in unchanged else s for s in states]
        fresh = [s for s in states if s.name not in unchanged]
        removed = [s for name, s in old_states.items() if name not in {x.name for x in states}]
        if not fresh and not removed:
            self.metadata = before
            self.metadata.start_options = options
            self.config, self.grants = new, grants
            save_metadata(self.metadata, self.session_dir)
            return [NOTHING_CHANGES_AWS]

        with self._lock:  # no renewal between the new credentials and the files that hold them
            if self.credentials_revoked:
                self.metadata = before
                raise SessionError("this session's AWS credentials were revoked meanwhile")
            try:
                for state in fresh:
                    self._scope(state)
            except (ClientError, BotoCoreError, ScopeError, ValueError) as e:
                self.metadata = before
                raise SessionError(f"new credentials could not be issued ({e}); the session keeps its access") from e
            self.config, self._states, self.grants = new, states, grants
            for state in removed:
                try:
                    (self.aws_dir / f"{state.name}.json").unlink(missing_ok=True)
                except OSError as e:
                    print(f"Warning: cannot delete the credential file of {state.name}: {e}")
            for state in states:
                self._record_profile(state)
            self._write_credentials()
        if self._rotator:
            for state in fresh:
                self._rotator.expire_by(state.credentials.expiration)
        if self._login_watch is not None:
            self._login_watch.profiles = [s.name for s in states] + (
                [self._agent_profile.name] if self._agent_profile else [])

        warnings: list[str] = []
        for old in [old_states[s.name] for s in fresh if s.name in old_states] + removed:
            # One profile per role (_refuse_shared_roles): the one on this role now, if any, was just issued.
            now_on = next((s for s in states if old.role and s.role and s.role.role_arn == old.role.role_arn), None)
            if old.role and now_on is not None:
                # The role's own way, as for a grant taken back: what it issued before the new credentials.
                warning = self._revoke_older_credentials(old, self._issued_at(now_on))
            elif old.role:
                warning = self._revoke_older_credentials(old, cutoff_now())
            else:  # scoped: its copies expire
                warning = self._copies_note(old, old.credentials.expiration) if old.credentials else None
            if warning:
                warnings.append(warning)
        if self.config.aws_mcp and set(profiles) != set(old_states):
            warnings.append("mcp_only: the AWS MCP Server sees the new profiles once it restarts (in the agent, "
                            "or with the next session)")
        save_metadata(self.metadata, self.session_dir)
        self._write_managed()
        summary = (f"AWS access changed by the user: {', '.join(s.name for s in fresh) or 'no profile'} given new "
                   f"credentials" + (f", {', '.join(s.name for s in removed)} removed" if removed else ""))
        print(f"\n{summary}.")
        if self._channel:
            self._channel.log("session", "reconfigured", summary,
                              extra={"profiles": [s.name for s in states], "removed": [s.name for s in removed],
                                     "session_policies": {s.name: s.policy.to_dict() for s in fresh},
                                     "warnings": warnings})
        return warnings

    def revoke_credentials(self) -> list[str]:
        """
        End the session's AWS access and leave the container running: renewal
        stops, the credential files are deleted (the AWS CLI in the container
        fails from then on) and permission requests are refused. A copy of
        the last credentials stays valid until it expires (at most
        SCOPED_DURATION): STS cannot cancel scoped credentials apart from the
        user's own session, and the warnings say until when.

        Not one change at a time (_changes): a permission question open in the
        terminal holds that lock until it is answered, and a revocation (the
        budget's enforce, the phone) must not wait for it. `_lock` is enough:
        an approval or a removal checks `credentials_revoked` under it.

        Returns:
            Warnings: until when each profile's last credentials stay valid.
        """
        # Under the lock: a renewal in progress finishes first, and its file is deleted below with the rest.
        with self._lock:
            if self.credentials_revoked:  # here, not before the lock: two revocations at once revoke once
                return []
            # A role's: past its latest credentials by STS's clock as well as by the host's, whichever
            # is later, so a host clock that is behind leaves none of them valid (revoke.issued_at).
            now = cutoff_now()
            cutoffs = {s.name: max(now, self._issued_at(s) + timedelta(seconds=1))
                       for s in self._states if s.role and s.credentials}
            self.credentials_revoked = True
            for state in self._states:
                try:
                    (self.aws_dir / f"{state.name}.json").unlink(missing_ok=True)
                except OSError as e:
                    print(f"Warning: cannot delete the credential file of {state.name}: {e}")
        if self._rotator and not self._agent_profile:  # the agent's Bedrock access keeps renewing
            self._rotator.stop()
        # A role's are revoked in IAM; scoped ones stay valid until they expire, which the notes say.
        failed = [w for s in self._states if s.name in cutoffs
                  if (w := self._revoke_older_credentials(s, cutoffs[s.name]))]
        warnings = [*failed, *(self._copies_note(s, s.credentials.expiration)
                               for s in self._states if s.credentials and not s.role)]
        if remove_git_tokens(self.layout.git_dir(self.session_id)):
            warnings.append("git tokens removed from the container; revoke them at the git host too if they may "
                            "have been copied (the container could read them)")
        if self._agent_profile:
            print(f"AWS credentials of the session withdrawn; the container keeps running with only "
                  f"{agents_title(self.agents)}'s own Bedrock profile {self._agent_profile.name} (stop the session to end "
                  f"that too).")
        else:
            print("AWS credentials withdrawn; the container keeps running without AWS access.")
        if self._channel:
            self._channel.log("session", "revoked", "the user revoked the session's AWS credentials",
                              extra={"copies_valid_until": {s.name: s.credentials.expiration.isoformat()
                                                            for s in self._states if s.credentials and not s.role},
                                     "revocation_failed": failed})
        self.notify_agent("The user revoked this session's AWS credentials (and its git tokens): AWS calls now "
                          "fail and permission requests are refused. Do not look for other credentials; tell the "
                          "user what is left to do.")
        return warnings

    def notify_agent(self, text: str) -> None:
        """
        Tell the agent something the user changed while it works (a reconfigure, permissions taken back, the
        credentials revoked): Claude Code gets it with the answer to its next prompt or tool call (journal.py,
        Journal.notify). Text the host writes, never what the container wrote. Without the journal, or for
        Codex, the rewritten instructions and failing calls are what it meets.
        """
        if self.journal is not None:
            self.journal.notify(text)

    # --- the optional cactus role: revocation in IAM ----------------------------

    @staticmethod
    def _issued_at(state: ProfileState) -> datetime:
        """
        When STS issued a role profile's current credentials, by its own clock: AssumeRole's, which the
        scoped layers on it share (`aws:TokenIssueTime`), so their own expiration is never used.
        """
        return issued_at((state.role_credentials or state.credentials).expiration, state.role.duration_seconds)

    def _revoke_older_credentials(self, state: ProfileState, cutoff: datetime) -> Optional[str]:
        """Deny this session's role credentials issued before `cutoff` (revoke.py); a warning when that fails."""
        role_name = state.role.role_arn.rsplit("/", 1)[-1]
        try:
            with role_lock(self.layout.base, state.role.role_arn):
                revoke_older_credentials(self._iam_client(state), role_name, state.role.session_name, cutoff)
        except (RevokeError, ClientError, BotoCoreError, OSError) as e:
            return (f"[{state.name}] the credentials issued before {cutoff.isoformat()} could not be revoked in AWS "
                    f"and stay valid until they expire ({SCOPED_DURATION // 60} minutes at most): {e}")
        return None

    def _iam_client(self, state: ProfileState) -> Any:
        """
        IAM in the role's account, on the host: with the profile's own credentials, or, for a role assumed
        from another profile (`roles:` own, {role, source}), the role itself assumed without the session
        policy under another session name, which the session's revocation entries do not match.
        """
        if not state.role.host_source:
            return state.boto_session.client("iam")
        extra = {"ExternalId": state.role.external_id} if state.role.external_id else {}
        issued = sts_client(state.boto_session, state.region).assume_role(
            RoleArn=state.role.role_arn, RoleSessionName=f"host-{self.session_id.removeprefix('cactus-')}",
            **extra)["Credentials"]
        return boto3.Session(aws_access_key_id=issued["AccessKeyId"], aws_secret_access_key=issued["SecretAccessKey"],
                             aws_session_token=issued["SessionToken"], region_name=state.region).client("iam")

    def _prune_revocations(self, state: ProfileState) -> None:
        """
        Tidy the role's RevokedSessions before using it: entries of
        earlier revocations deny nothing once their credentials have expired,
        and the policy goes when none is left. Best effort, with the user's own
        credentials: a start never fails because of it, and a user without
        the IAM permissions (who could not revoke either) is not told.
        """
        role_name = state.role.role_arn.rsplit("/", 1)[-1]
        try:
            with role_lock(self.layout.base, state.role.role_arn):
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
            outcome.review, error, refused = self._ai_review(state, request, warnings or [])
            if refused:
                outcome.review_refused = error
            elif error:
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

    def _ai_review(self, state: ProfileState, request: Any,
                   warnings: list[str]) -> tuple[Optional[dict[str, Any]], Optional[str], bool]:
        """
        The AI review of a request: (review, None, False), (None, why it did not run, False), or after the
        model refused (review of the request alone or None, what to inspect by hand, True).

        Reads the user's own messages from the workspace's transcript, so the
        review can compare the request with the task the user actually gave.
        """
        from .analyzer import AnalysisError, AnalysisRefused, analysis_sandbox
        from .bedrock import BedrockError, analysis_client
        from .redact import redact
        from .refusal import REFUSAL_REASON
        from .review import build_evidence, reviewed_despite_refusal, run_review, run_review_on_bedrock, session_chat

        policy = {"account": state.account_id, "scoped_from": credentials_source(state),
                  "managed": [describe_managed(a) for a in state.policy.managed_arns],
                  "inline": describe_inline(state.policy)}
        try:
            chat = session_chat(self.chat_sources(), self.metadata.start_time, self.layout.journal_dir(self.session_id))
            # What the reviewer does not need leaves the prompt (redact.py).
            evidence, _redacted = redact(build_evidence(request, warnings, policy, chat))
            print(f"AI review of request {request.id} running (up to a few minutes)...")
            if self.config.analysis.bedrock:
                client, region = analysis_client(self.config)

                def review_once(part: dict[str, Any], left_out: Optional[list[str]] = None) -> dict[str, Any]:
                    return run_review_on_bedrock(part, client, region, left_out)
            else:
                sandbox = analysis_sandbox(self.config, self.layout)

                def review_once(part: dict[str, Any], left_out: Optional[list[str]] = None) -> dict[str, Any]:
                    return run_review(part, self.session_dir / f"review-{request.id}", sandbox.image,
                                      sandbox.token_file, sandbox.login_file, left_out=left_out,
                                      egress=analysis_policy(self.config), agent=sandbox.agent,
                                      bedrock=sandbox.bedrock, other_logins_from=sandbox.other_logins)
            try:
                return review_once(evidence), None, False
            except AnalysisRefused:
                # Session data blinded the reviewer: said as such, never as a plain failure (refusal.py).
                print(f"AI review of request {request.id}: the model refused; once more without the session's chat...")
                try:
                    return (*reviewed_despite_refusal(evidence, review_once), True)
                except (AnalysisError, BedrockError) as e:
                    return None, f"{REFUSAL_REASON}; the retry without the session's chat failed: {e}", True
        except (AnalysisError, BedrockError) as e:
            return None, str(e), False
        except Exception as e:  # advisory: never in the way of the answer
            return None, repr(e), False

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
    if meta.session_policies:
        entries = []
        for profile in meta.profiles or list(meta.session_policies):
            policy = meta.session_policies.get(profile) or {}
            parts = [describe_managed(arn) for arn in policy.get("managed") or []]
            if policy.get("inline_file"):
                parts.append("inline")
            entries.append(f"{profile}={'+'.join(parts) or 'grants only'}")
        return entries
    options = meta.start_options or {}
    return [] if options.get("no_aws") else list(options.get("permissions") or [])


def account_deny(account_id: str, config: Config, extra_deny: dict[str, list[dict[str, Any]]], ws_hash: str,
                 role: bool = False) -> list[dict[str, Any]]:
    """
    The denies after the escalation guard's: the exfiltration guard's (written for the profile's account), the
    remote instances' (`extra_deny`, remote.local_deny), with mcp_only the one that leaves AWS only to the AWS
    MCP Server, and the destructive guard's (`role`: a profile on a role, with more room).
    """
    return [*exfiltration_deny(account_id, config.exfiltration_guard), *extra_deny.get(account_id, []),
            *([MCP_ONLY_DENY] if config.mcp_only else []),
            *destructive_deny(config.destructive_guard, ws_hash, config.destructive_tag, role)]


def session_denies(head: list[dict[str, Any]], account_id: str, config: Config,
                   extra_deny: dict[str, list[dict[str, Any]]], ws_hash: str, role: bool = False,
                   ceiling: Optional[list[dict[str, Any]]] = None) -> list[dict[str, Any]]:
    """
    Every deny of a profile: `head` (the escalation guard's), account_deny's, and on scoped credentials as
    much of the destructive guard's spare services as the guard layers still hold (`ceiling` takes room in
    the first one): free room there costs the grants nothing.
    """
    deny = [*head, *account_deny(account_id, config, extra_deny, ws_hash, role)]
    return fill_guard_room(deny, destructive_spare(config.destructive_guard, ws_hash, role), ceiling)


class _CachedReads:
    """
    An IAM or STS client whose answers are kept for MEASURE_CACHE_SECONDS: the start form measures again at
    every change, and reads the same policies each time. Errors are not kept. For the measure alone: a start
    reads afresh.
    """

    def __init__(self, client: Any, cache: dict[Any, tuple[float, Any]]):
        self._client, self._cache = client, cache

    def __getattr__(self, name: str) -> Any:
        method = getattr(self._client, name)
        if not name.startswith("get_") or name == "get_paginator":
            return method

        def call(**kwargs: Any) -> Any:
            key = (self._client.meta.service_model.service_name, name, json.dumps(kwargs, sort_keys=True))
            hit = self._cache.get(key)
            if hit and time.monotonic() - hit[0] < MEASURE_CACHE_SECONDS:
                return hit[1]
            result = method(**kwargs)
            self._cache[key] = (time.monotonic(), result)
            return result
        return call


MEASURE_CACHE_SECONDS = 300
# Per profile: the reads of the start form's measures (_CachedReads), and its clients (_measure_clients).
_MEASURE_CACHE: dict[str, dict[Any, tuple[float, Any]]] = {}


@dataclass
class _MeasureClients:
    sts: Any
    make_iam: Callable[[], Any]
    _iam: Any = None

    def iam(self) -> Any:
        if self._iam is None:
            self._iam = self.make_iam()
        return self._iam


def _measure_clients(profile: str, region: Optional[str], cache: dict[Any, tuple[float, Any]]) -> _MeasureClients:
    """
    The profile's STS and IAM clients for the measures, made once in a while: making a boto3 session and its
    clients takes longer than the cached reads themselves, and the form measures at every change.
    """
    key = ("clients", region)
    hit = cache.get(key)
    if hit and time.monotonic() - hit[0] < MEASURE_CACHE_SECONDS:
        return hit[1]
    boto_session = profile_session(profile, region)
    where = boto_session.region_name or _sso_region_of(boto_session, profile) or "us-east-1"
    clients = _MeasureClients(sts=_CachedReads(sts_client(boto_session, where), cache),
                              make_iam=lambda: _CachedReads(boto_session.client("iam"), cache))
    cache[key] = (time.monotonic(), clients)
    return clients
# A glob can expand to many profiles: each one is an STS call. The form shows the tightest anyway.
MEASURE_MAX_PROFILES = 20


def _daemon_boundary(profile: str, source: "credsd.CredsdSource") -> Optional[dict[str, Any]]:
    """The daemon's boundary for a profile's credential (credsd.boundary). Raises SessionError when it cannot be asked."""
    try:
        return credsd.boundary(source)
    except credsd.CredsdError as e:
        raise SessionError(f"profile {profile!r} comes from AWS Credential Daemon, which could not be asked: "
                           f"{e}") from e


def _daemon_policy(profile: str, source: "credsd.CredsdSource", boundary: Optional[dict[str, Any]],
                   policy: ResolvedPolicy, role: bool) -> tuple[ResolvedPolicy, str]:
    """
    A profile served by AWS Credential Daemon: `policy` with the guard layers the daemon's scoped layers leave
    (none of them count on a cactus role, whose session is a new one), and what to tell the user. Shared by
    a start (Session._credential_daemon) and the start form's meter (measure_layers), so both count alike.

    Raises:
        SessionError: the daemon's policies refuse the call Cactus makes on what it serves (GetScopedCredentials,
            or AssumeRole on a role), or its layers leave Cactus too few.
    """
    action = "sts:AssumeRole" if role else "sts:GetScopedCredentials"
    refused = credsd.refusals(source, boundary, action)
    if refused:
        # The fix is where the refusal is: the daemon's boundary, or the profile's own command.
        fixes = [fix for where, fix in (("its boundary", "the boundary (creds boundary set)"),
                                        ("the --policy", "the --policy in the profile's credential_process"))
                 if any(r.startswith(where) for r in refused)]
        raise SessionError(f"profile {profile!r} (AWS Credential Daemon credential {source.credential!r}): "
                           f"{'; '.join(refused)}, which Cactus calls on the credentials it serves. Add it to "
                           f"{' and to '.join(fixes)}.")
    taken = credsd.layers(source, boundary)
    what = ", ".join(w for w, on in (("a boundary", boundary is not None), ("a --policy", source.narrowed)) if on)
    if role or not taken:
        return policy, (f"AWS Credential Daemon credential {source.credential}"
                        + (f" ({what}; a role's session is a new one)" if what else ""))
    try:
        policy = replace(policy, guard_room=MAX_SCOPE_LAYERS - 1 - taken)
        if policy.guard_room < 0:
            raise PolicyError("no layer is left for the session's own")
        cactus = len(policy.layers())
    except PolicyError as e:
        raise SessionError(f"profile {profile!r}: AWS Credential Daemon adds {taken} scoped layer(s) "
                           f"({what}) of the {MAX_SCOPE_LAYERS} STS allows, and the session's do not fit "
                           f"the rest: {e}") from e
    return policy, (f"AWS Credential Daemon credential {source.credential} ({what}): "
                    f"{taken} + {cactus} of {MAX_SCOPE_LAYERS} scoped layers")


def _measured_daemon_policy(profile: str, policy: ResolvedPolicy, role: bool,
                            cache: dict[Any, tuple[float, Any]]) -> ResolvedPolicy:
    """
    measure_layers: `policy` as a start would scope it when AWS Credential Daemon serves the profile (its
    boundary read once in a while: the form measures at every change). Raises SessionError as a start would.
    """
    source = credsd.source_of(profile, Session._profile_config(profile))
    if source is None:
        return policy
    key = ("credsd-boundary", tuple(source.command()))
    hit = cache.get(key)
    if hit and time.monotonic() - hit[0] < MEASURE_CACHE_SECONDS:
        boundary = hit[1]
    else:
        boundary = _daemon_boundary(profile, source)
        cache[key] = (time.monotonic(), boundary)
    return _daemon_policy(profile, source, boundary, policy, role)[0]


def measure_layers(config: Config, workspace: Optional[str], layout: Optional[Layout] = None,
                   guard_chosen: bool = False) -> list[dict[str, Any]]:
    """
    How much of the session layer's INLINE_POLICY_MAX_CHARS each profile would use at a start, for the start
    form's meter: worked out as a start does (_prepare_profile, _guard_broad_profiles), with no credential
    issued. The named policies compacted, the inline file, the workspace's saved grants, the re-scoping deny
    and the guards' denies the guard layers have no room for; what is left is the room for requests.

    AWS calls, all reads: sts:GetCallerIdentity per profile (its account: the exfiltration guard's denies
    name it) and iam:GetPolicy/GetPolicyVersion for the named policies Cactus does not know, kept a few
    minutes.

    On a role the named policies go by ARN (`named` of MAX_MANAGED_POLICIES): what is measured is AssumeRole's
    inline policy (the guards' denies, the inline file, the grants), and `room` is what is left before the
    denies move to scoped layers on the role's session (`guard_layers`), which some services refuse. On scoped
    credentials `guard_layers` are the guards' own layers before the session layer (at most MAX_GUARD_LAYERS),
    `guard_used` their characters: a guard's level changes them, and the session layer only once they are full.

    `guard_chosen`: the escalation guard was chosen for this start, so a policy that escalates does not raise it.
    Each entry: profile, role, used, room, grants (saved statements), escalates (the IAM escalation actions its
    policies allow, read from their statements whatever their names: what raises the guard at a start),
    guard_layers, named, error (why it cannot start, or be read).

    Raises:
        PolicyError: the profiles cannot be expanded (a glob that matches nothing).
    """
    from .remote import local_deny
    layout = layout or Layout()
    ws_hash = workspace_hash(str(Path(workspace).expanduser().resolve())) if workspace else ""
    extra = local_deny(layout, config)
    profiles = expand_profiles(config.profiles, Session._available_profiles())[:MEASURE_MAX_PROFILES]
    results: list[dict[str, Any]] = []
    for profile in profiles:
        role = bool(config.role_for(profile))
        entry: dict[str, Any] = {"profile": profile, "role": role, "used": None, "room": None, "grants": 0,
                                 "escalates": [], "guard_layers": 0, "guard_used": 0, "guard_room": MAX_GUARD_LAYERS,
                                 "named": 0, "error": None}
        results.append(entry)
        cache = _MEASURE_CACHE.setdefault(profile, {})
        try:
            spec = select_spec(profile, config.policies)
            grants = load_grants(layout.workspace_policy_file(ws_hash, profile)) if ws_hash else []
            entry["grants"] = len(grants)
            clients = _measure_clients(profile, config.region, cache)
            account_id = clients.sts.get_caller_identity()["Account"]
            ceiling_ref = None if role else config.ceiling_for(profile)
            named_ceiling = bool(ceiling_ref) and not ceiling_ref.endswith(".json") and not is_readonly(ceiling_ref)
            iam = clients.iam() if named_ceiling or any(not is_readonly(r) for r in spec.managed) else None
            ceiling = resolve_ceiling(ceiling_ref, account_id, iam) if ceiling_ref else None
            guarded = config.for_profile(profile)  # profile_guards' levels for it, as at a start
            policy = resolve_policy(spec, account_id, iam, grants, session_denies(
                inline_deny_statements(guarded.escalation_guard.level, guarded.escalation_guard.inline),
                account_id, guarded, extra, ws_hash, role, ceiling), role=role, ceiling=ceiling)
            # What the policy allows before the escalation guard's own denies take it back: read after them,
            # a guard at medium hid the very actions it was raised for, and the form's warning came and went
            # as the level moved.
            entry["escalates"] = escalation_actions(policy.with_denies(session_denies(
                inline_deny_statements("off", enabled=False), account_id, guarded, extra, ws_hash, role, ceiling)))
            level = guarded.escalation_guard.session_level
            if (not guard_chosen and "escalation_guard" not in config.guards_for(profile) and entry["escalates"]
                    and ESCALATION_LEVELS_ORDER.index(level) < ESCALATION_LEVELS_ORDER.index("medium")):
                policy = policy.with_denies(session_denies(inline_deny_statements("medium", enabled=True),
                                                           account_id, guarded, extra, ws_hash, role, ceiling))
            # The daemon's own scoped layers leave fewer to the guards, as at a start.
            policy = _measured_daemon_policy(profile, policy, role, cache)
            if role:
                # AssumeRole's inline policy: the guards' denies, the inline file and the grants (the named
                # policies go by ARN). Past it the denies move to scoped layers on the role's session.
                used = len(policy.inline_document)
                # The guards' share: their scoped layers, or what they take of the inline policy (it without them).
                guard_used = (sum(len(layer) for layer in policy.role_layers) if policy.role_layers
                              else used - len(compose_role_inline([], policy.custom, policy.grants).document))
                entry.update(used=used, room=INLINE_POLICY_MAX_CHARS - used, guard_layers=len(policy.role_layers),
                             guard_used=guard_used, named=len(policy.managed_arns), guard_room=MAX_SCOPE_LAYERS)
            else:
                layers = policy.layers()
                used = len(layers[-1])
                # guard_room: the guard layers the session may have (fewer under AWS Credential Daemon's own).
                entry.update(used=used, room=INLINE_POLICY_MAX_CHARS - used, guard_layers=len(layers) - 1,
                             guard_used=sum(len(layer) for layer in layers[:-1]), named=len(policy.managed_arns),
                             guard_room=policy.guard_room)
        except (PolicyError, SessionError) as e:  # SessionError: AWS Credential Daemon (_measured_daemon_policy)
            entry["error"] = str(e)
        except (ClientError, BotoCoreError) as e:
            entry["error"] = ("the AWS SSO session has expired: aws sso login" if _sso_expired(e)
                              else f"cannot be read from AWS: {e}")
    return results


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


def saved_grants(layout: Layout, workspace: Optional[str] = None) -> list[dict[str, Any]]:
    """
    The permissions saved with `always` (workspaces/<hash>/policies/<profile>.json), one entry per workspace
    and profile, for the Web UI's Permissions › Workspace and the start form's note: every later session on
    the workspace gets them on top of its policy. A workspace directory holds only its hash: the path comes
    from the sessions' records (None when no record is left). `workspace` keeps that one alone. A file that
    cannot be read is listed with its error, never dropped.
    """
    if not layout.workspaces.is_dir():
        return []
    # Normalised as a start normalises it (cli.resolve_workspace, api.models): `~`, symbolic links.
    workspace = str(Path(workspace).expanduser().resolve()) if workspace else None
    wanted = workspace_hash(workspace) if workspace else None
    paths: dict[str, str] = {}
    for meta in list_sessions(layout, limit=100_000):
        if meta.workspace_path:
            paths.setdefault(workspace_hash(meta.workspace_path), meta.workspace_path)
    found: list[dict[str, Any]] = []
    for directory in sorted(layout.workspaces.iterdir()):
        policies = directory / "policies"
        if (wanted and directory.name != wanted) or directory.is_symlink() or policies.is_symlink() \
                or not policies.is_dir():
            continue
        for path in sorted(policies.glob("*.json")):
            if path.is_symlink():
                continue
            entry: dict[str, Any] = {"workspace_hash": directory.name, "workspace": paths.get(directory.name)
                                     or (workspace if wanted else None), "profile": path.stem, "statements": []}
            try:
                entry["statements"] = load_grants(path)
            except (PolicyError, OSError, ValueError) as e:
                entry["error"] = str(e)
            if entry["statements"] or entry.get("error"):
                found.append(entry)
    return found


def remove_saved_grant(layout: Layout, ws_hash: str, profile: str,
                       statement: Optional[dict[str, Any]] = None) -> None:
    """
    Remove one saved statement (or all of the profile's, `statement` None) from a workspace: later sessions
    there no longer get it. A session running on the workspace keeps it until it is taken back there.

    Raises:
        SessionError: not a workspace hash or a profile name, a symbolic link, or a file that cannot be read.
    """
    if not re.fullmatch(r"[0-9a-f]{12}", ws_hash) or not PROFILE_PATTERN.match(profile):
        raise SessionError("not a saved permission")
    path = layout.workspace_policy_file(ws_hash, profile)
    if path.is_symlink() or path.parent.is_symlink():
        raise SessionError(f"{path} is a symbolic link: not changed")
    try:
        remaining = [] if statement is None else without_statements(load_grants(path), [statement])
        if remaining:
            atomic_write(path, json.dumps({"Version": "2012-10-17", "Statement": remaining}, indent=2) + "\n", 0o600)
        else:
            path.unlink(missing_ok=True)
    except (PolicyError, OSError) as e:
        raise SessionError(f"cannot update {path}: {e}") from e


def delete_session_records(layout: Layout, session_id: str) -> bool:
    """
    Deletes a finished session's records from this computer: its meta.json, journal, report, requests log
    and budget (its whole directory). The workspace and the agent's home are not touched. False when there
    was nothing to delete.

    Raises:
        SessionError: the session still runs, or its directory is not a plain one.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session_id):  # a name in the sessions directory, no path
        raise SessionError(f"{session_id!r} is not a session id")
    if any(active.get("session_id") == session_id for active, _ in live_sessions(layout)):
        raise SessionError(f"{session_id} is still running: stop it first")
    directory = layout.session_dir(session_id)
    if directory.is_symlink():
        raise SessionError(f"{directory} is a symbolic link: not deleted")
    if not directory.is_dir():
        return False
    shutil.rmtree(directory)
    return True


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
