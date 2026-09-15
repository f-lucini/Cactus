"""Session management: create, track, and clean up sessions."""

import json
import os
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import boto3
from botocore.exceptions import ClientError

from .config import Config, ensure_directories
from .credentials import (
    AssumeRoleParams,
    CredentialRotator,
    SessionCredentials,
    assume_role,
    delete_credential_files,
    write_aws_config,
    write_credential_file,
    DEFAULT_RENEWAL_THRESHOLD,
)


def generate_session_id() -> str:
    """Generate a unique session ID: claude-<random hex>."""
    return f"claude-{secrets.token_hex(8)}"


@dataclass
class SessionMetadata:
    """Metadata for a session, persisted to meta.json."""
    
    session_id: str
    start_time: str
    end_time: Optional[str] = None
    profiles: list[str] = field(default_factory=list)
    accounts: list[str] = field(default_factory=list)
    session_policies: dict[str, list[str]] = field(default_factory=dict)  # profile -> policy ARNs
    task_description: Optional[str] = None
    access_key_ids: list[str] = field(default_factory=list)
    workspace_path: Optional[str] = None
    
    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "session_id": self.session_id,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "profiles": self.profiles,
            "accounts": self.accounts,
            "session_policies": self.session_policies,
            "task_description": self.task_description,
            "access_key_ids": self.access_key_ids,
            "workspace_path": self.workspace_path,
        }
    
    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionMetadata":
        """Create from dictionary."""
        return cls(
            session_id=data["session_id"],
            start_time=data["start_time"],
            end_time=data.get("end_time"),
            profiles=data.get("profiles", []),
            accounts=data.get("accounts", []),
            session_policies=data.get("session_policies", {}),
            task_description=data.get("task_description"),
            access_key_ids=data.get("access_key_ids", []),
            workspace_path=data.get("workspace_path"),
        )


