"""Credential management: AssumeRole, rotation, and credential_process file writing."""

import json
import os
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import boto3
from botocore.exceptions import ClientError


# Credential renewal threshold (seconds before expiration)
DEFAULT_RENEWAL_THRESHOLD = 20 * 60  # 20 minutes

# Maximum duration for role chaining
MAX_ROLE_CHAIN_DURATION = 3600  # 1 hour


@dataclass
class SessionCredentials:
    """AWS session credentials from AssumeRole."""
    
    access_key_id: str
    secret_access_key: str
    session_token: str
    expiration: datetime
    
    def to_credential_process_json(self) -> dict[str, Any]:
        """Convert to credential_process JSON format."""
        return {
            "Version": 1,
            "AccessKeyId": self.access_key_id,
            "SecretAccessKey": self.secret_access_key,
            "SessionToken": self.session_token,
            "Expiration": self.expiration.isoformat(),
        }
    
    def is_expired(self) -> bool:
        """Check if credentials are expired."""
        return datetime.now(timezone.utc) >= self.expiration
    
    def needs_renewal(self, threshold_seconds: int = DEFAULT_RENEWAL_THRESHOLD) -> bool:
        """Check if credentials need renewal (within threshold of expiration)."""
        renewal_time = self.expiration.timestamp() - threshold_seconds
        return time.time() >= renewal_time


@dataclass
class AssumeRoleParams:
    """Parameters for AssumeRole call."""
    
    role_arn: str
    session_name: str
    source_identity: str
    session_tag_key: str = "claude-session"
    session_tag_value: str = ""
    policy_arns: list[str] = field(default_factory=list)
    inline_policy: Optional[str] = None
    duration_seconds: int = MAX_ROLE_CHAIN_DURATION
    
    def __post_init__(self):
        if not self.session_tag_value:
            self.session_tag_value = self.session_name


def assume_role(
    sts_client: Any,
    params: AssumeRoleParams,
) -> SessionCredentials:
    """
    Call sts:AssumeRole with session policy and traceability tags.
    
    Args:
        sts_client: boto3 STS client.
        params: AssumeRole parameters.
        
    Returns:
        SessionCredentials from the AssumeRole response.
        
    Raises:
        ClientError: If AssumeRole fails.
    """
    kwargs: dict[str, Any] = {
        "RoleArn": params.role_arn,
        "RoleSessionName": params.session_name,
        "DurationSeconds": params.duration_seconds,
    }
    
    # Set SourceIdentity for traceability
    if params.source_identity:
        kwargs["SourceIdentity"] = params.source_identity
    
    # Add session tags
    kwargs["Tags"] = [
        {
            "Key": params.session_tag_key,
            "Value": params.session_tag_value,
        }
    ]
    
    # Add session policy (managed policy ARNs)
    if params.policy_arns:
        kwargs["PolicyArns"] = [{"arn": arn} for arn in params.policy_arns]
    
    # Add inline session policy if provided
    if params.inline_policy:
        kwargs["Policy"] = params.inline_policy
    
    response = sts_client.assume_role(**kwargs)
    
    creds = response["Credentials"]
    return SessionCredentials(
        access_key_id=creds["AccessKeyId"],
        secret_access_key=creds["SecretAccessKey"],
        session_token=creds["SessionToken"],
        expiration=creds["Expiration"],
    )


def write_credential_file(
    credentials: SessionCredentials,
    path: Path,
) -> None:
    """
    Atomically write credentials to a credential_process JSON file.
    
    Uses temp file + rename for atomicity, with mode 0600 for security.
    
    Args:
        credentials: Credentials to write.
        path: Target path for the credential file.
    """
    data = credentials.to_credential_process_json()
    content = json.dumps(data, indent=2)
    
    # Write to temp file in same directory, then rename
    dir_path = path.parent
    fd, temp_path = tempfile.mkstemp(dir=dir_path, prefix=".cred-", suffix=".tmp")
    try:
        os.write(fd, content.encode("utf-8"))
        os.close(fd)
        os.chmod(temp_path, 0o600)
        os.rename(temp_path, path)
    except Exception:
        # Clean up temp file on failure
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def write_aws_config(
    profiles: list[str],
    aws_dir: Path,
) -> Path:
    """
    Write AWS config file with credential_process for each profile.
    
    Args:
        profiles: List of profile names (credential files must exist).
        aws_dir: Directory containing credential files (mounted at /run/claude-session/aws).
        
    Returns:
        Path to the written config file.
    """
    lines = []
    for profile in profiles:
        # First profile is [default], others are [profile name]
        if profile == profiles[0]:
            lines.append("[default]")
        else:
            lines.append(f"[profile {profile}]")
        
        # credential_process uses the container path
        container_path = f"/run/claude-session/aws/{profile}.json"
        lines.append(f"credential_process = cat {container_path}")
        lines.append("")
    
    config_path = aws_dir / "config"
    content = "\n".join(lines)
    
    fd, temp_path = tempfile.mkstemp(dir=aws_dir, prefix=".config-", suffix=".tmp")
    try:
        os.write(fd, content.encode("utf-8"))
        os.close(fd)
        os.chmod(temp_path, 0o644)
        os.rename(temp_path, config_path)
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    
    return config_path


def delete_credential_files(aws_dir: Path, profiles: list[str]) -> None:
    """
    Delete credential files for the given profiles.
    
    Args:
        aws_dir: Directory containing credential files.
        profiles: List of profile names.
    """
    for profile in profiles:
        cred_file = aws_dir / f"{profile}.json"
        try:
            cred_file.unlink(missing_ok=True)
        except OSError:
            pass
    
    # Also remove the config file
    config_file = aws_dir / "config"
    try:
        config_file.unlink(missing_ok=True)
    except OSError:
        pass


class CredentialRotator:
    """
    Background credential rotation manager.
    
    Renews credentials when they approach expiration.
    Uses short sleep intervals to survive laptop sleep.
    """
    
    SLEEP_INTERVAL = 30  # seconds between checks
    
    def __init__(
        self,
        renew_callback: Callable[[], bool],
        renewal_threshold: int = DEFAULT_RENEWAL_THRESHOLD,
        on_error: Optional[Callable[[Exception], None]] = None,
    ):
        """
        Initialize the rotator.
        
        Args:
            renew_callback: Called when renewal is needed. Returns True on success.
            renewal_threshold: Seconds before expiration to trigger renewal.
            on_error: Called on renewal errors.
        """
        self._renew_callback = renew_callback
        self._renewal_threshold = renewal_threshold
        self._on_error = on_error
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._expiration: Optional[datetime] = None
    
    def start(self, initial_expiration: datetime) -> None:
        """Start the rotation background thread."""
        self._expiration = initial_expiration
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
    
    def stop(self) -> None:
        """Stop the rotation thread."""
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)
    
    def update_expiration(self, expiration: datetime) -> None:
        """Update the tracked expiration time after renewal."""
        self._expiration = expiration
    
    def _run(self) -> None:
        """Background rotation loop."""
        while not self._stop_event.is_set():
            try:
                if self._expiration and self._needs_renewal():
                    success = self._renew_callback()
                    if not success and self._on_error:
                        self._on_error(Exception("Renewal callback returned False"))
            except Exception as e:
                if self._on_error:
                    self._on_error(e)
            
            # Short sleep intervals to survive laptop sleep
            self._stop_event.wait(self.SLEEP_INTERVAL)
    
    def _needs_renewal(self) -> bool:
        """Check if credentials need renewal."""
        if not self._expiration:
            return False
        renewal_time = self._expiration.timestamp() - self._renewal_threshold
        return time.time() >= renewal_time
