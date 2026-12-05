"""
Scoped credentials (sts:GetScopedCredentials), credential_process files and
background rotation.

The container's credentials are the user's own profile's, scoped down on the
host: GetScopedCredentials takes the temporary credentials a host profile
resolves to (an IAM Identity Center permission set's, a role profile's, an IAM
user's session token: session_token) and
returns new ones for the same session, narrowed by a policy and a shorter
lifetime. Each call adds its policy as a layer the next cannot remove (at most
three per session): the first carries Cactus's own denies, the second the
session policy, so neither eats into the other's 2,048 characters.

STS cannot cancel credentials it issued, and scoped credentials share the
calling session's issue time, so they cannot be revoked apart from it either.
Their lifetime is therefore kept short (SCOPED_DURATION): a copy taken away
from the container (a grant removed, a revocation, the stop) stays valid at
most that long.

The optional cactus role (`role_name`, `roles`) is the other way: sts:AssumeRole
on a role of the profile's account, with the session policy (inline, plus
managed policies by ARN) and the user as source identity. Those are a role
session of their own, which the host can revoke (revoke.py) and every service
accepts; the role's own policies are the ceiling.
"""

import json
import os
import re
import stat
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:  # only for the type hint: botocore stays out of this module's imports
    from botocore.exceptions import ClientError


# How long scoped credentials live: what a copy kept after a revocation is worth.
# Renewed when DEFAULT_RENEWAL_THRESHOLD remains, so every 15 minutes, and the
# file always holds credentials the SDKs need not refresh at once (botocore
# starts refreshing 15 minutes before an expiration).
SCOPED_DURATION = 30 * 60
DEFAULT_RENEWAL_THRESHOLD = 15 * 60

# GetScopedCredentials: at most three policy layers per session (STS refuses a fourth).
MAX_SCOPE_LAYERS = 3
# A scoped session cannot outlive the one it comes from: what is asked is cut to
# the calling credentials' remaining lifetime, less this margin for clock skew.
LIFETIME_MARGIN = 60
# Below this the host's own credentials are about to be refreshed (botocore does
# so 15 minutes ahead, the SSO login allowing): issuing now would only make
# credentials the rotation must replace at once.
MIN_DURATION = 5 * 60

# Where the session's aws/ directory is mounted inside the container: the AWS
# CLI and SDK default location, read-only, so no AWS_CONFIG_FILE is needed and
# nothing can add a credentials file next to it.
AWS_MOUNT = "/home/vscode/.aws"


@dataclass
class SessionCredentials:
    """Temporary credentials: a host profile's own, or scoped from them for the container."""

    access_key_id: str
    secret_access_key: str
    session_token: str
    expiration: datetime
    # Scoped ones: the percentage of the maximum session token size used (SessionTokenUtilization);
    # a role's: of the packed session policy's (PackedPolicySize).
    token_utilization: Optional[int] = None
    # A role's: the source identity STS stamped on the session (None: none).
    source_identity: Optional[str] = None
    # When the host was given them (scoped ones), for their lifetime (renewal_threshold); None: unknown.
    issued_at: Optional[datetime] = None

    def to_credential_process_json(self) -> dict[str, Any]:
        return {
            "Version": 1,
            "AccessKeyId": self.access_key_id,
            "SecretAccessKey": self.secret_access_key,
            "SessionToken": self.session_token,
            "Expiration": self.expiration.isoformat(),
        }


class ScopeError(Exception):
    """The host's credentials cannot give scoped ones right now (too close to their own expiration)."""


def scoped_duration(parent: SessionCredentials, wanted: int = SCOPED_DURATION,
                    now: Optional[datetime] = None) -> int:
    """
    The DurationSeconds to ask for: `wanted`, cut to what the calling
    credentials have left. GetScopedCredentials refuses more
    (InsufficientSessionLifetime), and with none at all it would inherit the
    caller's whole lifetime, up to the permission set's twelve hours.

    Raises:
        ScopeError: less than MIN_DURATION would be left.
    """
    remaining = int((parent.expiration - (now or datetime.now(timezone.utc))).total_seconds()) - LIFETIME_MARGIN
    if remaining < MIN_DURATION:
        raise ScopeError(f"the host profile's credentials expire in {max(0, remaining + LIFETIME_MARGIN)} s; "
                         f"they are renewed with the AWS sign-in")
    return min(wanted, remaining)


