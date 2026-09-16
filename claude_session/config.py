"""Configuration file and host directory layout."""

import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import yaml


BASE_DIR_NAME = ".claude-session"
DEFAULT_CONFIG_PATH = Path.home() / BASE_DIR_NAME / "claude-session.yaml"
DEFAULT_ROLE_NAME = "ClaudeCodeSession"
DEFAULT_SOURCE_PROFILE = "default"

# The profile name becomes a filename and an AWS config section; the role name
# becomes part of an ARN. Both are rejected unless they are plain identifiers, so
# neither can escape its directory nor inject extra config lines.
PROFILE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")
ROLE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9+=,.@_-]{0,63}$")
REGION_PATTERN = re.compile(r"^[a-z0-9-]{1,32}$")

KNOWN_KEYS = {"source_profile", "role_name", "region", "debug_renewal_seconds"}


@dataclass
class Config:
    """Settings for a session. Precedence: CLI flag > config file > default."""

    source_profile: str = DEFAULT_SOURCE_PROFILE
    role_name: str = DEFAULT_ROLE_NAME
    region: Optional[str] = None
    # Renew when fewer than this many seconds remain (debug aid for testing rotation).
    debug_renewal_seconds: Optional[int] = None

    @classmethod
    def load(
        cls,
        config_path: Optional[Path] = None,
        cli_overrides: Optional[dict[str, Any]] = None,
    ) -> "Config":
        """
        Load the config file, then apply non-None CLI overrides on top.

        A missing default file is fine; a missing file given explicitly is an error.

        Raises:
            ValueError: invalid values or unreadable file.
        """
        data: dict[str, Any] = {}

        if config_path is not None:
            data = cls._read_file(config_path)
        elif DEFAULT_CONFIG_PATH.exists():
            data = cls._read_file(DEFAULT_CONFIG_PATH)

        for key, value in (cli_overrides or {}).items():
            if value is not None:
                data[key] = value

        return cls._from_dict(data)

    @staticmethod
    def _read_file(path: Path) -> dict[str, Any]:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
        except OSError as e:
            raise ValueError(f"cannot read config file {path}: {e}") from e
        except yaml.YAMLError as e:
            raise ValueError(f"config file {path} is not valid YAML: {e}") from e

        if not isinstance(data, dict):
            raise ValueError(f"config file must be a YAML mapping, got {type(data).__name__}")

        unknown = sorted(set(data) - KNOWN_KEYS)
        if unknown:
            print(f"Warning: ignoring unknown config keys: {', '.join(unknown)}", file=sys.stderr)
        return data

    @classmethod
    def _from_dict(cls, data: dict[str, Any]) -> "Config":
        config = cls()

        if "source_profile" in data:
            value = data["source_profile"]
            if not isinstance(value, str) or not PROFILE_PATTERN.match(value):
                raise ValueError(
                    "source_profile must be 1-64 characters of letters, digits, '.', '_', '@' or '-'"
                )
            config.source_profile = value

        if "role_name" in data:
            value = data["role_name"]
            if not isinstance(value, str) or not ROLE_NAME_PATTERN.match(value):
                raise ValueError("role_name must be 1-64 characters valid in an IAM role name")
            config.role_name = value

        if "region" in data:
            value = data["region"]
            if value is not None and (not isinstance(value, str) or not REGION_PATTERN.match(value)):
                raise ValueError("region must be null or an AWS region name")
            config.region = value

        if "debug_renewal_seconds" in data:
            value = data["debug_renewal_seconds"]
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
                raise ValueError("debug_renewal_seconds must be a positive integer")
            config.debug_renewal_seconds = value

        return config


class Layout:
    """
    Host directory layout under ~/.claude-session.

        sessions/<session-id>/meta.json        audit record, host only
        sessions/<session-id>/aws/             credential_process files, mounted read-only
        claude-auth/.credentials.json          Claude login token, shared by all sessions
        workspaces/<hash>/claude-data/         the container's ~/.claude, kept between sessions
        workspaces/<hash>/active.json          pid of the running session, if any

    Credentials are per session, so two sessions on the same project can run
    with different policies; Claude state is per workspace, so a project keeps
    its history across sessions and never sees another project's.
    """

    def __init__(self, base: Optional[Path] = None):
        self.base = base or Path.home() / BASE_DIR_NAME

    @property
    def sessions(self) -> Path:
        return self.base / "sessions"

    @property
    def claude_auth(self) -> Path:
        return self.base / "claude-auth"

    @property
    def workspaces(self) -> Path:
        return self.base / "workspaces"

    def session_dir(self, session_id: str) -> Path:
        return self.sessions / session_id

    def aws_dir(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "aws"

    def workspace_dir(self, workspace_hash: str) -> Path:
        return self.workspaces / workspace_hash

    def claude_data_dir(self, workspace_hash: str) -> Path:
        return self.workspace_dir(workspace_hash) / "claude-data"

    def active_file(self, workspace_hash: str) -> Path:
        return self.workspace_dir(workspace_hash) / "active.json"

    def ensure(self, workspace_hash: Optional[str] = None, session_id: Optional[str] = None) -> "Layout":
        """Create the base directories, plus the workspace and session ones when given."""
        dirs = [self.base, self.sessions, self.claude_auth, self.workspaces]
        if workspace_hash:
            dirs += [self.workspace_dir(workspace_hash), self.claude_data_dir(workspace_hash)]
        if session_id:
            dirs += [self.session_dir(session_id), self.aws_dir(session_id)]
        for d in dirs:
            d.mkdir(parents=True, exist_ok=True)
            restrict(d)
        return self


def restrict(path: Path) -> None:
    """Best-effort 0700: credentials and login tokens live here."""
    try:
        path.chmod(0o700)
    except (OSError, NotImplementedError):
        pass
