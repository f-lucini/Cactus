"""
Configuration API routes: the effective config, the config file (as a mapping
or as text), host profiles, and inline policies pasted in the UI.
"""

import hashlib
import json
import shutil
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

import yaml
from fastapi import APIRouter, HTTPException, Query, status

import boto3
from botocore.exceptions import BotoCoreError

from cactus.egress import AWS_DENY, AWS_HOSTS, CLAUDE_HOSTS, EDITOR_HOSTS, PACKAGE_HOSTS
from cactus.config import (
    CANARY_USER_FILES,
    CanariesConfig,
    CHANNEL_TITLES,
    CHANNEL_TYPES,
    EFFORT_LEVELS,
    AGENT_EFFORTS,
    MODEL_AGENTS,
    MODEL_LISTS,
    MODEL_SUGGESTIONS,
    REMOTE_AGENT_PERMISSIONS,
    ChannelConfig,
    RemoteConfig,
    ResumeConfig,
    CleanupConfig,
    ANALYSIS_ENGINE_CLAUDE,
    ANALYSIS_ENGINES,
    ANALYSIS_LEVELS,
    BASE_DIR_NAME,
    BUILTIN_EXTENSIONS,
    builtin_extensions,
    BUILTIN_TOOLS,
    REMOVABLE_EXTENSIONS,
    REMOVABLE_TOOLS,
    DEFAULT_ANALYSIS_AUTO_MINUTES,
    DEFAULT_PUSH_BRANCHES,
    DEFAULT_ANALYSIS_LEVEL,
    DEFAULT_ANALYSIS_NOTIFY,
    DEFAULT_ASSISTANT,
    DEFAULT_ASSISTANT_CODE,
    DEFAULT_ASSISTANT_MODEL,
    DEFAULT_UPDATE_CHECK,
    DEFAULT_BUDGET_ENFORCE,
    DEFAULT_CHECK_ACCESS_NOT_GRANTED,
    DEFAULT_CONFIG_PATH,
    DEFAULT_CRITICAL_ACTIONS,
    DEFAULT_MONITOR_MINUTES,
    DEFAULT_ORGS_DIR,
    DEFAULT_SESSION_ESCALATION,
    DEFAULT_SESSION_POLICY,
    DEFAULT_SOURCE_PROFILE,
    EGRESS_MODES,
    EGRESS_OPEN,
    GIT_IDENTITY_HOST,
    KNOWN_KEYS,
    SESSION_ESCALATION_LEVELS,
    Config,
    Layout,
    list_orgs,
    org_config_path,
    overlay,
    read_active_org,
    write_active_org,
)
from cactus.agents import AGENTS, AUTH_LOGIN, AUTH_MODES, DEFAULT_AGENT
from cactus.launcher import DEFAULT_ATTACH, DEFAULT_EDITOR, EDITORS, attached
from cactus.credentials import atomic_write
from cactus.ssologin import sso_region
from cactus.escalation import level_costs
from cactus.exfiltration import EXFILTRATION_LEVELS, exfiltration_costs
from cactus.destructive import destructive_costs
from cactus.policies import (CACTUS_POLICIES, INLINE_POLICY_MAX_CHARS, PolicyError, load_inline_file,
                             validate_inline_document)

from ..models import (
    ConfigFileRequest,
    ConfigFileResponse,
    ConfigResponse,
    ConfigUpdateRequest,
    ErrorResponse,
    OrgListResponse,
    OrgSelectRequest,
    OrgSummary,
    PolicyFileRequest,
    PolicyFileResponse,
    SavedPolicy,
)


router = APIRouter(prefix="/config", tags=["config"])

# Where the UI saves policies typed into it, next to the config.
POLICIES_DIR = Path.home() / BASE_DIR_NAME / "policies"