def renewal_threshold(credentials: Optional["SessionCredentials"], threshold: int = DEFAULT_RENEWAL_THRESHOLD) -> float:
    """
    How long before their expiration credentials are renewed: `threshold`, or half their lifetime when
    that is shorter. Credentials scoped from a short parent (AWS Credential Daemon serves an `aws login`
    credential in 15-minute sessions) cannot live past it: with the fixed threshold they would be due as
    soon as issued, and scoped again at every tick of the rotator.
    """
    if credentials is None or credentials.issued_at is None:
        return threshold
    lifetime = (credentials.expiration - credentials.issued_at).total_seconds()
    return min(threshold, max(lifetime / 2, 0))


def scoped_credentials(sts_client: Any, layers: list[str], duration: Optional[int], description: str,
                       next_client: Callable[["SessionCredentials"], Any]) -> SessionCredentials:
    """
    sts:GetScopedCredentials once per layer: the first call on the host
    profile's own credentials (`sts_client`, a regional endpoint: the global one
    refuses the call) with the lifetime, each further one on the credentials
    the previous returned (`next_client` builds its STS client), inheriting
    that lifetime. The permissions are the intersection of the caller's and
    every layer's; none can be removed or widened later, by the host or by
    whoever holds the result.

    `duration` None: the first call inherits its caller's lifetime too (a
    cactus role's session, whose half hour STS itself counted: no host clock
    in the way).

    Raises:
        ValueError: no layer, or more than STS allows.
        botocore.exceptions.ClientError: a call failed.
    """
    if not layers or len(layers) > MAX_SCOPE_LAYERS:
        raise ValueError(f"scoped credentials take 1 to {MAX_SCOPE_LAYERS} policy layers, not {len(layers)}")
    client, credentials = sts_client, None
    issued_at = datetime.now(timezone.utc)
    for index, layer in enumerate(layers):
        kwargs: dict[str, Any] = {"Policy": layer, "ScopedSessionDescription": description}
        if index == 0 and duration is not None:
            kwargs["DurationSeconds"] = duration
        response = client.get_scoped_credentials(**kwargs)
        issued = response["Credentials"]
        credentials = SessionCredentials(
            access_key_id=issued["AccessKeyId"], secret_access_key=issued["SecretAccessKey"],
            session_token=issued["SessionToken"], expiration=issued["Expiration"],
            token_utilization=response.get("SessionTokenUtilization"), issued_at=issued_at,
        )
        if index + 1 < len(layers):
            client = next_client(credentials)
    if credentials is None:  # unreachable: at least one layer was checked above
        raise ValueError("no layer was scoped")
    return credentials


# --- the agent's model profile (auth `bedrock`) --------------------------------

# What the agent's own Bedrock profile is narrowed to before it reaches a
# container (the session's, the analysis sandbox's): calling models, nothing
# else, whatever the profile itself may do. Claude Code's calls (bedrock, and
# Mantle with CLAUDE_CODE_USE_MANTLE), as its guide lists them; Codex's
# OpenAI-compatible API on Mantle (bedrock-mantle:CreateInference, the model
# list). Marketplace only through Bedrock (aws:CalledViaLast): the first call to
# a model subscribes to it. No STS action: the holder can neither scope its own
# unrecorded keys nor assume a role.
MODEL_ACCESS_POLICY = json.dumps({"Version": "2012-10-17", "Statement": [
    {"Effect": "Allow", "Action": [
        "bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream", "bedrock:CountTokens",
        "bedrock:ListInferenceProfiles", "bedrock:GetInferenceProfile",
        "bedrock-mantle:CreateInference", "bedrock-mantle:CountTokens",
        "bedrock-mantle:ListModels", "bedrock-mantle:GetModel"], "Resource": "*"},
    {"Effect": "Allow", "Action": ["aws-marketplace:ViewSubscriptions", "aws-marketplace:Subscribe"],
     "Resource": "*", "Condition": {"StringEquals": {"aws:CalledViaLast": "bedrock.amazonaws.com"}}},
]}, separators=(",", ":"))


