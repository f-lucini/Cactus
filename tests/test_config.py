"""Configuration loading, precedence and the host directory layout."""

import os

import pytest

from claude_session.config import DEFAULT_ROLE_NAME, DEFAULT_SOURCE_PROFILE, Config, Layout

from .conftest import requires_posix


class TestDefaults:
    def test_values(self):
        config = Config()
        assert config.source_profile == DEFAULT_SOURCE_PROFILE
        assert config.role_name == DEFAULT_ROLE_NAME
        assert config.region is None
        assert config.debug_renewal_seconds is None

    def test_missing_default_file_is_fine(self, tmp_path, monkeypatch):
        monkeypatch.setattr("claude_session.config.DEFAULT_CONFIG_PATH", tmp_path / "none.yaml")
        assert Config.load().source_profile == DEFAULT_SOURCE_PROFILE

    def test_missing_explicit_file_is_an_error(self, tmp_path):
        with pytest.raises(ValueError, match="cannot read config file"):
            Config.load(config_path=tmp_path / "none.yaml")


class TestFile:
    def test_all_keys(self, tmp_path):
        f = tmp_path / "c.yaml"
        f.write_text("source_profile: p\nrole_name: R\nregion: eu-west-1\ndebug_renewal_seconds: 60\n")
        config = Config.load(config_path=f)
        assert (config.source_profile, config.role_name, config.region, config.debug_renewal_seconds) == (
            "p", "R", "eu-west-1", 60,
        )

    def test_partial_and_empty(self, tmp_path):
        f = tmp_path / "c.yaml"
        f.write_text("role_name: CustomRole\n")
        config = Config.load(config_path=f)
        assert config.source_profile == DEFAULT_SOURCE_PROFILE
        assert config.role_name == "CustomRole"

        f.write_text("")
        assert Config.load(config_path=f).role_name == DEFAULT_ROLE_NAME

    def test_unknown_keys_warn_on_stderr(self, tmp_path, capsys):
        f = tmp_path / "c.yaml"
        f.write_text("source_profile: p\nprofiles: [a, b]\nnope: 1\n")
        Config.load(config_path=f)
        assert "ignoring unknown config keys: nope, profiles" in capsys.readouterr().err

    def test_not_a_mapping(self, tmp_path):
        f = tmp_path / "c.yaml"
        f.write_text("- a\n- b\n")
        with pytest.raises(ValueError, match="YAML mapping"):
            Config.load(config_path=f)

    def test_invalid_yaml(self, tmp_path):
        f = tmp_path / "c.yaml"
        f.write_text("source_profile: [unclosed\n")
        with pytest.raises(ValueError, match="not valid YAML"):
            Config.load(config_path=f)


class TestValidation:
    @pytest.mark.parametrize("profile", [123, "", "../../etc/passwd", "/etc/shadow", "a\nb", "a b"])
    def test_rejects_unsafe_source_profile(self, profile):
        """Profile names become filenames and config sections - keep them plain."""
        with pytest.raises(ValueError, match="source_profile must be"):
            Config._from_dict({"source_profile": profile})

    @pytest.mark.parametrize("role", ["Role/../../Admin", ["list"], ""])
    def test_rejects_unsafe_role_name(self, role):
        """Role names end up inside an ARN."""
        with pytest.raises(ValueError, match="role_name must be"):
            Config._from_dict({"role_name": role})

    @pytest.mark.parametrize("region", ["", "EU-WEST-1", "eu west", 1])
    def test_rejects_bad_region(self, region):
        with pytest.raises(ValueError, match="region must be"):
            Config._from_dict({"region": region})

    def test_null_region(self):
        assert Config._from_dict({"region": None}).region is None

    @pytest.mark.parametrize("value", [-1, 0, "60", True, 1.5])
    def test_rejects_bad_debug_renewal_seconds(self, value):
        with pytest.raises(ValueError, match="debug_renewal_seconds"):
            Config._from_dict({"debug_renewal_seconds": value})


class TestPrecedence:
    def test_cli_over_file_over_default(self, tmp_path):
        f = tmp_path / "c.yaml"
        f.write_text("source_profile: file-profile\nrole_name: FileRole\nregion: us-east-1\n")
        config = Config.load(
            config_path=f,
            cli_overrides={"source_profile": "cli-profile", "role_name": None, "region": None},
        )
        assert config.source_profile == "cli-profile"  # CLI
        assert config.role_name == "FileRole"  # file
        assert config.region == "us-east-1"  # file

    def test_cli_values_are_validated_too(self, tmp_path):
        f = tmp_path / "c.yaml"
        f.write_text("")
        with pytest.raises(ValueError):
            Config.load(config_path=f, cli_overrides={"source_profile": "../x"})


class TestLayout:
    def test_paths(self, tmp_path):
        layout = Layout(tmp_path)
        assert layout.sessions == tmp_path / "sessions"
        assert layout.claude_auth == tmp_path / "claude-auth"
        assert layout.session_dir("claude-1") == tmp_path / "sessions" / "claude-1"
        assert layout.aws_dir("claude-1") == tmp_path / "sessions" / "claude-1" / "aws"
        assert layout.claude_data_dir("h") == tmp_path / "workspaces" / "h" / "claude-data"
        assert layout.active_file("h") == tmp_path / "workspaces" / "h" / "active.json"

    def test_default_is_under_home(self, tmp_path, monkeypatch):
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        assert Layout().base == tmp_path / ".claude-session"

    def test_ensure_creates_base_workspace_and_session_dirs(self, tmp_path):
        layout = Layout(tmp_path / "base").ensure("h", "claude-1")
        for d in (layout.sessions, layout.claude_auth, layout.claude_data_dir("h"), layout.aws_dir("claude-1")):
            assert d.is_dir()
        assert layout.ensure("h", "claude-1") is layout  # idempotent

    @requires_posix
    def test_directories_are_owner_only(self, tmp_path):
        """Credentials and login tokens live here - no group or world access."""
        layout = Layout(tmp_path / "base").ensure("h", "claude-1")
        for d in (layout.base, layout.claude_auth, layout.aws_dir("claude-1"), layout.claude_data_dir("h")):
            assert os.stat(d).st_mode & 0o777 == 0o700, d