# Named policies the session form offers (what the CLI's short forms resolve
# to). Not a dictionary the tool relies on: any name or ARN still works, as long
# as its document fits the session layer's 2,048 characters with the others
# (measured in November 2026; AWS's ReadOnlyAccess, ViewOnlyAccess and
# SecurityAudit are tens of thousands, hence `readonly`).
COMMON_POLICIES: list[dict[str, Any]] = [
    {"value": "readonly", "label": "readonly (Cactus's compact part of ReadOnlyAccess)", "group": "Read-only"},
    {"value": "viewonly", "label": "viewonly (Cactus's compact part of ViewOnlyAccess)", "group": "Read-only"},
    {"value": "orgreadonly", "label": "orgreadonly (Cactus's compact part of AWSOrganizationsReadOnlyAccess)",
     "group": "Read-only"},
    {"value": "AmazonS3ReadOnlyAccess", "label": "AmazonS3ReadOnlyAccess", "group": "Read-only"},
    {"value": "AmazonEC2ReadOnlyAccess", "label": "AmazonEC2ReadOnlyAccess", "group": "Read-only"},
    {"value": "AmazonVPCReadOnlyAccess", "label": "AmazonVPCReadOnlyAccess", "group": "Read-only"},
    {"value": "AWSLambda_ReadOnlyAccess", "label": "AWSLambda_ReadOnlyAccess", "group": "Read-only"},
    {"value": "AmazonDynamoDBReadOnlyAccess", "label": "AmazonDynamoDBReadOnlyAccess", "group": "Read-only"},
    {"value": "AmazonRDSReadOnlyAccess", "label": "AmazonRDSReadOnlyAccess", "group": "Read-only"},
    {"value": "AmazonEC2ContainerRegistryReadOnly", "label": "AmazonEC2ContainerRegistryReadOnly", "group": "Read-only"},
    {"value": "AWSCloudFormationReadOnlyAccess", "label": "AWSCloudFormationReadOnlyAccess", "group": "Read-only"},
    {"value": "CloudWatchLogsReadOnlyAccess", "label": "CloudWatchLogsReadOnlyAccess", "group": "Read-only"},
    {"value": "AmazonSSMReadOnlyAccess", "label": "AmazonSSMReadOnlyAccess", "group": "Read-only"},
    {"value": "IAMReadOnlyAccess", "label": "IAMReadOnlyAccess", "group": "Read-only"},
    {"value": "AWSLambda_FullAccess", "label": "AWSLambda_FullAccess", "group": "Development"},
    {"value": "AmazonS3FullAccess", "label": "AmazonS3FullAccess", "group": "Development"},
    {"value": "AmazonEC2FullAccess", "label": "AmazonEC2FullAccess", "group": "Development"},
    {"value": "AmazonEC2ContainerRegistryPowerUser", "label": "AmazonEC2ContainerRegistryPowerUser", "group": "Development"},
    {"value": "AmazonSQSFullAccess", "label": "AmazonSQSFullAccess", "group": "Development"},
    {"value": "AmazonSNSFullAccess", "label": "AmazonSNSFullAccess", "group": "Development"},
    {"value": "AWSStepFunctionsFullAccess", "label": "AWSStepFunctionsFullAccess", "group": "Development"},
    {"value": "AmazonKinesisFullAccess", "label": "AmazonKinesisFullAccess", "group": "Development"},
    {"value": "AWSCloudFormationFullAccess", "label": "AWSCloudFormationFullAccess", "group": "Development"},
    {"value": "AmazonAPIGatewayAdministrator", "label": "AmazonAPIGatewayAdministrator", "group": "Development"},
    {"value": "ElasticLoadBalancingFullAccess", "label": "ElasticLoadBalancingFullAccess", "group": "Development"},
    {"value": "AmazonRoute53FullAccess", "label": "AmazonRoute53FullAccess", "group": "Development"},
    # Broad: most of an account (PowerUserAccess: all but IAM, Organizations and the account) or a whole
    # job function. AWS's job-function policies are thousands of characters, too large for scoped
    # credentials' 2,048-character layer: Cactus's own parts of them are offered instead, named in place of
    # readonly, and on a cactus role they stand for the job function itself, passed by ARN.
    {"value": "PowerUserAccess", "label": "PowerUserAccess", "group": "Admin"},
    # Each may pass a few roles of its job function's (iam:PassRole): flagged like the escalation check flags it.
    {"value": "netadmin", "label": "netadmin (Cactus's compact part of NetworkAdministrator)", "group": "Admin",
     "escalates": True},
    {"value": "dbadmin", "label": "dbadmin (Cactus's compact part of DatabaseAdministrator)", "group": "Admin",
     "escalates": True},
    {"value": "sysadmin", "label": "sysadmin (Cactus's compact part of SystemAdministrator)", "group": "Admin",
     "escalates": True},
    # `escalates`: this policy lets a session rewrite IAM (iam:PassRole, role
    # creation, policy versions), which is what raises the escalation guard to
    # medium at start. The UI says so before the session is started; the check
    # itself runs then, on the session policy (escalation.py).
    {"value": "AdministratorAccess", "label": "AdministratorAccess", "group": "Admin", "escalates": True},
]
# `role_label`: what Cactus's own stand for on a cactus role (the AWS policy itself, by ARN). The value stays
# the same, so a choice made before switching between scoped credentials and a role is the right one after.
for _option in COMMON_POLICIES:
    if _option["value"] in CACTUS_POLICIES:
        _option["role_label"] = f"{_option['value']} (AWS {CACTUS_POLICIES[_option['value']][1].rsplit('/', 1)[-1]})"

