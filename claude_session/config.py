"""Configuration file and host directory layout."""

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml


BASE_DIR_NAME = ".claude-session"
DEFAULT_CONFIG_PATH = Path.home() / BASE_DIR_NAME / "claude-session.yaml"
DEFAULT_ROLE_NAME = "ClaudeCodeSession"
DEFAULT_SOURCE_PROFILE = "default"
DEFAULT_ANALYZER_IMAGE = "claude-session-analyzer"
# Stored as a full ARN so the default needs no iam:GetPolicy lookup.
DEFAULT_SESSION_POLICY_ARN = "arn:aws:iam::aws:policy/ReadOnlyAccess"
DEFAULT_TOKEN_FILE = Path.home() / BASE_DIR_NAME / "analyzer-token"

# The profile name becomes a filename and an AWS config section; the role name
# becomes part of an ARN. Both are rejected unless they are plain identifiers, so
# neither can escape its directory nor inject extra config lines.
PROFILE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")
# A profile *pattern* may also carry glob characters; matches are re-checked
# against PROFILE_PATTERN after expansion.
PROFILE_GLOB_PATTERN = re.compile(r"^[A-Za-z0-9*?\[\]!][A-Za-z0-9._@*?\[\]!-]{0,63}$")
ROLE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9+=,.@_-]{0,63}$")
REGION_PATTERN = re.compile(r"^[a-z0-9-]{1,32}$")
# Managed policy: a name (optionally with a path, e.g. job-function/ViewOnlyAccess) or a full ARN.
POLICY_REF_PATTERN = re.compile(r"^(arn:aws[a-z-]*:iam::(aws|\d{12}):policy/)?[A-Za-z0-9+=,.@_/-]{1,128}$")
IMAGE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9._-]+)?$")

MAX_MANAGED_POLICIES = 10  # AssumeRole PolicyArns limit

KNOWN_KEYS = {"source_profile", "profiles", "role_name", "region", "debug_renewal_seconds", "policies", "analysis"}


@dataclass
class PolicySpec:
    """
    An unresolved session policy: managed policy names or ARNs plus an
    optional inline JSON file. Resolution to ARNs and documents happens in
    `policies.py`, after the account is known.
    """

    managed: list[str] = field(default_factory=list)
    inline_file: Optional[Path] = None

    def is_empty(self) -> bool:
        return not self.managed and self.inline_file is None


@dataclass
class PolicyRule:
    match: list[str]  # profile globs, any may match
    spec: PolicySpec


@dataclass
class PoliciesConfig:
    """`policies:` section. `default` None means: a profile matching no rule gets no credentials."""

    default: Optional[PolicySpec] = field(default_factory=lambda: PolicySpec(managed=[DEFAULT_SESSION_POLICY_ARN]))
    rules: list[PolicyRule] = field(default_factory=list)


@dataclass
class AnalysisConfig:
    """`analysis:` section (Improve I2: the sandboxed report)."""

    image: str = DEFAULT_ANALYZER_IMAGE
    token_file: Path = field(default_factory=lambda: DEFAULT_TOKEN_FILE)


@dataclass
class Config:
    """Settings for a session. Precedence: CLI flag > config file > default."""

    # Host profiles (names or globs). `source_profile` is the Main-group single
    # profile and is used only when `profiles` is not set.
    profiles: list[str] = field(default_factory=lambda: [DEFAULT_SOURCE_PROFILE])
    role_name: str = DEFAULT_ROLE_NAME
    region: Optional[str] = None
    # Renew when fewer than this many seconds remain (debug aid for testing rotation).
    debug_renewal_seconds: Optional[int] = None
    policies: PoliciesConfig = field(default_factory=PoliciesConfig)
    # --policy / --policy-file: one policy for every profile, ignoring the rules.
    policy_override: Optional[PolicySpec] = None
    analysis: AnalysisConfig = field(default_factory=AnalysisConfig)

    @property
    def source_profile(self) -> str:
        """The first profile: it becomes [default] inside the container."""
        return self.profiles[0]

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
            config.profiles = [value]

        if "profiles" in data:  # wins over source_profile
            config.profiles = _parse_profiles(data["profiles"])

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

        if "policies" in data:
            config.policies = _parse_policies(data["policies"])

        if "analysis" in data:
            config.analysis = _parse_analysis(data["analysis"])

        return config


