"""Configuration loading with precedence: CLI flag > config file > built-in default."""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml


DEFAULT_CONFIG_PATH = Path.home() / ".claude-session" / "claude-session.yaml"
DEFAULT_ROLE_NAME = "ClaudeCodeSession"
DEFAULT_SOURCE_PROFILE = "default"

# The profile name becomes a filename and an AWS config section; the role name
# becomes part of an ARN. Both are rejected unless they are plain identifiers, so
# neither can escape its directory nor inject extra config lines.
PROFILE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")
ROLE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9+=,.@_-]{0,63}$")
REGION_PATTERN = re.compile(r"^[a-z0-9-]{1,32}$")


@dataclass
class Config:
    """Configuration for a claude-session."""
    
    source_profile: str = DEFAULT_SOURCE_PROFILE
    role_name: str = DEFAULT_ROLE_NAME
    region: Optional[str] = None
    
    # Debug settings
    debug_renewal_seconds: Optional[int] = None  # Override renewal interval for testing
    
    @classmethod
    def load(
        cls,
        config_path: Optional[Path] = None,
        cli_overrides: Optional[dict[str, Any]] = None,
    ) -> "Config":
        """
        Load configuration with precedence: CLI flag > config file > built-in default.
        
        Args:
            config_path: Path to config file. If None, uses DEFAULT_CONFIG_PATH.
            cli_overrides: CLI-provided values that override config file.
            
        Returns:
            Loaded Config instance.
            
        Raises:
            ValueError: If config file has invalid values.
            yaml.YAMLError: If config file is not valid YAML.
        """
        config_path = config_path or DEFAULT_CONFIG_PATH
        cli_overrides = cli_overrides or {}
        
        # Start with defaults
        config_data: dict[str, Any] = {}
        
        # Load from file if it exists
        if config_path.exists():
            file_data = cls._load_file(config_path)
            config_data.update(file_data)
        
        # Apply CLI overrides (only non-None values)
        for key, value in cli_overrides.items():
            if value is not None:
                config_data[key] = value
        
        return cls._from_dict(config_data)
    
    @classmethod
    def _load_file(cls, path: Path) -> dict[str, Any]:
        """Load and validate config file."""
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        
        if not isinstance(data, dict):
            raise ValueError(f"Config file must be a YAML mapping, got {type(data).__name__}")
        
        # Warn about unknown keys
        known_keys = {
            "source_profile", "role_name", "region",
            "debug_renewal_seconds",
            # Future keys from Improve/Optional groups
            "profiles", "policies", "escalation_guard", "analysis",
            "sandbox_context", "permission_requests",
        }
        unknown_keys = set(data.keys()) - known_keys
        if unknown_keys:
            import warnings
            warnings.warn(f"Unknown config keys: {', '.join(sorted(unknown_keys))}")
        
        return data
    
    @classmethod
    def _from_dict(cls, data: dict[str, Any]) -> "Config":
        """Create Config from dictionary, validating values."""
        config = cls()
        
        if "source_profile" in data:
            value = data["source_profile"]
            if not isinstance(value, str) or not PROFILE_PATTERN.match(value):
                raise ValueError(
                    "source_profile must be 1-64 characters of letters, digits, "
                    "'.', '_', '@' or '-'"
                )
            config.source_profile = value

        if "role_name" in data:
            value = data["role_name"]
            if not isinstance(value, str) or not ROLE_NAME_PATTERN.match(value):
                raise ValueError(
                    "role_name must be 1-64 characters valid in an IAM role name"
                )
            config.role_name = value

        if "region" in data:
            value = data["region"]
            if value is not None and (not isinstance(value, str) or not REGION_PATTERN.match(value)):
                raise ValueError("region must be null or an AWS region name")
            config.region = value
        
        if "debug_renewal_seconds" in data:
            value = data["debug_renewal_seconds"]
            if value is not None:
                if not isinstance(value, int) or value < 1:
                    raise ValueError("debug_renewal_seconds must be a positive integer")
                config.debug_renewal_seconds = value
        
        return config


def ensure_directories() -> dict[str, Path]:
    """
    Ensure required directories exist and return their paths.
    
    Returns:
        Dictionary with paths: base, active, active_aws, sessions, claude_auth,
        workspaces.
    """
    from .setup import ensure_claude_session_dirs
    return ensure_claude_session_dirs()