DEFAULTS: dict[str, Any] = {
    "profiles": [DEFAULT_SOURCE_PROFILE],
    "region": None,
    "ask_access": True,
    "agent": DEFAULT_AGENT,
    "ide": DEFAULT_EDITOR,
    "attach": DEFAULT_ATTACH,
    "agent_cli": False,
    "lock_installs": False,
    "mcp_only": False,
    "role_name": None,
    "ceiling": None,
    "destructive_guard": "off",
    "destructive_tag": None,
    "destructive_costs": destructive_costs(),
    "editor": None,
    "extensions": [],
    "tools": [],
    "dockerfile": None,
    "cleanup": asdict(CleanupConfig()),
    "builtin_extensions": list(BUILTIN_EXTENSIONS),
    # Per agent: its own extension first, then Live Preview (VS Code's; see editor_extensions).
    "builtin_extensions_by_agent": {name: list(builtin_extensions(agent)) for name, agent in AGENTS.items()},
    # What each editor adds to the agents' extensions: Live Preview in VS Code, nothing in the editors with an AI.
    "editor_extensions": {key: list(builtin_extensions(editor=e)) for key, e in EDITORS.items()},
    "agents": [{"value": a.name, "label": a.title, "extension": a.vscode_extension, "experimental": a.experimental}
               for a in AGENTS.values()],
    # Each editor's ways to attach, the default (SSH) first, with the extension each one needs.
    "ides": [{"value": e.key, "label": e.name, "attach": e.attach, "extension": e.remote_extension,
              "attaches": [{"value": way, "extension": attached(e, way).remote_extension,
                            "forwards": list(attached(e, way).forwards)} for way in e.attaches],
              "command": e.command, "experimental": e.experimental, "own_ai": e.own_ai} for e in EDITORS.values()],
    "builtin_tools": list(BUILTIN_TOOLS),
    # The built-in ones `-<id>` in `extensions` or `tools` leaves out.
    "removable_extensions": list(REMOVABLE_EXTENSIONS),
    "removable_tools": list(REMOVABLE_TOOLS),
    "policies": {"default": {"managed": [DEFAULT_SESSION_POLICY], "inline": None}, "rules": []},
    "analysis": {
        "auto_minutes": DEFAULT_ANALYSIS_AUTO_MINUTES,
        "level": DEFAULT_ANALYSIS_LEVEL,
        "notify": DEFAULT_ANALYSIS_NOTIFY,
        "monitor_minutes": DEFAULT_MONITOR_MINUTES,
        "engine": ANALYSIS_ENGINE_CLAUDE,
        "engine_set": False,
        "engine_preference": None,
        "profile": None,
        "region": None,
    },
    "policy_validation": {
        "validate": True,
        "auto_fix": True,
        "check_access_not_granted": DEFAULT_CHECK_ACCESS_NOT_GRANTED,
        "critical_actions": list(DEFAULT_CRITICAL_ACTIONS),
    },
    "logging_account": {
        "profile": None,
        "region": None,
        "athena": {"enabled": False, "database": "cactus_cloudtrail_db", "table": "cloudtrail_logs",
                   "workgroup": "cactus-audit"},
    },
    "orgs_dir": str(DEFAULT_ORGS_DIR),
    "escalation_guard": {"level": DEFAULT_SESSION_ESCALATION},
    "analysis_levels": list(ANALYSIS_LEVELS),
    "analysis_engines": list(ANALYSIS_ENGINES),
    # The guards' levels and what each costs of the guard layer's 2,048
    # characters (its own layer: the session policy keeps all of its own).
    "escalation_levels": list(SESSION_ESCALATION_LEVELS),
    "escalation_costs": level_costs(),
    "exfiltration_levels": list(EXFILTRATION_LEVELS),
    "exfiltration_costs": exfiltration_costs(),
    "inline_policy_max_chars": INLINE_POLICY_MAX_CHARS,
    "auth": {"mode": AUTH_LOGIN, "agent_profile": None, "region": None, "model": None, "host_login": "separate"},
    "auth_modes": list(AUTH_MODES),
    "git": {"identity": GIT_IDENTITY_HOST, "credentials": [], "ssh_key": None, "host_config": [], "clone": False,
            "push_branches": list(DEFAULT_PUSH_BRANCHES)},
    # exfiltration_guard None: `account` with the allowlist, `off` without.
    "egress": {"mode": EGRESS_OPEN, "allow": [], "deny": [], "undeny": [], "packages": True, "analysis": False,
               "upstream": None, "upstream_credentials": None, "exfiltration_guard": None},
    "egress_modes": list(EGRESS_MODES),
    "budget": {"agent_tokens": None, "aws_usd": None, "enforce": DEFAULT_BUDGET_ENFORCE, "pricing_profile": None},
    "canaries": asdict(CanariesConfig()),
    "canary_user_files": list(CANARY_USER_FILES),
    "remote": asdict(RemoteConfig()),
    "remote_agent_permissions": list(REMOTE_AGENT_PERMISSIONS),
    "models": {},
    "model_agents": list(MODEL_AGENTS),
    "effort_levels": list(EFFORT_LEVELS),
    "model_suggestions": {agent: list(names) for agent, names in MODEL_SUGGESTIONS.items()},
    "agent_efforts": {agent: list(levels) for agent, levels in AGENT_EFFORTS.items()},
    "model_lists": dict(MODEL_LISTS),
    "channel": asdict(ChannelConfig()),
    "resume": asdict(ResumeConfig()),
    "channel_types": [{"value": kind, "label": CHANNEL_TITLES.get(kind, kind)} for kind in CHANNEL_TYPES],
    "assistant": DEFAULT_ASSISTANT,
    "assistant_model": DEFAULT_ASSISTANT_MODEL,
    "assistant_code": DEFAULT_ASSISTANT_CODE,
    "update_check": DEFAULT_UPDATE_CHECK,
    # What an allowlist session always reaches (egress.py), shown locked next to `allow`.
    "egress_builtin": {"aws": list(AWS_HOSTS), "claude": list(CLAUDE_HOSTS), "editor": list(EDITOR_HOSTS),
                       # By agent (its sign-in, auth: login) and by editor (its server and extensions).
                       "agent_hosts": {name: list(a.login_hosts) for name, a in AGENTS.items()},
                       "editor_hosts": {key: list(e.hosts) for key, e in EDITORS.items()},
                       "packages": list(PACKAGE_HOSTS), "denied": list(AWS_DENY)},
    "common_policies": COMMON_POLICIES,
    "known_keys": sorted(KNOWN_KEYS),
}


