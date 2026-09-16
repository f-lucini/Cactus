"""Tests for configuration loading and precedence."""

import tempfile
from pathlib import Path

import pytest

from claude_session.config import (
    Config,
    DEFAULT_ROLE_NAME,
    DEFAULT_SOURCE_PROFILE,
    ensure_directories,
)


class TestConfigDefaults:
    """Test default configuration values."""

    def test_default_values(self):
        """Config should have sensible defaults."""
        config = Config()
        assert config.source_profile == DEFAULT_SOURCE_PROFILE
        assert config.role_name == DEFAULT_ROLE_NAME
        assert config.region is None
        assert config.debug_renewal_seconds is None

    def test_load_without_file(self, tmp_path):
        """Loading with no file should use defaults."""
        nonexistent = tmp_path / "nonexistent.yaml"
        config = Config.load(config_path=nonexistent)
        assert config.source_profile == DEFAULT_SOURCE_PROFILE
        assert config.role_name == DEFAULT_ROLE_NAME


class TestConfigFileLoading:
    """Test loading configuration from YAML files."""

    def test_load_valid_file(self, tmp_path):
        """Should load values from a valid YAML file."""
        config_file = tmp_path / "config.yaml"
        config_file.write_text("""
source_profile: my-profile
role_name: MyRole
region: eu-west-1
""")
        config = Config.load(config_path=config_file)
        assert config.source_profile == "my-profile"
        assert config.role_name == "MyRole"
        assert config.region == "eu-west-1"

    def test_load_partial_file(self, tmp_path):
        """Should use defaults for missing values."""
        config_file = tmp_path / "config.yaml"
        config_file.write_text("""
role_name: CustomRole
""")
        config = Config.load(config_path=config_file)
        assert config.source_profile == DEFAULT_SOURCE_PROFILE
        assert config.role_name == "CustomRole"

    def test_load_empty_file(self, tmp_path):
        """Empty file should use all defaults."""
        config_file = tmp_path / "config.yaml"
        config_file.write_text("")
        config = Config.load(config_path=config_file)
        assert config.source_profile == DEFAULT_SOURCE_PROFILE
        assert config.role_name == DEFAULT_ROLE_NAME

    def test_warn_unknown_keys(self, tmp_path):
        """Should warn about unknown configuration keys."""
        config_file = tmp_path / "config.yaml"
        config_file.write_text("""
source_profile: my-profile
unknown_key: value
another_unknown: 123
""")
        with pytest.warns(UserWarning, match="Unknown config keys"):
            Config.load(config_path=config_file)

    def test_invalid_source_profile_type(self, tmp_path):
        """Should reject non-string source_profile."""
        config_file = tmp_path / "config.yaml"
        config_file.write_text("""
source_profile: 123
""")
        with pytest.raises(ValueError, match="source_profile must be"):
            Config.load(config_path=config_file)

    def test_invalid_empty_source_profile(self, tmp_path):
        """Should reject empty source_profile."""
        config_file = tmp_path / "config.yaml"
        config_file.write_text("""
source_profile: ""
""")
        with pytest.raises(ValueError, match="source_profile must be"):
            Config.load(config_path=config_file)

    @pytest.mark.parametrize("profile", ["../../etc/passwd", "/etc/shadow", "a\nb", "a b"])
    def test_rejects_unsafe_source_profile(self, tmp_path, profile):
        """Profile names become filenames and config sections - keep them plain."""
        with pytest.raises(ValueError, match="source_profile must be"):
            Config.load(
                config_path=tmp_path / "nonexistent.yaml",
                cli_overrides={"source_profile": profile},
            )

    def test_rejects_unsafe_role_name(self, tmp_path):
        """Role names end up inside an ARN."""
        with pytest.raises(ValueError, match="role_name must be"):
            Config.load(
                config_path=tmp_path / "nonexistent.yaml",
                cli_overrides={"role_name": "Role/../../Admin"},
            )

    def test_invalid_role_name_type(self, tmp_path):
        """Should reject non-string role_name."""
        config_file = tmp_path / "config.yaml"
        config_file.write_text("""
role_name: ["list", "value"]
""")
        with pytest.raises(ValueError, match="role_name must be"):
            Config.load(config_path=config_file)

    def test_invalid_region(self, tmp_path):
        """Should reject invalid region values."""
        config_file = tmp_path / "config.yaml"
        config_file.write_text("""
region: ""
""")
        with pytest.raises(ValueError, match="region must be"):
            Config.load(config_path=config_file)

    def test_null_region_is_valid(self, tmp_path):
        """Null region should be accepted."""
        config_file = tmp_path / "config.yaml"
        config_file.write_text("""
region: null
""")
        config = Config.load(config_path=config_file)
        assert config.region is None

    def test_debug_renewal_seconds(self, tmp_path):
        """Should accept valid debug_renewal_seconds."""
        config_file = tmp_path / "config.yaml"
        config_file.write_text("""
debug_renewal_seconds: 60
""")
        config = Config.load(config_path=config_file)
        assert config.debug_renewal_seconds == 60

    def test_invalid_debug_renewal_seconds(self, tmp_path):
        """Should reject invalid debug_renewal_seconds."""
        config_file = tmp_path / "config.yaml"
        config_file.write_text("""
debug_renewal_seconds: -1
""")
        with pytest.raises(ValueError, match="debug_renewal_seconds must be a positive integer"):
            Config.load(config_path=config_file)