def model_credentials(sts_client: Any, parent: SessionCredentials, description: str) -> SessionCredentials:
    """
    The agent profile's temporary credentials (`parent`, which `sts_client`
    signs with, on a regional endpoint) scoped down to MODEL_ACCESS_POLICY for
    at most SCOPED_DURATION, as a session's profiles are.

    Raises:
        ScopeError: `parent` expires too soon.
        botocore.exceptions.ClientError: STS refused (is_scope_refused) or failed.
    """
    return scoped_credentials(sts_client, [MODEL_ACCESS_POLICY], scoped_duration(parent), description,
                              lambda credentials: None)  # one layer: no next client


def is_scope_refused(error: Exception) -> bool:
    """
    Whether STS refused GetScopedCredentials itself (the profile's permissions
    or an SCP do not allow it), as opposed to failing: a model profile then
    reaches the container as it is, with a warning.
    """
    response = getattr(error, "response", None) or {}
    return response.get("Error", {}).get("Code") in ("AccessDenied", "AccessDeniedException")


# --- the optional cactus role -------------------------------------------------

# The role session's name: `session-<id>`, what the role template's trust
# policy requires (sts:RoleSessionName like session-*) and what revoke.py
# matches in aws:userid. It names the session, never the user: the caller picks
# it freely, so who the user is travels as the source identity instead.
ROLE_SESSION_PREFIX = "session-"


@dataclass
class AssumeRoleParams:
    role_arn: str
    session_name: str
    # Managed session policies, by ARN (at most ten): they cost no inline characters.
    policy_arns: list[str] = field(default_factory=list)
    inline_policy: Optional[str] = None
    duration_seconds: int = SCOPED_DURATION
    # Who the session is for. Unlike the session name, only a principal the
    # role's trust policy allows may set it, and STS stamps it on every event.
    # None asks for none (also what a session gets when SetSourceIdentity is refused).
    source_identity: Optional[str] = None
    # The discouraged ways (`roles:` own, {role, source}): the profile's external_id, and whether the
    # role is assumed from another profile, so the host's IAM calls on it need the role itself.
    external_id: Optional[str] = None
    host_source: bool = False


# STS's own constraints on SourceIdentity: 2-64 characters of a restricted set,
# and the `aws:` prefix is reserved.
SOURCE_IDENTITY_PATTERN = re.compile(r"^[\w+=,.@-]{2,64}$")


def role_session_name(session_id: str) -> str:
    """`session-<id>` for session `cactus-<id>`: see ROLE_SESSION_PREFIX."""
    return f"{ROLE_SESSION_PREFIX}{session_id.removeprefix('cactus-')}"


def source_identity_for(caller_arn: str) -> Optional[str]:
    """
    The source identity to declare: the caller's user name (the part of
    `aws:userid` after the colon for an Identity Center session, which is what
    the role template's trust policy compares it with), or None when STS would
    not take it unchanged: a rewritten value would be neither true nor match.
    """
    username = caller_arn.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    if username.lower().startswith("aws:") or not SOURCE_IDENTITY_PATTERN.match(username):
        return None
    return username


def is_source_identity_denied(error: "ClientError") -> bool:
    """
    Whether AssumeRole was refused only because the caller may not set a source
    identity (the trust policy lacks sts:SetSourceIdentity for it), not the
    role itself: the session is then assumed without one.
    """
    response = getattr(error, "response", None) or {}
    info = response.get("Error", {})
    return info.get("Code") == "AccessDenied" and "sts:SetSourceIdentity" in str(info.get("Message", ""))


def assume_role(sts_client: Any, params: AssumeRoleParams) -> SessionCredentials:
    """
    sts:AssumeRole with the session policy (inline and managed ARNs).

    Raises:
        botocore.exceptions.ClientError: AssumeRole failed.
    """
    kwargs: dict[str, Any] = {"RoleArn": params.role_arn, "RoleSessionName": params.session_name,
                              "DurationSeconds": params.duration_seconds}
    if params.policy_arns:
        kwargs["PolicyArns"] = [{"arn": arn} for arn in params.policy_arns]
    if params.inline_policy:
        kwargs["Policy"] = params.inline_policy
    if params.source_identity:
        kwargs["SourceIdentity"] = params.source_identity
    if params.external_id:
        kwargs["ExternalId"] = params.external_id
    response = sts_client.assume_role(**kwargs)
    issued = response["Credentials"]
    return SessionCredentials(
        access_key_id=issued["AccessKeyId"], secret_access_key=issued["SecretAccessKey"],
        session_token=issued["SessionToken"], expiration=issued["Expiration"],
        token_utilization=response.get("PackedPolicySize"),
        source_identity=response.get("SourceIdentity") or params.source_identity,
    )