def channel_status(kind: Optional[str]) -> dict[str, Any]:
    """
    Whether the channel is paired, has an authenticator and a paired
    companion, and its session bots, from the files `cactus setup channel`,
    `companion` and the remote sessions write; and whether qrencode is
    installed, which the companion's pairing needs (its code is a QR code).
    """
    from cactus.channel import ChannelStore, providers
    from cactus.companion import Pairing
    from cactus.sessionbots import bots

    store = ChannelStore(Layout().channel)
    services = [providers()[kind]] if kind in providers() else list(providers().values())
    return {"paired": any(store.paired(s) for s in services), "authenticator": store.totp_seed() is not None,
            "authenticator_starts": store.totp_seed(starts=True) is not None,
            "companion_paired": Pairing.load(store.dir) is not None,
            "session_bots": [b.username for b in bots(store)], "qrencode": shutil.which("qrencode") is not None}


def _target(org: Optional[str]) -> Path:
    """The file a request is about: the main config, or an organization's (name checked first)."""
    return _checked_org_path(org) if org else DEFAULT_CONFIG_PATH


def _read_file_data(path: Path) -> tuple[dict[str, Any], bool]:
    """The file's mapping and whether the file exists (an unreadable file is a 500)."""
    if not path.is_file() or path.is_symlink():
        return {}, False
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError) as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Cannot read {path}: {e}") from e
    if not isinstance(data, dict):
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"{path} must be a YAML mapping")
    return data, True


