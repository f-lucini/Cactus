"""AssumeRole, credential_process files and background rotation."""

import json
import os
import re
import stat
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:  # only for the type hint: botocore stays out of this module's imports
    from botocore.exceptions import ClientError


# Renew when this many seconds remain before expiration: with the one-hour
# credentials of role chaining, every 45 minutes.
DEFAULT_RENEWAL_THRESHOLD = 15 * 60

# Maximum duration for role chaining.
MAX_ROLE_CHAIN_DURATION = 3600

# Where the session's aws/ directory is mounted inside the container: the AWS
# CLI and SDK default location, read-only, so no AWS_CONFIG_FILE is needed and
# nothing can add a credentials file next to it.
AWS_MOUNT = "/home/vscode/.aws"


@dataclass
class SessionCredentials:
    """Temporary credentials returned by AssumeRole."""

    access_key_id: str
    secret_access_key: str
    session_token: str
    expiration: datetime
    # Percentage of the session policy size limit used (managed + inline, packed).
    packed_policy_size: Optional[int] = None
    # The source identity STS attached to the session, echoed back by AssumeRole.
    # Set when the request carried one, or when the calling session already had
    # one and STS propagated it. None means the session has no source identity.
    source_identity: Optional[str] = None

    def to_credential_process_json(self) -> dict[str, Any]:
        return {
            "Version": 1,
            "AccessKeyId": self.access_key_id,
            "SecretAccessKey": self.secret_access_key,
            "SessionToken": self.session_token,
            "Expiration": self.expiration.isoformat(),
        }


@dataclass
class AssumeRoleParams:
    role_arn: str
    session_name: str
    policy_arns: list[str] = field(default_factory=list)
    inline_policy: Optional[str] = None
    duration_seconds: int = MAX_ROLE_CHAIN_DURATION
    # Who the session is really for. Unlike RoleSessionName - which the caller
    # picks freely and which CloudTrail therefore cannot be trusted to identify
    # anyone - a source identity can only be set by a principal the role's trust
    # policy allows to set it, and STS then stamps it on every event and carries
    # it through further role assumptions. None asks for no source identity,
    # which is also what a session gets when SetSourceIdentity is refused.
    source_identity: Optional[str] = None
    # The profile's external_id, when the session assumes a profile's own role (config `no_role`).
    external_id: Optional[str] = None


# STS's own constraints on SourceIdentity: 2-64 characters of a restricted set,
# and the `aws:` prefix is reserved.
SOURCE_IDENTITY_PATTERN = re.compile(r"^[\w+=,.@-]{2,64}$")


def sanitise_source_identity(value: str) -> Optional[str]:
    """
    `value` reduced to something STS accepts as a SourceIdentity, or None if
    nothing usable is left. The reserved `aws:` prefix is stripped.
    """
    cleaned = re.sub(r"[^\w+=,.@-]", "-", (value or "").strip())
    cleaned = re.sub(r"^(?:aws:)+", "", cleaned, flags=re.IGNORECASE).strip("-")[:64]
    return cleaned if SOURCE_IDENTITY_PATTERN.match(cleaned) else None


def is_source_identity_denied(error: "ClientError") -> bool:
    """
    True when AssumeRole was refused specifically because the caller may not set
    a source identity, as opposed to not being allowed to assume the role at all.

    IAM Identity Center does not set a source identity of its own, and many
    permission sets cannot set one either (the trust policy must allow
    sts:SetSourceIdentity for that exact principal), so this is the common case
    rather than an exceptional one: the caller drops the parameter and retries.
    """
    response = getattr(error, "response", None) or {}
    info = response.get("Error", {})
    return info.get("Code") == "AccessDenied" and "sts:SetSourceIdentity" in str(info.get("Message", ""))


def assume_role(sts_client: Any, params: AssumeRoleParams) -> SessionCredentials:
    """
    Call sts:AssumeRole with the session policy.

    Raises:
        botocore.exceptions.ClientError: if AssumeRole fails.
    """
    kwargs: dict[str, Any] = {
        "RoleArn": params.role_arn,
        "RoleSessionName": params.session_name,
        "DurationSeconds": params.duration_seconds,
    }
    if params.policy_arns:
        kwargs["PolicyArns"] = [{"arn": arn} for arn in params.policy_arns]
    if params.inline_policy:
        kwargs["Policy"] = params.inline_policy
    if params.source_identity:
        kwargs["SourceIdentity"] = params.source_identity
    if params.external_id:
        kwargs["ExternalId"] = params.external_id

    response = sts_client.assume_role(**kwargs)
    creds = response["Credentials"]
    return SessionCredentials(
        access_key_id=creds["AccessKeyId"],
        secret_access_key=creds["SecretAccessKey"],
        session_token=creds["SessionToken"],
        expiration=creds["Expiration"],
        packed_policy_size=response.get("PackedPolicySize"),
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
    written for the container must expire on its own.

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
    ):
        self._renew = renew
        self._on_tick = on_tick
        self._expiration = expiration
        self._renewal_threshold = renewal_threshold
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop_event.is_set():
            if time.time() >= self._expiration.timestamp() - self._renewal_threshold:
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