def _parse_profiles(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value or not all(isinstance(p, str) for p in value):
        raise ValueError("profiles must be a non-empty list of host profile names or globs")
    for pattern in value:
        if not PROFILE_GLOB_PATTERN.match(pattern):
            raise ValueError(f"profiles: {pattern!r} is not a valid profile name or glob")
    return list(dict.fromkeys(value))  # keep order, drop duplicates


def parse_policy_spec(value: Any, where: str) -> PolicySpec:
    """`{managed: [...], inline: path}` from the config file (or the CLI)."""
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be a mapping with 'managed' and/or 'inline'")
    unknown = sorted(set(value) - {"managed", "inline", "match"})
    if unknown:
        raise ValueError(f"{where}: unknown keys {', '.join(unknown)}")

    managed = value.get("managed") or []
    if isinstance(managed, str):
        managed = [managed]
    if not isinstance(managed, list) or not all(isinstance(m, str) for m in managed):
        raise ValueError(f"{where}.managed must be a list of policy names or ARNs")
    for ref in managed:
        if not POLICY_REF_PATTERN.match(ref):
            raise ValueError(f"{where}.managed: {ref!r} is not a policy name or ARN")
    if len(managed) > MAX_MANAGED_POLICIES:
        raise ValueError(f"{where}.managed: at most {MAX_MANAGED_POLICIES} managed policies per session")

    inline = value.get("inline")
    if inline is not None and (not isinstance(inline, str) or not inline.strip()):
        raise ValueError(f"{where}.inline must be a path to a JSON policy file")

    spec = PolicySpec(managed=list(dict.fromkeys(managed)), inline_file=Path(inline).expanduser() if inline else None)
    if spec.is_empty():
        raise ValueError(f"{where} must name at least one managed policy or an inline file")
    return spec


def _parse_policies(value: Any) -> PoliciesConfig:
    if value is None:
        return PoliciesConfig()
    if not isinstance(value, dict):
        raise ValueError("policies must be a mapping with 'default' and/or 'rules'")
    unknown = sorted(set(value) - {"default", "rules"})
    if unknown:
        raise ValueError(f"policies: unknown keys {', '.join(unknown)}")

    policies = PoliciesConfig()
    if "default" in value:
        # An explicit null disables the fallback: unmatched profiles fail closed.
        policies.default = None if value["default"] is None else parse_policy_spec(value["default"], "policies.default")

    rules = value.get("rules") or []
    if not isinstance(rules, list):
        raise ValueError("policies.rules must be a list")
    for i, rule in enumerate(rules):
        where = f"policies.rules[{i}]"
        if not isinstance(rule, dict) or "match" not in rule:
            raise ValueError(f"{where} must be a mapping with 'match'")
        match = rule["match"]
        if isinstance(match, str):
            match = [match]
        if not isinstance(match, list) or not match or not all(
            isinstance(m, str) and PROFILE_GLOB_PATTERN.match(m) for m in match
        ):
            raise ValueError(f"{where}.match must be a profile glob or a list of globs")
        policies.rules.append(PolicyRule(match=match, spec=parse_policy_spec(rule, where)))
    return policies


def _parse_analysis(value: Any) -> AnalysisConfig:
    if value is None:
        return AnalysisConfig()
    if not isinstance(value, dict):
        raise ValueError("analysis must be a mapping")
    unknown = sorted(set(value) - {"image", "token_file"})
    if unknown:
        raise ValueError(f"analysis: unknown keys {', '.join(unknown)}")

    analysis = AnalysisConfig()
    if value.get("image") is not None:
        image = value["image"]
        if not isinstance(image, str) or not IMAGE_PATTERN.match(image):
            raise ValueError("analysis.image must be a Docker image name")
        analysis.image = image
    if value.get("token_file") is not None:
        token_file = value["token_file"]
        if not isinstance(token_file, str) or not token_file.strip():
            raise ValueError("analysis.token_file must be a path")
        analysis.token_file = Path(token_file).expanduser()
    return analysis


class Layout:
    """
    Host directory layout under ~/.claude-session.

        sessions/<session-id>/meta.json        audit record, host only
        sessions/<session-id>/aws/             credential_process files, mounted read-only
        sessions/<session-id>/evidence.json    report input (claude-session report), host only
        sessions/<session-id>/report.md        analysis result, host only
        claude-auth/.credentials.json          Claude login token, shared by all sessions
        workspaces/<hash>/claude-data/         the container's ~/.claude, kept between sessions
        workspaces/<hash>/active.json          pid of the running session, if any
        analyzer-token                         Claude token for the analysis sandbox, mode 0600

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