def _validate_mapping(data: Any, org: Optional[str] = None) -> dict[str, Any]:
    """
    The same checks Config.load applies to the file, as a 400 instead of a
    warning + ValueError. An organization's file is checked laid over the main
    config, since that is how it is used (it may rely on the base's values).
    """
    if not isinstance(data, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="config must be a mapping")
    unknown = sorted(set(data) - KNOWN_KEYS)
    if unknown:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"unknown keys: {', '.join(unknown)}")
    if org and "orgs_dir" in data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="orgs_dir belongs in the main config, not in an organization's file")
    try:
        Config._from_dict(overlay(_read_file_data(DEFAULT_CONFIG_PATH)[0], data) if org else data)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    return data


def _write_file(path: Path, text: str) -> None:
    from cactus.canaries import keep_line

    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # A host canary line in the file stays (canaries.py): writing from a mapping drops comments.
        atomic_write(path, keep_line(path, text), 0o600)
    except OSError as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Cannot write {path}: {e}") from e


def _spec_to_dict(spec) -> dict[str, Any]:
    """Convert PolicySpec to dict."""
    return {
        "managed": spec.managed,
        "inline": str(spec.inline_file) if spec.inline_file else None,
    }


ORG_QUERY = Query(None, description="An organization's settings file instead of the main config")


