"""Session lifecycle: assume the roles, deliver credentials, rotate, clean up."""

import json
import os
import re
import secrets
import signal
import sys
import time
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import boto3
from botocore.exceptions import BotoCoreError, ClientError, SSOTokenLoadError, UnauthorizedSSOTokenError

from .config import Config, Layout, restrict
from .credentials import (
    DEFAULT_RENEWAL_THRESHOLD,
    AssumeRoleParams,
    CredentialRotator,
    SessionCredentials,
    assume_role,
    atomic_write,
    delete_credential_files,
    write_aws_config,
    write_credential_file,
)
from .devcontainer import (
    CREDENTIALS_FILE,
    ensure_network,
    find_container_by_workspace,
    network_name,
    remove_container,
    remove_network,
    workspace_hash,
    write_devcontainer_json,
)
from .gitguard import describe_findings, snapshot_git_state
from .launcher import close_vscode_window, open_in_devcontainer
from .policies import (
    PACKED_SIZE_WARN_PERCENT,
    PolicyError,
    ResolvedPolicy,
    describe_managed,
    expand_profiles,
    load_inline_file,
    resolve_policy,
    select_spec,
)


SSO_EXPIRED_CODES = {"ExpiredToken", "ExpiredTokenException"}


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
    regions: dict[str, str] = field(default_factory=dict)  # profile -> region used for STS
    session_policies: dict[str, Any] = field(default_factory=dict)  # profile -> ResolvedPolicy.to_dict()
    task_description: Optional[str] = None
    access_key_ids: list[str] = field(default_factory=list)  # every key issued, all profiles
    access_keys: dict[str, list[str]] = field(default_factory=dict)  # profile -> keys issued
    workspace_path: Optional[str] = None
    git_state_at_start: list[str] = field(default_factory=list)
    git_findings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionMetadata":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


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
    return f"claude-{secrets.token_hex(8)}"


def username_from_arn(caller_arn: str) -> str:
    """
    Last path element of the caller ARN, sanitised for RoleSessionName.

        arn:aws:sts::123:assumed-role/AWSReservedSSO_Admin_x/john.doe -> john.doe
        arn:aws:iam::123:user/john.doe                                -> john.doe
    """
    username = caller_arn.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    return re.sub(r"[^a-zA-Z0-9=,.@\-]", "-", username)[:32]


def build_role_arn(account_id: str, role_name: str) -> str:
    return f"arn:aws:iam::{account_id}:role/{role_name}"


def migrate_shared_auth(auth_dir: Path) -> list[str]:
    """
    Reduce the shared auth directory to the login token alone.

    Earlier versions mounted this directory as ~/.claude, so it accumulated IDE
    lock files (which contain a usable websocket auth token), session keys and
    prompt history from every workspace. Everything but the token is moved to
    a sibling `claude-auth-legacy` directory, never deleted and never followed.

    Returns:
        Names of the entries that were moved.
    """
    if not auth_dir.is_dir():
        return []

    legacy_dir = auth_dir.parent / "claude-auth-legacy"
    moved = []
    for entry in sorted(auth_dir.iterdir()):
        if entry.name == CREDENTIALS_FILE:
            continue
        legacy_dir.mkdir(parents=True, exist_ok=True)
        restrict(legacy_dir)
        dest = legacy_dir / entry.name
        if dest.exists() or dest.is_symlink():
            dest = legacy_dir / f"{entry.name}.{int(time.time())}"
        try:
            entry.rename(dest)
            moved.append(entry.name)
        except OSError as e:
            print(f"Warning: could not move {entry} out of the shared auth dir: {e}")
    return moved