def same_file(before: os.stat_result, after: os.stat_result) -> bool:
    """Whether a descriptor opened after an lstat is that same file (no symlink swapped in)."""
    return (before.st_ino, before.st_dev) == (after.st_ino, after.st_dev) and stat.S_ISREG(before.st_mode)


def atomic_write(path: Path, content: str, mode: int) -> None:
    """Write via temp file + rename, so readers never see a partial file."""
    fd, temp_path = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-", suffix=".tmp")
    try:
        os.write(fd, content.encode("utf-8"))
        os.close(fd)
        os.chmod(temp_path, mode)
        os.replace(temp_path, path)
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def write_in_place(path: Path, content: str, mode: int) -> None:
    """
    Rewrite a file keeping its inode, for a file the container gets as a bind
    mount of its own: such a mount keeps the inode it was given, so a file
    replaced by a rename (atomic_write) would stay, in the container, as it
    was at the start. Overwritten, then cut to length: a reader at that very
    moment can see a mix, which the next read sets right. No symlink is
    followed.
    """
    data = content.encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, mode)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path} is not a regular file")
        os.fchmod(fd, mode)
        written = 0
        while written < len(data):
            written += os.pwrite(fd, data[written:], written)
        os.ftruncate(fd, len(data))
    finally:
        os.close(fd)


def write_credential_file(credentials: SessionCredentials, path: Path) -> None:
    atomic_write(path, json.dumps(credentials.to_credential_process_json(), indent=2), 0o600)


def write_aws_config(profiles: list[str], aws_dir: Path, default_profile: Optional[str] = None,
                     agent_profile: Optional[tuple[str, str]] = None,
                     regions: Optional[dict[str, str]] = None) -> Path:
    """
    Write the AWS config the container sees: one credential_process profile per
    session profile. Each profile keeps its exact name and, from `regions`, the
    region the session resolved for it (the one the report scans): without it,
    a call to a regional service fails with NoRegion. An optional default_profile
    is also written as [default] (aliasing to that profile's credentials).
    `agent_profile` (name, region) is the profile the agent signs in to
    Bedrock with (auth `bedrock`), written the same way with its region.
    """
    regions = regions or {}
    lines = []

    def section(header: str, profile: str) -> None:
        lines.append(header)
        lines.append(f"credential_process = cat {AWS_MOUNT}/{profile}.json")
        if regions.get(profile):
            lines.append(f"region = {regions[profile]}")
        lines.append("")

    for profile in profiles:
        section(f"[profile {profile}]", profile)

    # Add a [default] section if requested (points to a specific profile's credentials)
    if default_profile and default_profile in profiles:
        section("[default]", default_profile)

    if agent_profile:
        name, region = agent_profile
        lines += [f"[profile {name}]", f"credential_process = cat {AWS_MOUNT}/{name}.json", f"region = {region}", ""]

    config_path = aws_dir / "config"
    atomic_write(config_path, "\n".join(lines), 0o644)
    return config_path


def profile_credentials(boto_session: Any) -> SessionCredentials:
    """
    The temporary credentials a host profile resolves to right now (SSO, a
    role, a credential_process with an expiration), refreshed by botocore when
    they are close to expiring. Long-term access keys are refused: whatever is
    written for the container must expire on its own (a session's profiles
    take a session token of them instead: session_token).

    Raises:
        ValueError: the profile has no credentials, or only long-term ones.
    """
    credentials = boto_session.get_credentials()
    if credentials is None:
        raise ValueError("it resolves to no credentials")
    frozen = credentials.get_frozen_credentials()
    # botocore keeps the expiration of refreshable credentials only in this
    # attribute; static ones (access keys, or a token pasted in a file) have none.
    expiration = getattr(credentials, "_expiry_time", None)
    if not frozen.token or not isinstance(expiration, datetime):
        raise ValueError("it resolves to long-term or non-expiring credentials; use an SSO, role "
                         "(role_arn) or credential_process profile whose credentials expire")
    return SessionCredentials(access_key_id=frozen.access_key, secret_access_key=frozen.secret_key,
                              session_token=frozen.token, expiration=expiration)