@router.get(
    "",
    response_model=ConfigResponse,
    summary="Get a configuration file and what it amounts to",
    description="The effective configuration (for an organization: its file laid over the main config, plus "
                "defaults), the file's own mapping, and the defaults.",
)
def get_config(org: Optional[str] = ORG_QUERY) -> ConfigResponse:
    path = _target(org)
    file_data, exists = _read_file_data(path)
    try:
        # A new organization (no file yet) amounts to the main config.
        config = Config.load(org=org if exists else None)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"config file is invalid: {e}") from e

    return ConfigResponse(
        profiles=config.profiles,
        region=config.region,
        ask_access=config.ask_access,
        allowed_tools=config.allowed_tools,
        agent=config.agent,
        agents=list(config.agents),
        agents_set=config.agents_set,
        config_agents=list(config.config_agents),
        ide=config.ide,
        attach=config.attach,
        agent_cli=config.agent_cli,
        lock_installs=config.lock_installs,
        mcp_only=config.mcp_only,
        role_name=config.role_name,
        roles=dict(config.roles),
        ceiling=config.ceiling,
        destructive_guard=config.destructive_guard,
        profile_guards=config.profile_guards,
        destructive_tag=config.destructive_tag,
        editor=config.editor,
        extensions=config.extensions,
        tools=config.tools,
        dockerfile=config.dockerfile,
        cleanup=asdict(config.cleanup),
        default_profile=config.default_profile,
        debug_renewal_seconds=config.debug_renewal_seconds,
        policies={
            "default": _spec_to_dict(config.policies.default) if config.policies.default else None,
            "rules": [
                {"match": r.match, **_spec_to_dict(r.spec)}
                for r in config.policies.rules
            ],
        },
        analysis={
            "auto_minutes": config.analysis.auto_minutes,
            "level": config.analysis.level,
            "notify": config.analysis.notify,
            "monitor_minutes": config.analysis.monitor_minutes,
            "engine": config.analysis.engine,
            "engine_set": config.analysis.engine_preference is not None,
            "engine_preference": config.analysis.engine_preference,
            "profile": config.analysis.profile,
            "region": config.analysis.region,
        },
        escalation_guard={"level": config.escalation_guard.session_level},
        exfiltration_guard=config.exfiltration_guard,
        policy_validation={
            "validate": config.policy_validation.validate,
            "auto_fix": config.policy_validation.auto_fix,
            "check_access_not_granted": config.policy_validation.check_access_not_granted,
            "critical_actions": config.policy_validation.critical_actions,
        },
        logging_account={
            "profile": config.logging_account.profile,
            "region": config.logging_account.region,
            "athena": {
                "enabled": config.logging_account.athena.enabled,
                "database": config.logging_account.athena.database,
                "table": config.logging_account.athena.table,
                "workgroup": config.logging_account.athena.workgroup,
                "output_location": config.logging_account.athena.output_location,
                "organization_id": config.logging_account.athena.organization_id,
                "cloudtrail_bucket": config.logging_account.athena.cloudtrail_bucket,
                "cloudtrail_prefix": config.logging_account.athena.cloudtrail_prefix,
                "timeout_seconds": config.logging_account.athena.timeout_seconds,
            },
        },
        auth={"mode": config.auth.mode, "agent_profile": config.auth.agent_profile,
              "region": config.auth.region, "model": config.auth.model, "host_login": config.auth.host_login},
        git={
            "identity": config.git.identity,
            "name": config.git.name,
            "email": config.git.email,
            # The token files' and the key's path, never their content.
            "credentials": [{"host": c.host, "token_file": str(c.token_file) if c.token_file else None,
                             "username": c.username, "remotes": c.remotes, "from_host": c.from_host}
                            for c in config.git.credentials],
            "ssh_key": str(config.git.ssh_key) if config.git.ssh_key else None,
            "host_config": config.git.host_config,
            "clone": config.git.clone,
            "push_branches": config.git.push_branches,
        },
        egress={"mode": config.egress.mode, "allow": config.egress.allow, "deny": config.egress.deny,
                "undeny": config.egress.undeny, "packages": config.egress.packages, "analysis": config.egress.analysis,
                "upstream": config.egress.upstream,
                "upstream_credentials": str(config.egress.upstream_credentials) if config.egress.upstream_credentials else None,
                "exfiltration_guard": config.egress.exfiltration_guard},
        budget={"agent_tokens": config.budget.agent_tokens, "aws_usd": config.budget.aws_usd,
                "enforce": config.budget.enforce, "pricing_profile": config.budget.pricing_profile},
        canaries=asdict(config.canaries),
        remote=asdict(config.remote),
        models={agent: asdict(choice) for agent, choice in config.models.items()},
        # Whether `cactus setup channel` was run here: never the token or the seed.
        channel={**asdict(config.channel), **channel_status(config.channel.type)},
        resume=asdict(config.resume),
        read_only_folders=list(config.read_only_folders),
        assistant=config.assistant,
        assistant_model=config.assistant_model,
        assistant_code=config.assistant_code,
        update_check=config.update_check,
        org=org,
        active_org=read_active_org(),
        orgs_dir=str(config.orgs_dir),
        config_path=str(path),
        config_exists=exists,
        file_data=file_data,
        defaults=DEFAULTS,
    )