def read_active(active_file: Path) -> Optional[dict[str, Any]]:
    """The {session_id, pid} record of a running session, or None."""
    try:
        data = json.loads(active_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and "pid" in data else None


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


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


def format_policy_table(states: list[ProfileState]) -> list[str]:
    """profile -> account -> managed policies -> inline file, for the confirmation prompt."""
    rows = [("Profile", "Account", "Managed policies", "Inline")]
    for state in states:
        managed = ", ".join(describe_managed(a) for a in state.policy.managed_arns) or "-"
        inline = state.policy.inline_file or "(deny sts:AssumeRole* only)"
        rows.append((state.name, state.account_id, managed, inline))
    widths = [max(len(row[i]) for row in rows) for i in range(3)]
    lines = []
    for i, row in enumerate(rows):
        lines.append("  ".join([row[0].ljust(widths[0]), row[1].ljust(widths[1]), row[2].ljust(widths[2]), row[3]]))
        if i == 0:
            lines.append("-" * len(lines[0]))
    return lines


class Session:
    """One session: assume the roles, feed the container, rotate, tear down."""

    def __init__(
        self,
        config: Config,
        workspace_path: str,
        task_description: Optional[str] = None,
        launch_ide: bool = True,
        layout: Optional[Layout] = None,
        assume_yes: bool = False,
    ):
        self.config = config
        self.workspace_path = os.path.abspath(workspace_path)
        self.launch_ide = launch_ide
        self.assume_yes = assume_yes
        self.session_id = generate_session_id()
        self.ws_hash = workspace_hash(self.workspace_path)
        self.layout = (layout or Layout()).ensure(self.ws_hash, self.session_id)
        self.session_dir = self.layout.session_dir(self.session_id)
        self.aws_dir = self.layout.aws_dir(self.session_id)
        self.network: Optional[str] = network_name(self.ws_hash)

        self._states: list[ProfileState] = []
        self._rotator: Optional[CredentialRotator] = None
        self._stopped = False

        # Snapshot of everything git would execute on the host, diffed at stop.
        self._git_state_at_start = snapshot_git_state(Path(self.workspace_path))

        self.metadata = SessionMetadata(
            session_id=self.session_id,
            start_time=_now(),
            task_description=task_description,
            workspace_path=self.workspace_path,
            git_state_at_start=sorted(self._git_state_at_start),
        )

    # --- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        """
        Bring the session up and return. Call `wait()` to block, `stop()` to tear down.

        Raises:
            SessionError: another session is active on this workspace, a policy
                cannot be resolved, the user declined, or the SSO login expired.
            WorkspaceSafetyError: .devcontainer in the workspace is a symlink.
        """
        active = read_active(self.layout.active_file(self.ws_hash))
        if active and pid_alive(int(active["pid"])):
            raise SessionError(
                f"session {active['session_id']} is already active on this workspace (pid {active['pid']}).\n"
                f"Stop it with: claude-session stop {self.workspace_path}"
            )

        print(f"Starting session {self.session_id}")
        print(f"Workspace: {self.workspace_path} ({self.ws_hash})")

        moved = migrate_shared_auth(self.layout.claude_auth)
        if moved:
            print(f"Moved {len(moved)} shared Claude file(s) to {self.layout.claude_auth.parent / 'claude-auth-legacy'}:")
            print(f"  {', '.join(moved)}  (only {CREDENTIALS_FILE} stays shared)")

        # Everything local first: profiles, rules and inline files. Nothing
        # touches AWS if one of them is wrong.
        try:
            profiles = expand_profiles(self.config.profiles, self._available_profiles())
            specs = {p: select_spec(p, self.config.policies, self.config.policy_override) for p in profiles}
            for spec in specs.values():
                if spec.inline_file:
                    load_inline_file(spec.inline_file)
        except PolicyError as e:
            raise SessionError(str(e)) from e
        print(f"Profiles: {', '.join(profiles)}")

        # Identity and policy per profile. Still no credentials issued.
        for profile in profiles:
            self._states.append(self._prepare_profile(profile, specs[profile]))

        print("\nSession policies (the role in each account remains the ceiling):")
        for line in format_policy_table(self._states):
            print("  " + line)
        for state in self._states:
            for warning in state.policy.warnings:
                print(f"  Warning [{state.name}]: {warning}")
        if not self._confirm("Start the session with these policies?"):
            raise SessionError("aborted by the user")

        for state in self._states:
            print(f"Assuming {state.params.role_arn} as {state.params.session_name}")
            self._assume(state)

        # Container plumbing.
        if ensure_network(self.network):
            print(f"Network: {self.network}")
        else:
            self.network = None
            print("Warning: could not create a Docker network; the container will use the default bridge.")

        protected = write_devcontainer_json(Path(self.workspace_path), self.ws_hash, self.session_id, self.network)
        print("Wrote .devcontainer/devcontainer.json" + (f" (read-only: {', '.join(protected)})" if protected else ""))

        self._write_credentials()
        atomic_write(
            self.layout.active_file(self.ws_hash),
            json.dumps({"session_id": self.session_id, "pid": os.getpid()}),
            0o600,
        )
        save_metadata(self.metadata, self.session_dir)

        self._rotator = CredentialRotator(
            renew=self._renew_credentials,
            expiration=min(s.credentials.expiration for s in self._states),
            renewal_threshold=self.config.debug_renewal_seconds or DEFAULT_RENEWAL_THRESHOLD,
        )
        self._rotator.start()

        print("\n" + "=" * 60 + f"\nSESSION {self.session_id} STARTED\n" + "=" * 60)
        if self.launch_ide:
            _ok, message = open_in_devcontainer(self.workspace_path)
            print(message)

    def wait(self) -> None:
        """Block until Ctrl+C or SIGTERM (which `claude-session stop` sends)."""
        def on_sigterm(_sig, _frame):
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, on_sigterm)
        print("\nSession active. Press Ctrl+C to stop.")
        try:
            while True:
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
        print("\nStopping session...")

        if self._rotator:
            self._rotator.stop()

        delete_credential_files(self.aws_dir)
        self.layout.active_file(self.ws_hash).unlink(missing_ok=True)
        print("Credential files deleted.")

        self._report_git_findings()
        teardown_container(self.workspace_path, self.ws_hash)
        close_vscode_window(self.workspace_path)

        self.metadata.end_time = _now()
        if self.metadata.access_key_ids:
            save_metadata(self.metadata, self.session_dir)
            print(f"Session {self.session_id} ended. Metadata: {self.session_dir / 'meta.json'}")
            print(f"Activity report (after CloudTrail catches up, ~15 min): claude-session report {self.session_id}")
        else:  # a start that never got credentials leaves no record
            try:
                self.session_dir.rmdir()
            except OSError:
                pass

    # --- internals ---------------------------------------------------------

    @staticmethod
    def _available_profiles() -> list[str]:
        """Host profiles from ~/.aws/config and ~/.aws/credentials (no AWS call)."""
        try:
            return list(boto3.session.Session().available_profiles)
        except BotoCoreError:
            return []

    def _prepare_profile(self, profile: str, spec: Any) -> ProfileState:
        boto_session = boto3.Session(profile_name=profile, region_name=self.config.region)
        sts = boto_session.client("sts")
        try:
            identity = sts.get_caller_identity()
        except (ClientError, BotoCoreError) as e:
            if _sso_expired(e):
                raise SessionError(f"your AWS SSO session for profile {profile!r} has expired. Run: aws sso login") from e
            raise
        account_id = identity["Account"]
        print(f"[{profile}] caller: {identity['Arn']}")

        # iam:GetPolicy is needed only to turn policy *names* into ARNs.
        iam = boto_session.client("iam") if any(not r.startswith("arn:") for r in spec.managed) else None
        try:
            policy = resolve_policy(spec, account_id, iam)
        except PolicyError as e:
            raise SessionError(f"profile {profile!r}: {e}") from e

        params = AssumeRoleParams(
            role_arn=build_role_arn(account_id, self.config.role_name),
            session_name=f"claude-{username_from_arn(identity['Arn'])}-{self.session_id.removeprefix('claude-')}",
            policy_arns=policy.managed_arns,
            inline_policy=policy.inline_document,
        )
        state = ProfileState(
            name=profile,
            sts=sts,
            account_id=account_id,
            caller_arn=identity["Arn"],
            region=boto_session.region_name or "us-east-1",
            policy=policy,
            params=params,
        )
        self.metadata.profiles.append(profile)
        self.metadata.accounts.append(account_id)
        self.metadata.regions[profile] = state.region
        self.metadata.session_policies[profile] = policy.to_dict()
        return state

    def _confirm(self, question: str) -> bool:
        if self.assume_yes:
            return True
        try:
            answer = input(f"\n{question} [y/N] ")
        except EOFError:
            raise SessionError("no terminal to confirm the policies on; pass --yes to skip the prompt") from None
        return answer.strip().lower() in ("y", "yes")

    def _assume(self, state: ProfileState) -> None:
        state.credentials = assume_role(state.sts, state.params)
        self.metadata.access_key_ids.append(state.credentials.access_key_id)
        self.metadata.access_keys.setdefault(state.name, []).append(state.credentials.access_key_id)
        size = state.credentials.packed_policy_size
        if size is not None and size >= PACKED_SIZE_WARN_PERCENT:
            print(f"  Warning [{state.name}]: session policy uses {size}% of the packed size limit")
        print(f"  [{state.name}] credentials obtained, expire at {state.credentials.expiration}")

    def _write_credentials(self) -> None:
        for state in self._states:
            write_credential_file(state.credentials, self.aws_dir / f"{state.name}.json")
        write_aws_config([s.name for s in self._states], self.aws_dir)

    def _renew_credentials(self) -> Optional[datetime]:
        """
        Rotator callback: renew every profile close to expiration. Returns the
        earliest expiration across profiles, so a profile whose renewal failed
        is retried on the next tick while the others are left alone.
        """
        threshold = self.config.debug_renewal_seconds or DEFAULT_RENEWAL_THRESHOLD
        now = time.time()
        renewed = False
        for state in self._states:
            if now < state.credentials.expiration.timestamp() - threshold:
                continue
            try:
                self._assume(state)
                renewed = True
            except (ClientError, BotoCoreError) as e:
                if _sso_expired(e):
                    print(f"\nCannot renew credentials for {state.name}: your AWS SSO session has expired.")
                    print("Run `aws sso login` in another terminal; renewal is retried automatically.")
                else:
                    print(f"\nCannot renew credentials for {state.name}: {e}")

        if not renewed:
            return None
        save_metadata(self.metadata, self.session_dir)
        self._write_credentials()
        return min(s.credentials.expiration for s in self._states)

    def _report_git_findings(self) -> None:
        """
        Diff the git state against the session start and report what is new.

        Nothing is moved or deleted: a legitimate `git init` plus `git remote add`
        looks the same as a malicious one. The user gets the list and decides.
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


def teardown_container(workspace_path: str, ws_hash: str) -> None:
    """Remove the workspace's container (so the next start rebuilds) and its network."""
    container_id = find_container_by_workspace(workspace_path)
    if container_id:
        if remove_container(container_id):
            print(f"Container {container_id[:12]} removed.")
        else:
            print(f"Warning: could not remove container {container_id[:12]}; remove it manually.")
    remove_network(network_name(ws_hash))


def stop_workspace(workspace_path: str, layout: Optional[Layout] = None, timeout: float = 30) -> bool:
    """
    `claude-session stop`: signal the running session, or clean up after a dead one.

    Returns:
        True if something was stopped or cleaned up.
    """
    workspace_path = os.path.abspath(workspace_path)
    layout = layout or Layout()
    ws_hash = workspace_hash(workspace_path)
    active_file = layout.active_file(ws_hash)
    active = read_active(active_file)

    if active and pid_alive(int(active["pid"])):
        print(f"Stopping session {active['session_id']} (pid {active['pid']})...")
        os.kill(int(active["pid"]), signal.SIGTERM)
        deadline = time.time() + timeout
        while active_file.exists() and time.time() < deadline:
            time.sleep(0.5)
        if active_file.exists():
            print("Warning: the session did not stop in time; cleaning up anyway.")
        else:
            print(f"Session {active['session_id']} stopped.")
            return True

    # No live process: clean up whatever a crashed session left behind.
    active_file.unlink(missing_ok=True)
    teardown_container(workspace_path, ws_hash)

    if active:
        session_dir = layout.session_dir(active["session_id"])
        delete_credential_files(layout.aws_dir(active["session_id"]))
        metadata = load_metadata(session_dir)
        if metadata and not metadata.end_time:
            metadata.end_time = _now()
            save_metadata(metadata, session_dir)
        print(f"Cleaned up after session {active['session_id']}.")
        return True

    print("No active session on this workspace.")
    return False


def list_sessions(layout: Layout, limit: int = 10) -> list[SessionMetadata]:
    """Most recent sessions first, for `claude-session report` without an id."""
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
