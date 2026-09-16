"""Configuration loading, precedence and the host directory layout."""

import os
from pathlib import Path

import pytest

from claude_session.config import (
    DEFAULT_ANALYZER_IMAGE,
    DEFAULT_ROLE_NAME,
    DEFAULT_SESSION_POLICY_ARN,
    DEFAULT_SOURCE_PROFILE,
    Config,
    Layout,
    PolicySpec,
    parse_policy_spec,
)

from .conftest import requires_posix


class TestDefaults:
    def test_values(self):
        config = Config()
        assert config.profiles == [DEFAULT_SOURCE_PROFILE]
        assert config.source_profile == DEFAULT_SOURCE_PROFILE
        assert config.role_name == DEFAULT_ROLE_NAME
        assert config.region is None
        assert config.debug_renewal_seconds is None
        assert config.policies.default == PolicySpec(managed=[DEFAULT_SESSION_POLICY_ARN])
        assert config.policies.rules == []
        assert config.policy_override is None
        assert config.analysis.image == DEFAULT_ANALYZER_IMAGE
        assert config.analysis.token_file.name == "analyzer-token"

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
        f.write_text("source_profile: p\nnope: 1\nescalation_guard: high\n")
        Config.load(config_path=f)
        assert "ignoring unknown config keys: escalation_guard, nope" in capsys.readouterr().err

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


class TestProfiles:
    def test_profiles_wins_over_source_profile(self):
        config = Config._from_dict({"source_profile": "old", "profiles": ["dev-*", "prod-a"]})
        assert config.profiles == ["dev-*", "prod-a"]
        assert config.source_profile == "dev-*"

    def test_single_string_and_duplicates(self):
        assert Config._from_dict({"profiles": "one"}).profiles == ["one"]
        assert Config._from_dict({"profiles": ["a", "b", "a"]}).profiles == ["a", "b"]

    @pytest.mark.parametrize("value", [[], "", ["../x"], ["a b"], [1], "a\nb"])
    def test_rejects_bad_profiles(self, value):
        with pytest.raises(ValueError, match="profiles"):
            Config._from_dict({"profiles": value})


class TestPolicies:
    def test_full_section(self, tmp_path):
        config = Config._from_dict({
            "policies": {
                "default": {"managed": ["ReadOnlyAccess"]},
                "rules": [
                    {"match": "prod-*", "managed": ["job-function/ViewOnlyAccess"]},
                    {"match": ["dev-*", "sandbox"], "managed": ["ReadOnlyAccess", "AWSLambda_FullAccess"], "inline": "~/p.json"},
                    {"match": "inline-only", "inline": str(tmp_path / "x.json")},
                ],
            }
        })
        assert config.policies.default == PolicySpec(managed=["ReadOnlyAccess"])
        rules = config.policies.rules
        assert rules[0].match == ["prod-*"]
        assert rules[0].spec == PolicySpec(managed=["job-function/ViewOnlyAccess"])
        assert rules[1].match == ["dev-*", "sandbox"]
        assert rules[1].spec.managed == ["ReadOnlyAccess", "AWSLambda_FullAccess"]
        assert rules[1].spec.inline_file == Path("~/p.json").expanduser()
        assert rules[2].spec == PolicySpec(managed=[], inline_file=tmp_path / "x.json")

    def test_null_default_disables_the_fallback(self):
        assert Config._from_dict({"policies": {"default": None}}).policies.default is None
        assert Config._from_dict({"policies": None}).policies.default is not None

    def test_arns_are_accepted(self):
        spec = parse_policy_spec({"managed": ["arn:aws:iam::123456789012:policy/Custom", "arn:aws:iam::aws:policy/X"]}, "t")
        assert len(spec.managed) == 2

    @pytest.mark.parametrize(
        "section,match",
        [
            ({"default": {}}, "at least one"),
            ({"default": {"managed": []}}, "at least one"),
            ({"default": {"managed": ["a;b"]}}, "not a policy name"),
            ({"default": {"managed": [f"P{i}" for i in range(11)]}}, "at most 10"),
            ({"default": {"managed": ["X"], "bogus": 1}}, "unknown keys"),
            ({"default": {"inline": ""}}, "inline must be a path"),
            ({"rules": [{"managed": ["X"]}]}, "must be a mapping with 'match'"),
            ({"rules": [{"match": "", "managed": ["X"]}]}, "match must be"),
            ({"rules": [{"match": "a", "managed": ["X"]}, {"match": "b"}]}, "at least one"),
            ({"rules": {"match": "a"}}, "rules must be a list"),
            ({"extra": 1}, "unknown keys"),
            ("ReadOnlyAccess", "must be a mapping"),
        ],
    )
    def test_rejects_bad_policies(self, section, match):
        with pytest.raises(ValueError, match=match):
            Config._from_dict({"policies": section})


class TestAnalysis:
    def test_values(self, tmp_path):
        config = Config._from_dict({"analysis": {"image": "my/analyzer:1", "token_file": str(tmp_path / "tok")}})
        assert config.analysis.image == "my/analyzer:1"
        assert config.analysis.token_file == tmp_path / "tok"

    @pytest.mark.parametrize("section", [{"image": "Bad Image"}, {"token_file": ""}, {"auto": True}, "x"])
    def test_rejects_bad_analysis(self, section):
        with pytest.raises(ValueError, match="analysis"):
            Config._from_dict({"analysis": section})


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
        f.write_text("profiles: [file-a, file-b]\nrole_name: FileRole\nregion: us-east-1\n")
        config = Config.load(
            config_path=f,
            cli_overrides={"profiles": ["cli-profile"], "role_name": None, "region": None},
        )
        assert config.profiles == ["cli-profile"]  # CLI
        assert config.role_name == "FileRole"  # file
        assert config.region == "us-east-1"  # file

    def test_cli_values_are_validated_too(self, tmp_path):
        f = tmp_path / "c.yaml"
        f.write_text("")
        with pytest.raises(ValueError):
            Config.load(config_path=f, cli_overrides={"profiles": ["../x"]})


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