@router.put(
    "",
    response_model=ConfigResponse,
    summary="Write a configuration file from a mapping",
    description="Replaces the file (the main config, or an organization's with ?org=) with the given mapping, "
                "after validating it like the file is on load.",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid configuration"},
    },
)
def update_config(request: ConfigUpdateRequest, org: Optional[str] = ORG_QUERY) -> ConfigResponse:
    data = _validate_mapping(request.data, org)
    _write_file(_target(org), yaml.safe_dump(data, default_flow_style=False, sort_keys=False, allow_unicode=True))
    return get_config(org)


@router.get(
    "/file",
    response_model=ConfigFileResponse,
    summary="Get a configuration file as text",
)
def get_config_file(org: Optional[str] = ORG_QUERY) -> ConfigFileResponse:
    path = _target(org)
    content = ""
    exists = path.is_file() and not path.is_symlink()
    if exists:
        try:
            content = path.read_text(encoding="utf-8")
        except OSError as e:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Cannot read {path}: {e}") from e
    return ConfigFileResponse(path=str(path), exists=exists, content=content)


@router.put(
    "/file",
    response_model=ConfigFileResponse,
    summary="Write a configuration file as text",
    description="The YAML is parsed and validated before it is written; comments and layout are kept as typed. "
                "With ?org= it writes (or creates) that organization's file.",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid YAML or configuration"},
    },
)
def update_config_file(request: ConfigFileRequest, org: Optional[str] = ORG_QUERY) -> ConfigFileResponse:
    try:
        data = yaml.safe_load(request.content) or {}
    except yaml.YAMLError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"not valid YAML: {e}") from e
    _validate_mapping(data, org)
    _write_file(_target(org), request.content if request.content.endswith("\n") else request.content + "\n")
    return get_config_file(org)


@router.post(
    "/policy-files",
    response_model=PolicyFileResponse,
    summary="Save an inline policy typed in the UI",
    description="Validates the JSON policy document like an inline file is and writes it under ~/.cactus/policies, "
                "returning the path to pass as --policy-file.",
    responses={400: {"model": ErrorResponse, "description": "Not a valid policy document"}},
)
def save_policy_file(request: PolicyFileRequest) -> PolicyFileResponse:
    try:
        document = json.loads(request.content)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"not valid JSON: {e}") from e
    try:
        validate_inline_document(document, "policy")
    except PolicyError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    text = json.dumps(document, indent=2) + "\n"
    name = request.name or "inline-" + hashlib.sha256(text.encode()).hexdigest()[:8]
    path = POLICIES_DIR / f"{name}.json"
    try:
        POLICIES_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write(path, text, 0o600)
    except OSError as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Cannot write {path}: {e}") from e
    statements = document["Statement"]
    return PolicyFileResponse(path=str(path), statements=len(statements) if isinstance(statements, list) else 1)


@router.get(
    "/policy-files",
    response_model=list[SavedPolicy],
    summary="The policies saved from the UI",
    description="The valid policy documents under ~/.cactus/policies, by name, each with its size as a session "
                "layer; the session form lists them as custom session policies.",
)
def list_policy_files() -> list[SavedPolicy]:
    saved = []
    try:
        paths = sorted(POLICIES_DIR.glob("*.json"))
    except OSError:
        return []
    for path in paths:
        # Only plain files of a sane size: nothing else belongs there.
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024:
                continue
            document = load_inline_file(path)
        except (OSError, PolicyError):
            continue
        statements = document["Statement"]
        statements = statements if isinstance(statements, list) else [statements]
        saved.append(SavedPolicy(name=path.stem, path=str(path), statements=len(statements),
                                 chars=len(json.dumps(statements, separators=(",", ":")))))
    return saved


# --- organization settings --------------------------------------------------
#
# One YAML file per organization under `orgs_dir`, same schema as the main
# config, laid over it (config.overlay), so the settings a team shares stay in
# one place and each organization's file only says what differs. The files are
# read and written through the routes above with ?org=NAME; these routes list
# them, delete one, and select the one sessions use when none is named. The
# selection is kept in ~/.cactus/active-org, which `cactus start` and `cactus
# scan` read too, so the UI and the CLI never disagree about which applies.