def save_metadata(metadata: SessionMetadata, session_dir: Path) -> None:
    """Save session metadata to meta.json."""
    session_dir.mkdir(parents=True, exist_ok=True)
    meta_path = session_dir / "meta.json"
    
    content = json.dumps(metadata.to_dict(), indent=2)
    fd, temp_path = tempfile.mkstemp(dir=session_dir, prefix=".meta-", suffix=".tmp")
    try:
        os.write(fd, content.encode("utf-8"))
        os.close(fd)
        os.chmod(temp_path, 0o600)
        os.rename(temp_path, meta_path)
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def load_metadata(session_dir: Path) -> Optional[SessionMetadata]:
    """Load session metadata from meta.json."""
    meta_path = session_dir / "meta.json"
    if not meta_path.exists():
        return None
    
    with open(meta_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return SessionMetadata.from_dict(data)


def get_caller_identity(profile: str, region: Optional[str] = None) -> dict[str, str]:
    """
    Get caller identity for a profile.
    
    Returns:
        Dictionary with Account, Arn, UserId.
    """
    session = boto3.Session(profile_name=profile, region_name=region)
    sts = session.client("sts")
    return sts.get_caller_identity()


def extract_source_identity(caller_arn: str) -> str:
    """
    Extract a source identity from the caller ARN.
    
    For SSO roles, extracts the username portion.
    Example: arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_AdministratorAccess_abc123/user@example.com
    -> user@example.com
    """
    # assumed-role ARNs have format: arn:aws:sts::<account>:assumed-role/<role-name>/<session-name>
    if ":assumed-role/" in caller_arn:
        parts = caller_arn.split("/")
        if len(parts) >= 3:
            return parts[-1]  # session name, typically the username for SSO
    
    # Fallback: use the last part of the ARN
    return caller_arn.split("/")[-1] if "/" in caller_arn else caller_arn.split(":")[-1]


def build_role_arn(account_id: str, role_name: str) -> str:
    """Build IAM role ARN from account ID and role name."""
    return f"arn:aws:iam::{account_id}:role/{role_name}"


def find_container_by_workspace(workspace_path: str) -> Optional[str]:
    """
    Find a devcontainer by its workspace label.
    
    Args:
        workspace_path: The workspace path to search for.
        
    Returns:
        Container ID if found, None otherwise.
    """
    try:
        result = subprocess.run(
            ["docker", "ps", "-q", "--filter", f"label=devcontainer.local_folder={workspace_path}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip().split("\n")[0]
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass
    return None


def stop_container(container_id: str) -> bool:
    """
    Stop a Docker container.
    
    Args:
        container_id: Container ID to stop.
        
    Returns:
        True if stopped successfully, False otherwise.
    """
    try:
        result = subprocess.run(
            ["docker", "stop", container_id],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return result.returncode == 0
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False


class Session:
    """
    A claude-session instance.
    
    Manages credential lifecycle, rotation, and cleanup.
    """
    
    # Default session policy for Main: ReadOnlyAccess
    DEFAULT_POLICY_ARN = "arn:aws:iam::aws:policy/ReadOnlyAccess"
    
    def __init__(
        self,
        config: Config,
        workspace_path: str,
        task_description: Optional[str] = None,
    ):
        self.config = config
        self.workspace_path = os.path.abspath(workspace_path)
        self.task_description = task_description
        
        self.session_id = generate_session_id()
        self.dirs = ensure_directories()
        self.session_dir = self.dirs["sessions"] / self.session_id
        
        self._credentials: Optional[SessionCredentials] = None
        self._rotator: Optional[CredentialRotator] = None
        self._running = False
        
        # Metadata
        self.metadata = SessionMetadata(
            session_id=self.session_id,
            start_time=datetime.now(timezone.utc).isoformat(),
            profiles=[config.source_profile],
            workspace_path=self.workspace_path,
            task_description=task_description,
        )
    
    def start(self) -> None:
        """
        Start the session.
        
        - Validates the source profile
        - Assumes the target role
        - Writes credential files
        - Starts credential rotation
        - Opens VS Code in the devcontainer
        """
        print(f"Starting session {self.session_id}")
        
        # Get caller identity from source profile
        print(f"Using source profile: {self.config.source_profile}")
        try:
            identity = get_caller_identity(self.config.source_profile, self.config.region)
        except ClientError as e:
            error_code = e.response.get("Error", {}).get("Code", "")
            if error_code in ("ExpiredToken", "ExpiredTokenException"):
                print("\nError: Your AWS SSO session has expired.")
                print("Please run: aws sso login")
                print("Then try again.")
                raise SystemExit(1)
            raise
        
        account_id = identity["Account"]
        caller_arn = identity["Arn"]
        source_identity = extract_source_identity(caller_arn)
        
        print(f"Account: {account_id}")
        print(f"Caller: {caller_arn}")
        
        self.metadata.accounts = [account_id]
        
        # Build target role ARN
        role_arn = build_role_arn(account_id, self.config.role_name)
        print(f"Assuming role: {role_arn}")
        
        # Session policy
        policy_arns = [self.DEFAULT_POLICY_ARN]
        self.metadata.session_policies = {self.config.source_profile: policy_arns}
        print(f"Session policy: {policy_arns}")
        
        # Create STS client with source profile
        session = boto3.Session(
            profile_name=self.config.source_profile,
            region_name=self.config.region,
        )
        sts = session.client("sts")
        
        # AssumeRole parameters
        params = AssumeRoleParams(
            role_arn=role_arn,
            session_name=self.session_id,
            source_identity=source_identity,
            session_tag_value=self.session_id,
            policy_arns=policy_arns,
        )
        
        # Assume the role
        self._credentials = assume_role(sts, params)
        self.metadata.access_key_ids.append(self._credentials.access_key_id)
        
        print(f"Credentials obtained, expires: {self._credentials.expiration}")
        
        # Write credential files
        self._write_credentials()
        
        # Save metadata
        save_metadata(self.metadata, self.session_dir)
        
        # Start rotation
        renewal_threshold = self.config.debug_renewal_seconds or DEFAULT_RENEWAL_THRESHOLD
        
        def renew_callback() -> bool:
            return self._renew_credentials(sts, params)
        
        self._rotator = CredentialRotator(
            renew_callback=renew_callback,
            renewal_threshold=renewal_threshold,
            on_error=self._on_rotation_error,
        )
        self._rotator.start(self._credentials.expiration)
        
        self._running = True
        
        # Print instructions for opening VS Code
        self._print_vscode_instructions()
        
        # Wait for stop signal
        print("\nSession active. Press Ctrl+C to stop.")
        self._wait_for_stop()
    
    def stop(self) -> None:
        """
        Stop the session.
        
        - Stops credential rotation
        - Deletes credential files
        - Stops the container
        - Records end time
        """
        if not self._running:
            return
        
        print("\nStopping session...")
        self._running = False
        
        # Stop rotation
        if self._rotator:
            self._rotator.stop()
        
        # Delete credential files
        delete_credential_files(
            self.dirs["active_aws"],
            [self.config.source_profile],
        )
        print("Credential files deleted.")
        
        # Try to stop the container
        container_id = find_container_by_workspace(self.workspace_path)
        if container_id:
            print(f"Stopping container {container_id[:12]}...")
            if stop_container(container_id):
                print("Container stopped.")
            else:
                print("Warning: Could not stop container.")
        
        # Record end time
        self.metadata.end_time = datetime.now(timezone.utc).isoformat()
        save_metadata(self.metadata, self.session_dir)
        
        print(f"Session {self.session_id} ended.")
        print(f"Session metadata saved to: {self.session_dir / 'meta.json'}")
    
    def _write_credentials(self) -> None:
        """Write credential files and AWS config."""
        if not self._credentials:
            return
        
        # Write credential file for the profile
        cred_path = self.dirs["active_aws"] / f"{self.config.source_profile}.json"
        write_credential_file(self._credentials, cred_path)
        
        # Write AWS config
        write_aws_config([self.config.source_profile], self.dirs["active_aws"])
    
    def _renew_credentials(self, sts: Any, params: AssumeRoleParams) -> bool:
        """Renew credentials by calling AssumeRole again."""
        try:
            print("\nRenewing credentials...")
            self._credentials = assume_role(sts, params)
            self.metadata.access_key_ids.append(self._credentials.access_key_id)
            save_metadata(self.metadata, self.session_dir)
            
            self._write_credentials()
            
            if self._rotator:
                self._rotator.update_expiration(self._credentials.expiration)
            
            print(f"Credentials renewed, expires: {self._credentials.expiration}")
            return True
        except ClientError as e:
            error_code = e.response.get("Error", {}).get("Code", "")
            if error_code in ("ExpiredToken", "ExpiredTokenException"):
                print("\n" + "=" * 60)
                print("ERROR: Your AWS SSO session has expired.")
                print("Please run: aws sso login")
                print("Then credentials will be renewed automatically.")
                print("=" * 60)
            else:
                print(f"\nError renewing credentials: {e}")
            return False
    
    def _on_rotation_error(self, error: Exception) -> None:
        """Handle rotation errors."""
        print(f"\nRotation error: {error}")
    
    def _print_vscode_instructions(self) -> None:
        """Print instructions for opening VS Code in the devcontainer."""
        print("\n" + "=" * 60)
        print("SESSION STARTED")
        print("=" * 60)
        print(f"\nSession ID: {self.session_id}")
        print(f"Workspace: {self.workspace_path}")
        print(f"\nTo open VS Code in the devcontainer:")
        print(f"  1. Open VS Code")
        print(f"  2. Open the folder: {self.workspace_path}")
        print(f"  3. When prompted, click 'Reopen in Container'")
        print(f"     Or use Command Palette: 'Dev Containers: Reopen in Container'")
        print("\nThe container will have AWS credentials with ReadOnlyAccess.")
        print("=" * 60)
    
    def _wait_for_stop(self) -> None:
        """Wait for Ctrl+C or other stop signal."""
        def signal_handler(sig, frame):
            self.stop()
            sys.exit(0)
        
        signal.signal(signal.SIGINT, signal_handler)
        signal.signal(signal.SIGTERM, signal_handler)
        
        try:
            while self._running:
                time.sleep(1)
        except KeyboardInterrupt:
            self.stop()
