"""
Configuration API routes: the effective config, the config file (as a mapping
or as text), host profiles, and inline policies pasted in the UI.
"""

import hashlib
import json
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, HTTPException, status

import boto3
from botocore.exceptions import BotoCoreError

from cactus.config import (
    ANALYSIS_LEVELS,
    BASE_DIR_NAME,
    BUILTIN_EXTENSIONS,
    BUILTIN_TOOLS,
    DEFAULT_ANALYSIS_AUTO,
    DEFAULT_ANALYSIS_DELAY_MINUTES,
    DEFAULT_ANALYSIS_LEVEL,
    DEFAULT_ANALYZER_IMAGE,
    DEFAULT_CONFIG_PATH,
    DEFAULT_ROLE_NAME,
    DEFAULT_SESSION_ESCALATION,
    DEFAULT_SESSION_POLICY_ARN,
    DEFAULT_SOURCE_PROFILE,
    DEFAULT_TOKEN_FILE,
    ESCALATION_LEVELS,
    KNOWN_KEYS,
    LEGACY_KEYS,
    SESSION_ESCALATION_LEVELS,
    Config,
    Layout,
)
from cactus.credentials import atomic_write
from cactus.escalation import LEVEL_BUDGETS, level_costs
from cactus.policies import INLINE_POLICY_MAX_CHARS, PolicyError, validate_inline_document

from ..models import (
    ConfigFileRequest,
    ConfigFileResponse,
    ConfigResponse,
    ConfigUpdateRequest,
    ErrorResponse,
    PolicyFileRequest,
    PolicyFileResponse,
)


router = APIRouter(prefix="/config", tags=["config"])

# Where the UI saves policies typed into it, next to the config.
POLICIES_DIR = Path.home() / BASE_DIR_NAME / "policies"

# Managed policies the session form offers by name (what the CLI's short forms
# resolve to). Not a dictionary the tool relies on: any name or ARN still works.
COMMON_POLICIES: list[dict[str, str]] = [
    {"value": "ReadOnlyAccess", "label": "ReadOnlyAccess", "group": "Read-only"},
    {"value": "job-function/ViewOnlyAccess", "label": "ViewOnlyAccess (job function)", "group": "Read-only"},
    {"value": "SecurityAudit", "label": "SecurityAudit", "group": "Read-only"},
    {"value": "AmazonS3ReadOnlyAccess", "label": "AmazonS3ReadOnlyAccess", "group": "Read-only"},
    {"value": "AmazonEC2ReadOnlyAccess", "label": "AmazonEC2ReadOnlyAccess", "group": "Read-only"},
    {"value": "AWSLambda_ReadOnlyAccess", "label": "AWSLambda_ReadOnlyAccess", "group": "Read-only"},
    {"value": "CloudWatchReadOnlyAccess", "label": "CloudWatchReadOnlyAccess", "group": "Read-only"},
    {"value": "IAMReadOnlyAccess", "label": "IAMReadOnlyAccess", "group": "Read-only"},
    {"value": "PowerUserAccess", "label": "PowerUserAccess", "group": "Development"},
    {"value": "AWSLambda_FullAccess", "label": "AWSLambda_FullAccess", "group": "Development"},
    {"value": "AmazonS3FullAccess", "label": "AmazonS3FullAccess", "group": "Development"},
    {"value": "AmazonDynamoDBFullAccess", "label": "AmazonDynamoDBFullAccess", "group": "Development"},
    {"value": "AmazonEC2FullAccess", "label": "AmazonEC2FullAccess", "group": "Development"},
    {"value": "AWSCloudFormationFullAccess", "label": "AWSCloudFormationFullAccess", "group": "Development"},
    {"value": "AmazonAPIGatewayAdministrator", "label": "AmazonAPIGatewayAdministrator", "group": "Development"},
    {"value": "AdministratorAccess", "label": "AdministratorAccess", "group": "Admin"},
]

DEFAULTS: dict[str, Any] = {
    "profiles": [DEFAULT_SOURCE_PROFILE],
    "role_name": DEFAULT_ROLE_NAME,
    "region": None,
    "ask_access": True,
    "claude_cli": False,
    "forward_host_sockets": False,
    "editor": None,
    "extensions": [],
    "tools": [],
    "builtin_extensions": list(BUILTIN_EXTENSIONS),
    "builtin_tools": list(BUILTIN_TOOLS),
    "policies": {"default": {"managed": [DEFAULT_SESSION_POLICY_ARN], "inline": None}, "rules": []},
    "analysis": {
        "image": DEFAULT_ANALYZER_IMAGE,
        "token_file": str(DEFAULT_TOKEN_FILE),
        "auto": DEFAULT_ANALYSIS_AUTO,
        "delay_minutes": DEFAULT_ANALYSIS_DELAY_MINUTES,
        "level": DEFAULT_ANALYSIS_LEVEL,
    },
    "escalation_guard": {"level": DEFAULT_SESSION_ESCALATION},
    "analysis_levels": list(ANALYSIS_LEVELS),
    # What a session policy can carry, and what each level costs of the 2048
    # inline characters; the deployed role's own level is the CloudFormation
    # parameter EscalationGuardLevel, not a config setting.
    "escalation_levels": list(SESSION_ESCALATION_LEVELS),
    "escalation_costs": level_costs(),
    "escalation_budgets": dict(LEVEL_BUDGETS),
    "inline_policy_max_chars": INLINE_POLICY_MAX_CHARS,
    "role_escalation_levels": list(ESCALATION_LEVELS),
    "common_policies": COMMON_POLICIES,
    "known_keys": sorted(KNOWN_KEYS),
}