class TestConfigPrecedence:
    """Test CLI flag > config file > default precedence."""

    def test_cli_overrides_file(self, tmp_path):
        """CLI values should override file values."""
        config_file = tmp_path / "config.yaml"
        config_file.write_text("""
source_profile: file-profile
role_name: FileRole
region: us-east-1
""")
        config = Config.load(
            config_path=config_file,
            cli_overrides={
                "source_profile": "cli-profile",
                "role_name": "CLIRole",
            },
        )
        assert config.source_profile == "cli-profile"
        assert config.role_name == "CLIRole"
        assert config.region == "us-east-1"  # From file (not overridden)

    def test_cli_overrides_default(self, tmp_path):
        """CLI values should override defaults when no file exists."""
        nonexistent = tmp_path / "nonexistent.yaml"
        config = Config.load(
            config_path=nonexistent,
            cli_overrides={"source_profile": "cli-profile"},
        )
        assert config.source_profile == "cli-profile"
        assert config.role_name == DEFAULT_ROLE_NAME

    def test_none_cli_values_ignored(self, tmp_path):
        """None CLI values should not override file values."""
        config_file = tmp_path / "config.yaml"
        config_file.write_text("""
source_profile: file-profile
""")
        config = Config.load(
            config_path=config_file,
            cli_overrides={"source_profile": None, "role_name": None},
        )
        assert config.source_profile == "file-profile"
        assert config.role_name == DEFAULT_ROLE_NAME


class TestEnsureDirectories:
    """Test directory creation via ensure_directories wrapper."""

    def test_creates_directories(self, tmp_path, monkeypatch):
        """Should create all required directories."""
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        
        dirs = ensure_directories()
        
        assert dirs["base"].exists()
        assert dirs["active"].exists()
        assert dirs["active_aws"].exists()
        assert dirs["sessions"].exists()
        assert dirs["claude_auth"].exists()

    def test_returns_correct_paths(self, tmp_path, monkeypatch):
        """Should return correct path structure."""
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        
        dirs = ensure_directories()
        
        assert dirs["base"] == tmp_path / ".claude-session"
        assert dirs["active"] == tmp_path / ".claude-session" / "active"
        assert dirs["active_aws"] == tmp_path / ".claude-session" / "active" / "aws"
        assert dirs["sessions"] == tmp_path / ".claude-session" / "sessions"
        assert dirs["claude_auth"] == tmp_path / ".claude-session" / "claude-auth"
