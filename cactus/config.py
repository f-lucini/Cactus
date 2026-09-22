"""Configuration file and host directory layout."""

import fnmatch
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml


BASE_DIR_NAME = ".cactus"
DEFAULT_CONFIG_PATH = Path.home() / BASE_DIR_NAME / "cactus.yaml"
DEFAULT_ROLE_NAME = "CactusAgentRole"
DEFAULT_SOURCE_PROFILE = "default"
DEFAULT_ANALYZER_IMAGE = "cactus-analyzer"
# Stored as a full ARN so the default needs no iam:GetPolicy lookup.
DEFAULT_SESSION_POLICY_ARN = "arn:aws:iam::aws:policy/ReadOnlyAccess"
DEFAULT_TOKEN_FILE = Path.home() / BASE_DIR_NAME / "analyzer-token"

# Automatic analysis after a session ends (Optional O1): on by default. The
# default delay is short so the report is ready soon; CloudTrail can still be
# lagging (delivery takes up to ~15 min), so raise it if the report shows no
# events.
DEFAULT_ANALYSIS_AUTO = True
DEFAULT_ANALYSIS_DELAY_MINUTES = 5
DEFAULT_ANALYSIS_LEVEL = "critical"
ANALYSIS_LEVELS = ("critical", "medium", "low")

