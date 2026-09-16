"""Session management: create, track, and clean up sessions."""

import json
import os
import re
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
from .devcontainer import (
    CREDENTIALS_FILE,
    WorkspaceSafetyError,
    ensure_network,
    find_container_by_workspace,
    generate_devcontainer_json,
    generate_workspace_hash,
    network_name,
    remove_container,
    remove_network,
    stop_container,
    write_devcontainer_json,
)
from .gitguard import describe_findings, find_git_dirs, snapshot_git_state
from .launchers import launch_devcontainer


def generate_session_id() -> str:
    """Generate a unique session ID: claude-<random hex>."""
    return f"claude-{secrets.token_hex(8)}"


def get_username_from_arn(caller_arn: str) -> str:
    """
    Extract username from AWS caller ARN.

    Examples:
        arn:aws:iam::123456789012:user/john.doe -> john.doe
        arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Admin/john.doe -> john.doe
        arn:aws:sts::123456789012:assumed-role/MyRole/session-name -> session-name

    Returns:
        Username or last part of ARN, sanitized for RoleSessionName.
    """
    # Get the last part after the final /
    parts = caller_arn.split("/")
    if len(parts) >= 2:
        username = parts[-1]
    else:
        # Fallback: use last part after :
        username = caller_arn.split(":")[-1]

    # Sanitize for RoleSessionName (alphanumeric, =,.@- only, max 64 chars)
    username = re.sub(r'[^a-zA-Z0-9=,.@\-]', '-', username)
    return username[:32]  # Leave room for session ID


def ensure_workspace_claude_data(base_dir: Path, workspace_hash: str) -> Path:
    """
    Ensure the per-workspace Claude home exists.

    This directory is mounted as ~/.claude inside the container, so everything
    Claude Code writes - history, IDE lock files with their websocket auth token,
    MCP config, hooks - stays scoped to this workspace.

    Args:
        base_dir: Base claude-session directory (~/.claude-session).
        workspace_hash: Hash of workspace path.

    Returns:
        Path to claude-data directory.
    """
    claude_data_dir = base_dir / "workspaces" / workspace_hash / "claude-data"

    # Create subdirectories that Claude Code expects
    (claude_data_dir / "projects").mkdir(parents=True, exist_ok=True)
    (claude_data_dir / "statsig").mkdir(parents=True, exist_ok=True)
    _restrict(claude_data_dir)

    # Create empty files if they don't exist
    todos_file = claude_data_dir / "todos.json"
    if not todos_file.exists():
        todos_file.write_text("[]")

    settings_file = claude_data_dir / "settings.json"
    if not settings_file.exists():
        settings_file.write_text("{}")

    return claude_data_dir


def migrate_shared_auth(auth_dir: Path) -> list[str]:
    """
    Reduce the shared auth directory to the login token alone.

    Earlier versions mounted this directory as ~/.claude, so it accumulated IDE
    lock files (which contain a usable websocket auth token), session keys and
    prompt history from every workspace - all readable by every other session.
    Anything that is not the token is moved aside rather than deleted.

    Returns:
        Names of the entries that were moved out.
    """
    if not auth_dir.is_dir():
        return []

    legacy_dir = auth_dir.parent / "claude-auth-legacy"
    moved = []

    for entry in sorted(auth_dir.iterdir()):
        if entry.name == CREDENTIALS_FILE:
            continue

        legacy_dir.mkdir(parents=True, exist_ok=True)
        _restrict(legacy_dir)

        dest = legacy_dir / entry.name
        if dest.exists() or dest.is_symlink():
            dest = legacy_dir / f"{entry.name}.{int(time.time())}"

        try:
            entry.rename(dest)
            moved.append(entry.name)
        except OSError as e:
            print(f"Warning: could not move {entry} out of the shared auth dir: {e}")

    return moved


def _restrict(path: Path) -> None:
    """Best-effort 0700 on a directory we own (no-op where chmod is meaningless)."""
    try:
        path.chmod(0o700)
    except (OSError, NotImplementedError):
        pass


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
    git_state_at_start: list[str] = field(default_factory=list)  # gitguard snapshot tokens
    git_findings: list[str] = field(default_factory=list)  # what the session introduced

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
            "git_state_at_start": self.git_state_at_start,
            "git_findings": self.git_findings,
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
            git_state_at_start=data.get("git_state_at_start", []),
            git_findings=data.get("git_findings", []),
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