def _orgs_dir() -> Path:
    try:
        return Config.load().orgs_dir
    except ValueError:
        return DEFAULT_ORGS_DIR


def _org_summary(name: str, orgs_dir: Path, active: Optional[str]) -> OrgSummary:
    path = org_config_path(name, orgs_dir)
    summary = OrgSummary(name=name, path=str(path), active=name == active)
    try:
        config = Config.load(org=name, orgs_dir=orgs_dir)
    except ValueError as e:
        return summary.model_copy(update={"valid": False, "error": str(e)})
    return summary.model_copy(update={
        "profiles": config.profiles,
        "analysis_auto": config.analysis.auto,
        "events_backend": "athena" if config.logging_account.athena_enabled else "cloudtrail",
        "logging_profile": config.logging_account.profile,
    })


@router.get(
    "/orgs",
    response_model=OrgListResponse,
    summary="List the organization settings files",
    description="One file per organization under orgs_dir, plus which one is currently selected.",
)
def get_orgs() -> OrgListResponse:
    orgs_dir = _orgs_dir()
    active = read_active_org()
    return OrgListResponse(
        orgs_dir=str(orgs_dir), active=active,
        orgs=[_org_summary(name, orgs_dir, active) for name in list_orgs(orgs_dir)],
    )


@router.put(
    "/orgs/active",
    response_model=OrgListResponse,
    summary="Select the organization to use by default",
    description="Remembers the choice in ~/.cactus/active-org; sessions started without --org use it.",
    responses={400: {"model": ErrorResponse, "description": "Unknown organization"}},
)
def select_org(request: OrgSelectRequest) -> OrgListResponse:
    orgs_dir = _orgs_dir()
    if request.name is not None and request.name not in list_orgs(orgs_dir):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"no organization settings file {request.name!r} in {orgs_dir}")
    try:
        write_active_org(request.name)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    except OSError as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail=f"Cannot remember the selection: {e}") from e
    return get_orgs()


@router.delete(
    "/orgs/{name}",
    response_model=OrgListResponse,
    summary="Delete an organization's settings file",
    responses={400: {"model": ErrorResponse, "description": "Not a valid organization name"}},
)
def delete_org(name: str) -> OrgListResponse:
    path = _checked_org_path(name)
    try:
        path.unlink(missing_ok=True)
    except OSError as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Cannot delete {path}: {e}") from e
    if read_active_org() == name:  # do not leave the UI pointing at a file that is gone
        try:
            write_active_org(None)
        except OSError:
            pass
    return get_orgs()


def _checked_org_path(name: str) -> Path:
    """The file for `name`, with the name checked before it becomes a path."""
    try:
        return org_config_path(name, _orgs_dir())
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


@router.get(
    "/profiles",
    response_model=list[dict[str, Any]],
    summary="List available AWS profiles",
    description="Returns profiles from ~/.aws/config and ~/.aws/credentials.",
)
def list_profiles() -> list[dict[str, Any]]:
    """List available AWS profiles with basic info."""
    try:
        profiles = list(boto3.session.Session().available_profiles)
    except BotoCoreError:
        profiles = []

    result = []
    for name in sorted(profiles):
        info = {"name": name}

        # The profile's region, else its SSO sign-in's: the one a session uses when none is chosen.
        try:
            session = boto3.Session(profile_name=name)
            info["region"] = session.region_name or sso_region(name, session._session.full_config)
        except BotoCoreError:
            pass

        result.append(info)

    return result


@router.get(
    "/layout",
    response_model=dict[str, str],
    summary="Get directory layout",
    description="Returns paths used by cactus.",
)
def get_layout() -> dict[str, str]:
    layout = Layout()
    return {
        "base": str(layout.base),
        "sessions": str(layout.sessions),
        "workspaces": str(layout.workspaces),
        "config_file": str(DEFAULT_CONFIG_PATH),
    }