# Privilege-escalation guard (Optional O2): the deny set added to every session's
# inline policy. `off` (the default) adds only the always-on sts:AssumeRole* deny;
# `low`/`medium`/`high` add that level's compact deny set (see escalation.py:
# at most 256/512/1024 of the 2048 inline characters). The deployed role has its
# own level, a CloudFormation parameter, not a config setting.
DEFAULT_ESCALATION_LEVEL = "low"
ESCALATION_LEVELS = ("low", "medium", "high")
SESSION_ESCALATION_LEVELS = ("off", *ESCALATION_LEVELS)
DEFAULT_SESSION_ESCALATION = "off"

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
# A VS Code extension id: publisher.name (both segments 1-64 of the allowed set).
EXTENSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}\.[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
# A Debian/Ubuntu package name (Policy Manual 5.6.1): what `tools` installs into the image.
TOOL_PATTERN = re.compile(r"^[a-z0-9][a-z0-9+.-]{1,63}$")

# `-p none` (and its synonyms) and `profiles: []` mean the session gets no AWS
# credentials at all: no role is assumed, no credential file is written and
# ~/.aws is not mounted into the container. Useful for a workspace that only
# needs the sandbox, not the cloud.
NO_AWS_TOKENS = ("none", "null", "no", "off", "-")

MAX_MANAGED_POLICIES = 10  # AssumeRole PolicyArns limit
MAX_EXTENSIONS = 30
MAX_TOOLS = 30

# What every container has, whatever the config says (shown as fixed by the UI):
# Claude Code and Microsoft's Live Preview (a local web server for static pages
# from the editor); the AWS CLI, Terraform and git in the tools image.
BUILTIN_EXTENSIONS = ("anthropic.claude-code", "ms-vscode.live-server")
BUILTIN_TOOLS = ("aws-cli", "terraform", "git")

KNOWN_KEYS = {
    "source_profile", "profiles", "role_name", "roles", "region", "debug_renewal_seconds", "policies", "analysis",
    "ask_access", "claude_cli", "escalation_guard", "editor", "extensions", "tools", "default_profile",
    "forward_host_sockets",
}
# Keys from earlier versions and what replaced them; ignored with a warning.
LEGACY_KEYS = {"sandbox_context": "ask_access", "permission_requests": "ask_access", "claude_perm": "ask_access"}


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
    # --policy-file: profile glob -> inline file, laid over whatever rule or
    # default the profile gets ("*" is the bare form). First match wins.
    inline_overrides: dict[str, Path] = field(default_factory=dict)


@dataclass
class AnalysisConfig:
    """`analysis:` section (Improve I2: the sandboxed report; Optional O1/O3)."""

    image: str = DEFAULT_ANALYZER_IMAGE
    token_file: Path = field(default_factory=lambda: DEFAULT_TOKEN_FILE)
    # O1: run `cactus report` on its own after the session ends.
    auto: bool = DEFAULT_ANALYSIS_AUTO
    delay_minutes: int = DEFAULT_ANALYSIS_DELAY_MINUTES
    # O3: critical (default) | medium | low. `low` also pulls read events.
    level: str = DEFAULT_ANALYSIS_LEVEL


@dataclass
class EscalationConfig:
    """
    `escalation_guard:` (Optional O2): the deny set carried by every session's
    inline policy, `off` | `low` | `medium` | `high`.

    `inline` false is `off`: only the always-on sts:AssumeRole* deny. With
    `inline` true the `level`'s compact deny set (see escalation.py) is added
    too, within a budget that leaves room for grants. The role deployed from the
    CloudFormation template has its own level (`EscalationGuardLevel`), chosen at
    deploy time; the config never changes a deployed role.
    """

    level: str = DEFAULT_ESCALATION_LEVEL
    inline: bool = False

    @property
    def session_level(self) -> str:
        """`off`, or the level applied to the session policy."""
        return self.level if self.inline else "off"

    @classmethod
    def for_session(cls, level: str) -> "EscalationConfig":
        """The config for a session level (`off` | `low` | `medium` | `high`)."""
        return _parse_escalation(level)


@dataclass
class Config:
    """Settings for a session. Precedence: CLI flag > config file > default."""

    # Host profiles (names or globs). `source_profile` is the Main-group single
    # profile and is used only when `profiles` is not set.
    profiles: list[str] = field(default_factory=lambda: [DEFAULT_SOURCE_PROFILE])
    # The IAM role assumed in every account, unless `roles` maps the profile
    # to another one (profile glob -> role name, first match wins).
    role_name: str = DEFAULT_ROLE_NAME
    roles: dict[str, str] = field(default_factory=dict)
    region: Optional[str] = None
    # Renew when fewer than this many seconds remain (debug aid for testing rotation).
    debug_renewal_seconds: Optional[int] = None
    policies: PoliciesConfig = field(default_factory=PoliciesConfig)
    analysis: AnalysisConfig = field(default_factory=AnalysisConfig)
    escalation_guard: EscalationConfig = field(default_factory=EscalationConfig)
    # `cactus-perm` inside the container: a generated CLAUDE.md with the session's
    # policies and rules (managed instructions) plus the command Claude uses to
    # ask you for an extra AWS permission. One switch, on by default.
    ask_access: bool = True
    # Build the Claude Code CLI into the tools image (the VS Code extension needs
    # no CLI). Baked into the prebuilt image, so it costs one build, not one per start.
    claude_cli: bool = False
    # Preferred editor for the `e` (edit) answer to a permission request. None
    # falls back to $VISUAL / $EDITOR / nano / vi (see permissions.py).
    editor: Optional[str] = None
    # Extra VS Code extension ids installed in the container besides claude-code.
    extensions: list[str] = field(default_factory=list)
    # Extra Ubuntu packages baked into the tools image besides the AWS CLI and
    # Terraform (installed from the distro repos, APT-verified; one image per set).
    tools: list[str] = field(default_factory=list)
    # Profile to use as [default] in the container. None means no [default] section
    # is created (each profile keeps only its own name). When set, the profile
    # must be in the profiles list.
    default_profile: Optional[str] = None
    # VS Code's Dev Containers extension forwards the host's gpg-agent and X11
    # sockets into every container it starts, on its own. Both are container ->
    # host bridges (see docs/SECURITY.md), so cactus blocks them by default;
    # true leaves VS Code's behaviour untouched.
    forward_host_sockets: bool = False

    @property
    def no_aws(self) -> bool:
        """True for a session with no AWS credentials at all (`-p none`, `profiles: []`)."""
        return not self.profiles

    @property
    def source_profile(self) -> Optional[str]:
        """The first profile (for backward compatibility), or None with no_aws."""
        return self.profiles[0] if self.profiles else None

    def role_for(self, profile: str) -> str:
        """The IAM role name to assume for a (concrete) host profile."""
        for pattern, role in self.roles.items():
            if fnmatch.fnmatchcase(profile, pattern):
                return role
        return self.role_name

    @classmethod
    def load(
        cls,
        config_path: Optional[Path] = None,
        cli_overrides: Optional[dict[str, Any]] = None,
    ) -> "Config":
        """
        Load the config file, then apply non-None CLI overrides on top.

        A missing default file is fine; a missing file given explicitly is an error.
        Three keys merge rather than replace: `roles` (the CLI's entries are
        checked before the file's), `extensions` and `tools` (the CLI's are
        added to the file's).

        Raises:
            ValueError: invalid values or unreadable file.
        """
        data: dict[str, Any] = {}

        if config_path is not None:
            data = cls._read_file(config_path)
        elif DEFAULT_CONFIG_PATH.exists():
            data = cls._read_file(DEFAULT_CONFIG_PATH)

        for key, value in (cli_overrides or {}).items():
            if value is None:
                continue
            if key == "roles" and isinstance(value, dict) and isinstance(data.get("roles"), dict):
                value = {**value, **{k: v for k, v in data["roles"].items() if k not in value}}
            if key in ("extensions", "tools") and isinstance(value, list):
                existing = data.get(key) or []
                value = [*(existing if isinstance(existing, list) else [existing]), *value]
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

        for key in sorted(set(data) & set(LEGACY_KEYS)):
            print(f"Warning: `{key}` was replaced by `{LEGACY_KEYS[key]}` (on by default); ignoring it", file=sys.stderr)
            del data[key]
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

        if "roles" in data:
            config.roles = _parse_roles(data["roles"])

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

        if "escalation_guard" in data:
            config.escalation_guard = _parse_escalation(data["escalation_guard"])

        if "ask_access" in data:
            if not isinstance(data["ask_access"], bool):
                raise ValueError("ask_access must be true or false")
            config.ask_access = data["ask_access"]

        if "claude_cli" in data:
            if not isinstance(data["claude_cli"], bool):
                raise ValueError("claude_cli must be true or false")
            config.claude_cli = data["claude_cli"]

        if "editor" in data:
            value = data["editor"]
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError("editor must be null or a command string (e.g. vim)")
            config.editor = value.strip() if isinstance(value, str) else None

        if "extensions" in data:
            config.extensions = _parse_extensions(data["extensions"])

        if "tools" in data:
            config.tools = _parse_tools(data["tools"])

        if "default_profile" in data:
            value = data["default_profile"]
            if value is not None and (not isinstance(value, str) or not PROFILE_PATTERN.match(value)):
                raise ValueError("default_profile must be null or a valid profile name")
            config.default_profile = value

        if "forward_host_sockets" in data:
            if not isinstance(data["forward_host_sockets"], bool):
                raise ValueError("forward_host_sockets must be true or false")
            config.forward_host_sockets = data["forward_host_sockets"]

        return config


def _parse_profiles(value: Any) -> list[str]:
    """
    `profiles:` -> the host profiles to include, or `[]` for a session with no
    AWS access (`profiles: []`, `profiles: null` or a no-AWS token such as
    `profiles: none`; see NO_AWS_TOKENS).
    """
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], str) \
            and value[0].strip().lower() in NO_AWS_TOKENS:
        return []
    if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
        raise ValueError("profiles must be a list of host profile names or globs (use [] for no AWS access)")
    if not value:
        return []
    for pattern in value:
        if not PROFILE_GLOB_PATTERN.match(pattern):
            raise ValueError(f"profiles: {pattern!r} is not a valid profile name or glob")
    return list(dict.fromkeys(value))  # keep order, drop duplicates