def build_role_arn(account_id: str, role_name: str) -> str:
    """Build IAM role ARN from account ID and role name."""
    return f"arn:aws:iam::{account_id}:role/{role_name}"


def powershell_literal(value: str) -> str:
    """
    Quote a string for safe interpolation into a PowerShell script.

    Workspace directory names reach the host shell, and a repository can be
    cloned into a directory whose name is chosen by someone else.
    """
    cleaned = "".join(ch for ch in value if ch.isprintable())
    return "'" + cleaned.replace("'", "''") + "'"


class Session:
    """
    A claude-session instance.

    Manages credential lifecycle, rotation, and cleanup.
    """

    # Default session policy: ReadOnlyAccess (safe default)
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
        self.workspace_hash = generate_workspace_hash(self.workspace_path)
        self.network = network_name(self.workspace_hash)
        self.dirs = ensure_directories()
        self.session_dir = self.dirs["sessions"] / self.session_id

        # Ensure workspace-specific claude-data directory exists
        self.claude_data_dir = ensure_workspace_claude_data(self.dirs["base"], self.workspace_hash)

        # Ensure claude-auth directory exists
        self.claude_auth_dir = self.dirs["claude_auth"]
        self.claude_auth_dir.mkdir(parents=True, exist_ok=True)
        _restrict(self.claude_auth_dir)

        self._credentials: Optional[SessionCredentials] = None
        self._rotator: Optional[CredentialRotator] = None
        self._running = False
        self._username: Optional[str] = None  # Set during start() from caller identity

        # Snapshot of everything git will execute on the host, to diff at stop
        self._git_state_at_start = snapshot_git_state(Path(self.workspace_path))
        self._git_protected_paths: list[str] = []

        # Metadata
        self.metadata = SessionMetadata(
            session_id=self.session_id,
            start_time=datetime.now(timezone.utc).isoformat(),
            profiles=[config.source_profile],
            workspace_path=self.workspace_path,
            task_description=task_description,
            git_state_at_start=sorted(self._git_state_at_start),
        )

    def start(self) -> None:
        """
        Start the session.

        - Isolates the shared Claude auth directory down to the login token
        - Creates a dedicated Docker network
        - Generates devcontainer.json with security mounts
        - Validates the source profile
        - Assumes the target role
        - Writes credential files
        - Starts credential rotation
        - Opens VS Code in the devcontainer
        """
        print(f"Starting session {self.session_id}")
        print(f"Workspace hash: {self.workspace_hash}")

        # One-time cleanup of installs that shared the whole ~/.claude directory
        moved = migrate_shared_auth(self.claude_auth_dir)
        if moved:
            legacy_dir = self.claude_auth_dir.parent / "claude-auth-legacy"
            print(f"\nMoved {len(moved)} shared Claude file(s) out of {self.claude_auth_dir}:")
            print(f"  {', '.join(moved)}")
            print(f"They are kept in {legacy_dir}; only {CREDENTIALS_FILE} stays shared.")

        # Dedicated network, so this container cannot reach other sessions
        if ensure_network(self.network):
            print(f"Network: {self.network} (isolated)")
        else:
            self.network = None
            print("Warning: could not create a dedicated Docker network.")
            print("         The container will use the default bridge and may reach other containers.")

        # Generate devcontainer.json with conditional readonly mounts
        workspace = Path(self.workspace_path)
        try:
            self._git_protected_paths = write_devcontainer_json(
                workspace, self.workspace_hash, self.network
            )
        except WorkspaceSafetyError as e:
            print(f"\nError: {e}")
            raise SystemExit(1)

        if self._git_protected_paths:
            print(f"Generated devcontainer.json with readonly mounts for: {', '.join(self._git_protected_paths)}")
        else:
            print("Generated devcontainer.json (no git files to protect)")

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

        # Extract username from caller ARN
        self._username = get_username_from_arn(caller_arn)

        print(f"Account: {account_id}")
        print(f"Caller: {caller_arn}")
        print(f"Username: {self._username}")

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

        # AssumeRole parameters with username in session name for traceability
        # Format: claude-username-xxxxxxxx (e.g., claude-jane.doe-a1b2c3d4)
        session_hex = self.session_id.replace("claude-", "")  # Remove "claude-" prefix from session_id
        role_session_name = f"claude-{self._username}-{session_hex}"

        params = AssumeRoleParams(
            role_arn=role_arn,
            session_name=role_session_name,
            policy_arns=policy_arns,
        )

        # Assume the role
        self._credentials = assume_role(sts, params)
        self.metadata.access_key_ids.append(self._credentials.access_key_id)

        print(f"Role session name: {role_session_name}")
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

        # Try to auto-open VS Code
        self._launch_ide()

        # Wait for stop signal
        print("\nSession active. Press Ctrl+C to stop.")
        self._wait_for_stop()

    def stop(self) -> None:
        """
        Stop the session.

        - Stops credential rotation
        - Deletes credential files
        - Reports what the session added to any .git in the workspace
        - Removes the container and its network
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

        # Report git changes the host would execute (never touch them ourselves)
        self._report_git_findings()

        # Remove container to force rebuild on next start
        container_id = find_container_by_workspace(self.workspace_path)
        if container_id:
            print(f"Removing container {container_id[:12]} to force rebuild...")
            if remove_container(container_id):
                print("Container removed. Next start will rebuild with current security settings.")
            else:
                print("Warning: Could not remove container. Please rebuild manually.")

        # The network only exists for this workspace; removal fails while in use
        remove_network(network_name(self.workspace_hash))

        # Close VS Code window connected to this workspace
        self._close_vscode()

        # Record end time
        self.metadata.end_time = datetime.now(timezone.utc).isoformat()
        save_metadata(self.metadata, self.session_dir)

        print(f"\nSession {self.session_id} ended.")
        print(f"Session metadata saved to: {self.session_dir / 'meta.json'}")

    def _report_git_findings(self) -> None:
        """
        Diff the git state against the session start and report what is new.

        Nothing is moved or deleted: a legitimate `git init` plus `git remote add`
        looks the same as a malicious one, and breaking the first to contain the
        second costs more than it buys. The user gets the list and decides.
        """
        findings = snapshot_git_state(Path(self.workspace_path)) - self._git_state_at_start
        self.metadata.git_findings = sorted(findings)

        if not findings:
            return

        print("\n" + "=" * 60)
        print("GIT REVIEW: this session added or changed files that git runs on")
        print("YOUR HOST, outside the container:")
        print("=" * 60)
        for line in describe_findings(findings):
            print(line)
        print("\nReview them before running git in this workspace on the host.")
        print(f"The full list is in {self.session_dir / 'meta.json'}.")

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

    def _launch_ide(self) -> None:
        """Try to auto-open VS Code in devcontainer."""
        print("\n" + "=" * 60)
        print("SESSION STARTED")
        print("=" * 60)
        print(f"\nSession ID: {self.session_id}")
        print(f"Workspace: {self.workspace_path}")
        print(f"Policy: ReadOnlyAccess")
        print("\nLaunching VS Code...")

        success, message = launch_devcontainer(self.workspace_path)

        if success:
            print(f"\n{message}")
        else:
            # Fallback to manual instructions
            print(message)

        print("\n" + "=" * 60)

    def _close_vscode(self) -> None:
        """Close the VS Code window connected to this devcontainer."""
        print("Closing VS Code window...")

        workspace_name = Path(self.workspace_path).name

        # Try to close only the specific VS Code window using window title matching
        # The title format is typically: "workspace_name [Dev Container: ...] - Visual Studio Code"
        try:
            # Use wmctrl on Linux/WSL to close specific window by title
            result = subprocess.run(
                ["wmctrl", "-c", workspace_name],
                capture_output=True,
                timeout=5,
            )
            if result.returncode == 0:
                print("VS Code window closed.")
                return
        except FileNotFoundError:
            pass  # wmctrl not installed
        except subprocess.TimeoutExpired:
            pass

        # Fallback for WSL: use PowerShell with more precise window matching
        try:
            # Match window title that contains both workspace name AND "Dev Container"
            # This avoids closing other VS Code windows
            ps_script = f'''
$name = {powershell_literal(workspace_name)}
$windows = Get-Process Code -ErrorAction SilentlyContinue | Where-Object {{ $_.MainWindowTitle -like "*$name*" -and $_.MainWindowTitle -like "*Dev Container*" }}
if ($windows) {{
    $windows | ForEach-Object {{ $_.CloseMainWindow() | Out-Null }}
    "closed"
}} else {{
    "not_found"
}}
'''
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if "closed" in result.stdout:
                print("VS Code window closed.")
                return
        except (subprocess.TimeoutExpired, FileNotFoundError):
            pass
        except Exception:
            pass

        print("Note: VS Code may show 'disconnected' - close it manually if needed.")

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