def _read_file_data() -> tuple[dict[str, Any], bool]:
    """The file's mapping and whether the file exists (an unreadable file is a 500)."""
    if not DEFAULT_CONFIG_PATH.exists():
        return {}, False
    try:
        with open(DEFAULT_CONFIG_PATH, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError) as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Cannot read config file: {e}")
    if not isinstance(data, dict):
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="config file must be a YAML mapping")
    return data, True


def _validate_mapping(data: Any) -> dict[str, Any]:
    """The same checks Config.load applies to the file, as a 400 instead of a warning + ValueError."""
    if not isinstance(data, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="config must be a mapping")
    legacy = sorted(set(data) & set(LEGACY_KEYS))
    if legacy:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="obsolete keys: " + ", ".join(f"{k} (use {LEGACY_KEYS[k]})" for k in legacy),
        )
    unknown = sorted(set(data) - KNOWN_KEYS)
    if unknown:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"unknown keys: {', '.join(unknown)}")
    try:
        Config._from_dict(data)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    return data


def _write_file(text: str) -> None:
    try:
        DEFAULT_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write(DEFAULT_CONFIG_PATH, text, 0o600)
    except OSError as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Cannot write config file: {e}")


def _spec_to_dict(spec) -> dict[str, Any]:
    """Convert PolicySpec to dict."""
    return {
        "managed": spec.managed,
        "inline": str(spec.inline_file) if spec.inline_file else None,
    }


@router.get(
    "",
    response_model=ConfigResponse,
    summary="Get current configuration",
    description="The effective configuration (file plus defaults), the file's own mapping, and the defaults.",
)
def get_config() -> ConfigResponse:
    file_data, exists = _read_file_data()
    try:
        config = Config.load()
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"config file is invalid: {e}")

    return ConfigResponse(
        profiles=config.profiles,
        role_name=config.role_name,
        roles=config.roles,
        region=config.region,
        ask_access=config.ask_access,
        claude_cli=config.claude_cli,
        forward_host_sockets=config.forward_host_sockets,
        editor=config.editor,
        extensions=config.extensions,
        tools=config.tools,
        debug_renewal_seconds=config.debug_renewal_seconds,
        policies={
            "default": _spec_to_dict(config.policies.default) if config.policies.default else None,
            "rules": [
                {"match": r.match, **_spec_to_dict(r.spec)}
                for r in config.policies.rules
            ],
        },
        analysis={
            "image": config.analysis.image,
            "token_file": str(config.analysis.token_file),
            "auto": config.analysis.auto,
            "delay_minutes": config.analysis.delay_minutes,
            "level": config.analysis.level,
        },
        escalation_guard={"level": config.escalation_guard.session_level},
        config_path=str(DEFAULT_CONFIG_PATH),
        config_exists=exists,
        file_data=file_data,
        defaults=DEFAULTS,
    )


@router.put(
    "",
    response_model=ConfigResponse,
    summary="Write the configuration file",
    description="Replaces the config file with the given mapping, after validating it like the file is on load.",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid configuration"},
    },
)
def update_config(request: ConfigUpdateRequest) -> ConfigResponse:
    data = _validate_mapping(request.data)
    _write_file(yaml.safe_dump(data, default_flow_style=False, sort_keys=False, allow_unicode=True))
    return get_config()


@router.get(
    "/file",
    response_model=ConfigFileResponse,
    summary="Get the configuration file as text",
)
def get_config_file() -> ConfigFileResponse:
    content = ""
    exists = DEFAULT_CONFIG_PATH.exists()
    if exists:
        try:
            content = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
        except OSError as e:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Cannot read config file: {e}")
    return ConfigFileResponse(path=str(DEFAULT_CONFIG_PATH), exists=exists, content=content)


@router.put(
    "/file",
    response_model=ConfigFileResponse,
    summary="Write the configuration file as text",
    description="The YAML is parsed and validated before it is written; comments and layout are kept as typed.",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid YAML or configuration"},
    },
)
def update_config_file(request: ConfigFileRequest) -> ConfigFileResponse:
    try:
        data = yaml.safe_load(request.content) or {}
    except yaml.YAMLError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"not valid YAML: {e}")
    _validate_mapping(data)
    _write_file(request.content if request.content.endswith("\n") else request.content + "\n")
    return get_config_file()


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
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"not valid JSON: {e}")
    try:
        validate_inline_document(document, "policy")
    except PolicyError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    text = json.dumps(document, indent=2) + "\n"
    name = request.name or "inline-" + hashlib.sha256(text.encode()).hexdigest()[:8]
    path = POLICIES_DIR / f"{name}.json"
    try:
        POLICIES_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write(path, text, 0o600)
    except OSError as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Cannot write {path}: {e}")
    statements = document["Statement"]
    return PolicyFileResponse(path=str(path), statements=len(statements) if isinstance(statements, list) else 1)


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

        # Try to get region from profile
        try:
            session = boto3.Session(profile_name=name)
            info["region"] = session.region_name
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