def _parse_roles(value: Any) -> dict[str, str]:
    """`roles:` - profile glob -> IAM role name, in order of precedence."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("roles must be a mapping of profile name or glob -> IAM role name")
    roles: dict[str, str] = {}
    for pattern, role in value.items():
        if not isinstance(pattern, str) or not PROFILE_GLOB_PATTERN.match(pattern):
            raise ValueError(f"roles: {pattern!r} is not a valid profile name or glob")
        if not isinstance(role, str) or not ROLE_NAME_PATTERN.match(role):
            raise ValueError(f"roles: {role!r} for {pattern!r} is not a valid IAM role name")
        roles[pattern] = role
    return roles


def split_profile_prefix(value: str) -> tuple[Optional[str], str]:
    """
    `PROFILE=VALUE` -> (profile glob, value); a bare VALUE -> (None, value).

    Used by --role, --policy and --policy-file. The prefix is only taken as a
    profile when it is a valid profile name or glob, so a value that happens
    to contain '=' (IAM allows it in policy and role names) is left alone.
    """
    prefix, sep, rest = value.partition("=")
    if sep and rest and PROFILE_GLOB_PATTERN.match(prefix):
        return prefix, rest
    return None, value


def parse_role_args(values: list[str]) -> tuple[Optional[str], dict[str, str]]:
    """`--role [PROFILE=]NAME` (repeated) -> (role_name for every profile, per-profile roles)."""
    role_name: Optional[str] = None
    roles: dict[str, str] = {}
    for value in values:
        profile, role = split_profile_prefix(value)
        if not ROLE_NAME_PATTERN.match(role):
            raise ValueError(f"--role: {role!r} is not a valid IAM role name")
        if profile is None:
            if role_name is not None and role_name != role:
                raise ValueError(f"--role: {role_name!r} and {role!r} both given for every profile; use PROFILE=NAME")
            role_name = role
        else:
            roles[profile] = role
    return role_name, roles


def parse_permission_args(values: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    """
    `-p PROFILE[=POLICY]` (repeated) -> (profiles in order, profile -> managed policies).

    A profile given without a policy is included with whatever the config maps
    to it; one given with several policies (repeated `-p`) gets all of them.
    """
    profiles: list[str] = []
    managed: dict[str, list[str]] = {}
    for value in values:
        profile, policy = split_profile_prefix(value)
        if profile is None:  # no "=": the whole value is the profile
            profile, policy = value, None
        if profile not in profiles:
            profiles.append(profile)
        if policy is not None:
            managed.setdefault(profile, []).append(policy)
    return profiles, managed


def apply_cli_policies(
    policies: PoliciesConfig, managed: dict[str, list[str]], inline_files: list[str],
) -> PoliciesConfig:
    """
    `-p PROFILE=POLICY` and `--policy-file [PROFILE=]PATH` on top of the file's
    `policies:` section.

    Each profile with a policy becomes a rule checked before every rule of the
    file; a profile without one falls through to the file's rules and default.
    Inline files are laid over the policy a profile ends up with (the bare form
    over every profile), replacing the file's `inline` for it if there was one.
    The role stays the ceiling either way.
    """
    rules = [
        PolicyRule(match=[profile], spec=parse_policy_spec({"managed": refs}, f"-p {profile}="))
        for profile, refs in managed.items()
    ]
    overrides: dict[str, Path] = {}
    everyone: Optional[Path] = None
    for value in inline_files:
        profile, path = split_profile_prefix(value)
        if not path.strip():
            raise ValueError("--policy-file: the path is empty")
        if profile is None:
            if everyone is not None and everyone != Path(path).expanduser():
                raise ValueError("--policy-file: two inline files for every profile; one is allowed")
            everyone = Path(path).expanduser()
        elif overrides.get(profile, Path(path).expanduser()) != Path(path).expanduser():
            raise ValueError(f"--policy-file: two inline files for {profile}; one is allowed")
        else:
            overrides[profile] = Path(path).expanduser()
    if everyone is not None:
        overrides["*"] = everyone
    return PoliciesConfig(
        default=policies.default,
        rules=rules + list(policies.rules),
        inline_overrides={**overrides, **{k: v for k, v in policies.inline_overrides.items() if k not in overrides}},
    )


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
    unknown = sorted(set(value) - {"image", "token_file", "auto", "delay_minutes", "level"})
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
    if "auto" in value:
        if not isinstance(value["auto"], bool):
            raise ValueError("analysis.auto must be true or false")
        analysis.auto = value["auto"]
    if "delay_minutes" in value:
        delay = value["delay_minutes"]
        if isinstance(delay, bool) or not isinstance(delay, int) or delay < 0:
            raise ValueError("analysis.delay_minutes must be a non-negative integer")
        analysis.delay_minutes = delay
    if value.get("level") is not None:
        level = value["level"]
        if level not in ANALYSIS_LEVELS:
            raise ValueError(f"analysis.level must be one of {', '.join(ANALYSIS_LEVELS)}")
        analysis.level = level
    return analysis


def _parse_escalation(value: Any) -> EscalationConfig:
    """
    `escalation_guard:` - the session level as a string (`off` | `low` | `medium`),
    or the older mapping {level, inline} (`inline: false` is `off`).
    """
    if value is None:
        return EscalationConfig()
    if value is False:
        # YAML 1.1 reads a bare `off` as the boolean false; it is the `off` level.
        value = "off"
    if isinstance(value, str):
        value = {"level": "low", "inline": False} if value == "off" else {"level": value, "inline": True}
    if not isinstance(value, dict):
        raise ValueError(
            f"escalation_guard must be one of {', '.join(SESSION_ESCALATION_LEVELS)} (or a mapping with 'level' and 'inline')"
        )
    unknown = sorted(set(value) - {"level", "inline"})
    if unknown:
        raise ValueError(f"escalation_guard: unknown keys {', '.join(unknown)}")
    escalation = EscalationConfig()
    if value.get("level") is not None:
        level = value["level"]
        if level not in ESCALATION_LEVELS:
            raise ValueError(f"escalation_guard.level must be one of {', '.join(SESSION_ESCALATION_LEVELS)}")
        escalation.level = level
    if "inline" in value:
        if not isinstance(value["inline"], bool):
            raise ValueError("escalation_guard.inline must be true or false")
        escalation.inline = value["inline"]
    return escalation


def _parse_tools(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
        raise ValueError("tools must be a list of Ubuntu package names")
    for tool in value:
        if not TOOL_PATTERN.match(tool):
            raise ValueError(f"tools: {tool!r} is not a valid package name (lowercase letters, digits, '+', '.', '-')")
    if len(value) > MAX_TOOLS:
        raise ValueError(f"tools: at most {MAX_TOOLS} packages")
    return sorted(dict.fromkeys(value))  # one image per set: the order must not matter


def _parse_extensions(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(e, str) for e in value):
        raise ValueError("extensions must be a list of VS Code extension ids (publisher.name)")
    for ext in value:
        if not EXTENSION_PATTERN.match(ext):
            raise ValueError(f"extensions: {ext!r} is not a valid extension id (publisher.name)")
    if len(value) > MAX_EXTENSIONS:
        raise ValueError(f"extensions: at most {MAX_EXTENSIONS} extensions")
    return list(dict.fromkeys(value))


class Layout:
    """
    Host directory layout under ~/.cactus.

        sessions/<session-id>/meta.json        audit record, host only
        sessions/<session-id>/aws/             credential_process files, mounted read-only
        sessions/<session-id>/context/         CLAUDE.md for the container (ask_access), mounted read-only
        sessions/<session-id>/bin/cactus-perm  the request command (ask_access), mounted read-only
        sessions/<session-id>/requests/        permission requests written by the container, mounted read-write
        sessions/<session-id>/responses/       answers written by the tool, mounted read-only
        sessions/<session-id>/permission-requests.jsonl   log of every request and answer, host only
        sessions/<session-id>/evidence.json    report input (cactus report), host only
        sessions/<session-id>/report.md        analysis result, host only
        claude-auth/.credentials.json          Claude login, shared: copied to and from every workspace's
                                               claude-data by the host, never mounted (see login.py)
        workspaces/<hash>/claude-data/         the container's ~/.claude, kept between sessions
        workspaces/<hash>/active.json          pid of the running session, if any
        workspaces/<hash>/policies/<profile>.json   statements granted with `A`, merged into every session here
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

    def context_dir(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "context"

    def bin_dir(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "bin"

    def requests_dir(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "requests"

    def responses_dir(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "responses"

    def permission_log(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "permission-requests.jsonl"

    def workspace_dir(self, workspace_hash: str) -> Path:
        return self.workspaces / workspace_hash

    def claude_data_dir(self, workspace_hash: str) -> Path:
        return self.workspace_dir(workspace_hash) / "claude-data"

    def active_file(self, workspace_hash: str) -> Path:
        return self.workspace_dir(workspace_hash) / "active.json"

    def workspace_policy_file(self, workspace_hash: str, profile: str) -> Path:
        return self.workspace_dir(workspace_hash) / "policies" / f"{profile}.json"

    def ensure(self, workspace_hash: Optional[str] = None, session_id: Optional[str] = None) -> "Layout":
        """Create the base directories, plus the workspace and session ones when given."""
        dirs = [self.base, self.sessions, self.claude_auth, self.workspaces]
        if workspace_hash:
            dirs += [self.workspace_dir(workspace_hash), self.claude_data_dir(workspace_hash)]
        if session_id:
            dirs += [self.session_dir(session_id), self.aws_dir(session_id)]
        self.ensure_dirs(*dirs)
        return self

    @staticmethod
    def ensure_dirs(*dirs: Path) -> None:
        """Create directories (mode 0700) before Docker gets a chance to create them as root."""
        for d in dirs:
            d.mkdir(parents=True, exist_ok=True)
            restrict(d)


def restrict(path: Path) -> None:
    """Best-effort 0700: credentials and login tokens live here."""
    try:
        path.chmod(0o700)
    except (OSError, NotImplementedError):
        pass
