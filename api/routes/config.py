"""Configuration API routes."""

from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, HTTPException, status

import boto3
from botocore.exceptions import BotoCoreError

from claude_session.config import (
    Config,
    DEFAULT_CONFIG_PATH,
    Layout,
    KNOWN_KEYS,
)

from ..models import ConfigResponse, ConfigUpdateRequest, ErrorResponse


router = APIRouter(prefix="/config", tags=["config"])


@router.get(
    "",
    response_model=ConfigResponse,
    summary="Get current configuration",
)
async def get_config() -> ConfigResponse:
    config = Config.load()
    
    return ConfigResponse(
        profiles=config.profiles,
        role_name=config.role_name,
        roles=config.roles,
        region=config.region,
        ask_access=config.ask_access,
        policies={
            "default": _spec_to_dict(config.policies.default) if config.policies.default else None,
            "rules": [
                {"match": r.match, **_spec_to_dict(r.spec)}
                for r in config.policies.rules
            ],
        },
        analysis={
            "image": config.analysis.image,
            "auto": config.analysis.auto,
            "delay_minutes": config.analysis.delay_minutes,
            "level": config.analysis.level,
        },
        escalation_guard={
            "level": config.escalation_guard.level,
            "inline": config.escalation_guard.inline,
        },
        config_path=str(DEFAULT_CONFIG_PATH) if DEFAULT_CONFIG_PATH.exists() else None,
    )


def _spec_to_dict(spec) -> dict[str, Any]:
    """Convert PolicySpec to dict."""
    return {
        "managed": spec.managed,
        "inline": str(spec.inline_file) if spec.inline_file else None,
    }


@router.put(
    "",
    response_model=ConfigResponse,
    summary="Update configuration",
    description="Updates the config file. Only provided fields are changed.",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid configuration"},
    },
)
async def update_config(request: ConfigUpdateRequest) -> ConfigResponse:
    # Load existing config file if it exists
    config_path = DEFAULT_CONFIG_PATH
    existing_data: dict[str, Any] = {}
    
    if config_path.exists():
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                existing_data = yaml.safe_load(f) or {}
        except (OSError, yaml.YAMLError) as e:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Cannot read config file: {e}",
            )
    
    # Update with provided fields
    if request.profiles is not None:
        existing_data["profiles"] = request.profiles
    if request.role_name is not None:
        existing_data["role_name"] = request.role_name
    if request.roles is not None:
        existing_data["roles"] = request.roles
    if request.region is not None:
        existing_data["region"] = request.region
    if request.ask_access is not None:
        existing_data["ask_access"] = request.ask_access
    if request.policies is not None:
        existing_data["policies"] = request.policies
    if request.analysis is not None:
        existing_data["analysis"] = request.analysis
    if request.escalation_guard is not None:
        existing_data["escalation_guard"] = request.escalation_guard
    
    # Validate by trying to load
    try:
        Config._from_dict(existing_data)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    
    # Write config file
    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(config_path, "w", encoding="utf-8") as f:
            yaml.safe_dump(existing_data, f, default_flow_style=False, sort_keys=False)
    except OSError as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Cannot write config file: {e}",
        )
    
    return await get_config()


@router.get(
    "/profiles",
    response_model=list[dict[str, Any]],
    summary="List available AWS profiles",
    description="Returns profiles from ~/.aws/config and ~/.aws/credentials.",
)
async def list_profiles() -> list[dict[str, Any]]:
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
    description="Returns paths used by claude-session.",
)
async def get_layout() -> dict[str, str]:
    layout = Layout()
    return {
        "base": str(layout.base),
        "sessions": str(layout.sessions),
        "workspaces": str(layout.workspaces),
        "config_file": str(DEFAULT_CONFIG_PATH),
    }
