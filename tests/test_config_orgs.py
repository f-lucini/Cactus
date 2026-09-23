"""Organization settings files, the logging account and the policy checks (src/cactus/config.py)."""

import pytest
import yaml

from cactus.config import (
    DEFAULT_BEDROCK_MODEL,
    DEFAULT_CRITICAL_ACTIONS,
    Config,
    list_orgs,
    org_config_path,
)


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


class TestOrgFiles:
    def test_an_org_file_is_laid_over_the_base_config(self, tmp_path):
        """Shared settings stay in one file; the org file only says what differs."""
        base = write(tmp_path / "cactus.yaml", {"role_name": "SharedRole", "region": "eu-west-1"})
        write(tmp_path / "orgs" / "acme.yaml", {"region": "us-east-1"})
        config = Config.load(config_path=base, org="acme", orgs_dir=tmp_path / "orgs")
        assert config.region == "us-east-1"   # the org's
        assert config.role_name == "SharedRole"  # the base's
        assert config.org == "acme"

    def test_sections_are_merged_key_by_key(self, tmp_path):
        """An org that only turns the analysis on keeps the base's level; lists and roles are replaced whole."""
        base = write(tmp_path / "cactus.yaml", {
            "analysis": {"level": "low", "delay_minutes": 9},
            "logging_account": {"profile": "log", "athena": {"database": "db1"}},
            "roles": {"dev-*": "DevRole", "*": "Other"}, "profiles": ["a", "b"],
        })
        write(tmp_path / "orgs" / "acme.yaml", {
            "analysis": {"auto": True}, "logging_account": {"athena": {"enabled": True}},
            "roles": {"acme-*": "AcmeRole"}, "profiles": ["acme-dev"],
        })
        config = Config.load(config_path=base, org="acme", orgs_dir=tmp_path / "orgs")
        assert config.analysis.auto is True and config.analysis.level == "low" and config.analysis.delay_minutes == 9
        assert config.logging_account.profile == "log"
        assert config.logging_account.athena.enabled and config.logging_account.athena.database == "db1"
        assert config.roles == {"acme-*": "AcmeRole"} and config.profiles == ["acme-dev"]

    def test_cli_overrides_still_win_over_the_org_file(self, tmp_path):
        base = write(tmp_path / "cactus.yaml", {"region": "eu-west-1"})
        write(tmp_path / "orgs" / "acme.yaml", {"region": "us-east-1"})
        config = Config.load(config_path=base, org="acme", orgs_dir=tmp_path / "orgs",
                             cli_overrides={"region": "eu-central-1"})
        assert config.region == "eu-central-1"

    def test_an_unknown_org_is_an_error_not_a_silent_default(self, tmp_path):
        """Falling back to the wrong organization's settings would be dangerous."""
        with pytest.raises(ValueError, match="cannot read config file"):
            Config.load(org="nope", orgs_dir=tmp_path / "orgs")

    def test_an_org_name_can_never_escape_its_directory(self, tmp_path):
        for bad in ("../../etc/passwd", "a/b", "..", "with space", ""):
            with pytest.raises(ValueError, match="org:"):
                org_config_path(bad, tmp_path)

    def test_the_path_is_the_name_plus_yaml(self, tmp_path):
        assert org_config_path("acme", tmp_path) == tmp_path / "acme.yaml"

    def test_list_orgs_sorts_and_ignores_anything_else(self, tmp_path):
        write(tmp_path / "beta.yaml", {})
        write(tmp_path / "acme.yml", {})
        (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
        (tmp_path / "subdir").mkdir()
        assert list_orgs(tmp_path) == ["acme", "beta"]

    def test_list_orgs_on_a_missing_directory_is_empty_not_an_error(self, tmp_path):
        assert list_orgs(tmp_path / "nope") == []

    def test_orgs_dir_can_be_moved_from_the_base_config(self, tmp_path):
        """A team can point it at a shared, synced folder."""
        shared = tmp_path / "shared-settings"
        write(shared / "acme.yaml", {"role_name": "AcmeRole"})
        base = write(tmp_path / "cactus.yaml", {"orgs_dir": str(shared)})
        config = Config.load(config_path=base, org="acme")
        assert config.role_name == "AcmeRole"
        assert config.orgs_dir == shared


class TestPolicyValidation:
    def test_defaults(self):
        checks = Config().policy_validation
        assert checks.validate is True and checks.auto_fix is True
        # Billed per call, so it is a deliberate choice.
        assert checks.check_access_not_granted is False
        assert checks.critical_actions == list(DEFAULT_CRITICAL_ACTIONS)

    def test_a_bare_bool_turns_the_whole_thing_on_or_off(self):
        assert Config._from_dict({"policy_validation": False}).policy_validation.validate is False
        assert Config._from_dict({"policy_validation": False}).policy_validation.auto_fix is False

    def test_the_full_mapping(self):
        checks = Config._from_dict({"policy_validation": {
            "validate": True, "auto_fix": False, "check_access_not_granted": True,
            "critical_actions": ["iam:CreateUser", "kms:ScheduleKeyDeletion"],
        }}).policy_validation
        assert checks.auto_fix is False and checks.check_access_not_granted is True
        assert checks.critical_actions == ["iam:CreateUser", "kms:ScheduleKeyDeletion"]

    def test_wildcards_are_refused_because_the_api_does_not_take_them(self):
        with pytest.raises(ValueError, match="wildcards are not accepted"):
            Config._from_dict({"policy_validation": {"critical_actions": ["iam:*"]}})

    def test_the_check_needs_something_to_check(self):
        with pytest.raises(ValueError, match="needs at least one critical_actions"):
            Config._from_dict({"policy_validation": {"check_access_not_granted": True, "critical_actions": []}})

    def test_at_most_a_hundred_actions(self):
        with pytest.raises(ValueError, match="at most 100"):
            Config._from_dict({"policy_validation": {"critical_actions": [f"s3:A{i}" for i in range(101)]}})

    def test_unknown_keys_are_refused(self):
        with pytest.raises(ValueError, match="unknown keys"):
            Config._from_dict({"policy_validation": {"validat": True}})


class TestLoggingAccount:
    def test_absent_by_default(self):
        logging_account = Config().logging_account
        assert logging_account.profile is None
        assert not logging_account.athena_enabled and not logging_account.bedrock_enabled

    def test_a_full_section(self):
        config = Config._from_dict({"logging_account": {
            "profile": "org-logging", "region": "eu-west-1",
            "athena": {"enabled": True, "database": "db", "table": "t", "workgroup": "wg",
                       "output_location": "s3://bucket/prefix/", "organization_id": "o-abcdefghij",
                       "cloudtrail_bucket": "trail-bucket", "cloudtrail_prefix": "/org/",
                       "timeout_seconds": 120},
            "bedrock": {"enabled": True, "model_id": "eu.amazon.nova-lite-v1:0", "max_tokens": 500},
        }})
        athena = config.logging_account.athena
        assert config.logging_account.athena_enabled and config.logging_account.bedrock_enabled
        assert athena.database == "db" and athena.timeout_seconds == 120
        assert athena.cloudtrail_prefix == "org"  # slashes stripped
        assert config.logging_account.bedrock.model_id == "eu.amazon.nova-lite-v1:0"

    def test_bedrock_defaults_to_the_cheapest_nova_text_model(self):
        assert Config().logging_account.bedrock.model_id == DEFAULT_BEDROCK_MODEL
        assert Config().logging_account.bedrock.enabled is False

    def test_athena_without_a_profile_is_refused(self):
        """There would be nothing to run the query on."""
        with pytest.raises(ValueError, match="athena.enabled needs logging_account.profile"):
            Config._from_dict({"logging_account": {"athena": {"enabled": True}}})

    def test_bedrock_without_a_profile_is_refused(self):
        with pytest.raises(ValueError, match="bedrock.enabled needs logging_account.profile"):
            Config._from_dict({"logging_account": {"bedrock": {"enabled": True}}})

    def test_a_bare_bool_enables_athena(self):
        config = Config._from_dict({"logging_account": {"profile": "org-logging", "athena": True}})
        assert config.logging_account.athena_enabled

    @pytest.mark.parametrize("section,key,value,message", [
        ("athena", "database", 'db" UNION', "Glue/Athena name"),
        ("athena", "output_location", "/not/s3", "s3:// URI"),
        ("athena", "organization_id", "not-an-org", "organization id"),
        ("athena", "cloudtrail_bucket", "Not A Bucket", "S3 bucket name"),
        ("athena", "timeout_seconds", 5, "between 10 and 3600"),
        ("bedrock", "model_id", "BAD MODEL", "model or inference profile id"),
        ("bedrock", "max_tokens", 5, "between 100 and 10000"),
    ])
    def test_malformed_values_are_refused(self, section, key, value, message):
        with pytest.raises(ValueError, match=message):
            Config._from_dict({"logging_account": {"profile": "p", section: {key: value}}})

    def test_unknown_keys_are_refused(self):
        with pytest.raises(ValueError, match="unknown keys"):
            Config._from_dict({"logging_account": {"profil": "x"}})