# An IAM user's session token (sts:GetSessionToken): GetScopedCredentials takes
# temporary credentials only, so a profile with long-term keys is scoped from a
# session token of them, AWS's default twelve hours, renewed once less than a
# scoped lifetime is left.
SESSION_TOKEN_DURATION = 12 * 3600


def has_long_term_keys(boto_session: Any) -> bool:
    """Whether a host profile resolves to access keys with no session token (an IAM user, or root)."""
    credentials = boto_session.get_credentials()
    return credentials is not None and not credentials.get_frozen_credentials().token


def session_token(sts_client: Any, previous: Optional[SessionCredentials] = None,
                  now: Optional[datetime] = None) -> SessionCredentials:
    """
    The temporary credentials an IAM user's profile is scoped from: `previous`
    while it can still give a whole scoped lifetime, else a new session token
    of the long-term keys (`sts_client` signs with them). The keys never leave
    the host. A session token obtained without MFA cannot call IAM, and neither
    can anything scoped from it: AWS's rule for GetSessionToken.
    """
    now = now or datetime.now(timezone.utc)
    if previous is not None and (previous.expiration - now).total_seconds() > SCOPED_DURATION + LIFETIME_MARGIN:
        return previous
    issued = sts_client.get_session_token(DurationSeconds=SESSION_TOKEN_DURATION)["Credentials"]
    return SessionCredentials(access_key_id=issued["AccessKeyId"], secret_access_key=issued["SecretAccessKey"],
                              session_token=issued["SessionToken"], expiration=issued["Expiration"])


def delete_credential_files(aws_dir: Path) -> None:
    """Remove a session's credential files and config (and any temp file an interrupted write left), then the directory."""
    if not aws_dir.is_dir():
        return
    for entry in aws_dir.iterdir():
        if entry.name == "config" or entry.suffix in (".json", ".tmp"):
            try:
                entry.unlink()
            except OSError:
                pass
    # The mount point of an editor's login (Kiro's ~/.aws/sso/cache), empty on this side.
    for directory in (aws_dir / "sso" / "cache", aws_dir / "sso", aws_dir):
        try:
            directory.rmdir()
        except OSError:
            pass


class CredentialRotator:
    """
    Background thread that calls `renew` when credentials approach expiration,
    and `on_tick` (the SSO login watch) on every round.

    `renew` returns the new expiration, or None if the attempt failed (it is
    retried on the next tick). Short sleeps keep the loop responsive after a
    laptop wakes up from sleep.
    """

    SLEEP_INTERVAL = 30

    def __init__(
        self,
        renew: Callable[[], Optional[datetime]],
        expiration: datetime,
        renewal_threshold: int = DEFAULT_RENEWAL_THRESHOLD,
        on_tick: Optional[Callable[[], None]] = None,
        threshold_for: Optional[Callable[[], float]] = None,
    ):
        self._renew = renew
        self._on_tick = on_tick
        self._expiration = expiration
        self._renewal_threshold = renewal_threshold
        # The threshold for the credentials in hand (renewal_threshold: half the life of short ones), when
        # the caller knows them; `renewal_threshold` otherwise.
        self._threshold_for = threshold_for
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def expire_by(self, expiration: datetime) -> None:
        """New credentials issued outside a renewal (a profile added mid-session) that end sooner: renew by then."""
        self._expiration = min(self._expiration, expiration)

    def _run(self) -> None:
        while not self._stop_event.is_set():
            threshold: float = self._renewal_threshold
            if self._threshold_for:
                try:
                    threshold = self._threshold_for()
                except Exception as e:  # the fixed threshold then: an error here must not end the renewals
                    print(f"\nRotation threshold error: {e}")
            if time.time() >= self._expiration.timestamp() - threshold:
                try:
                    new_expiration = self._renew()
                except Exception as e:  # keep the loop alive whatever happens
                    print(f"\nRotation error: {e}")
                    new_expiration = None
                if new_expiration:
                    self._expiration = new_expiration
            if self._on_tick:
                try:
                    self._on_tick()
                except Exception as e:  # the watch is advice: the rotation goes on without it
                    print(f"\nLogin check error: {e}")
            self._stop_event.wait(self.SLEEP_INTERVAL)
