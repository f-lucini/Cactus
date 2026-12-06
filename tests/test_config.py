"""Configuration loading, precedence and the host directory layout."""

import os
from pathlib import Path

import pytest

from cactus.config import (
    DEFAULT_SESSION_POLICY,
    DEFAULT_SOURCE_PROFILE,
    Config,
    EscalationConfig,
    Layout,
    PoliciesConfig,
    PolicyRule,
    PolicySpec,
    apply_cli_policies,
    apply_settings,
    parse_permission_arg,
    parse_permission_args,
    parse_policy_spec,
    permission_roles,
    split_profile_prefix,
)
from cactus.policies import select_spec


class TestDefaults:
    def test_values(self):
        config = Config()
        assert config.profiles == [DEFAULT_SOURCE_PROFILE]
        assert config.source_profile == DEFAULT_SOURCE_PROFILE
        assert config.region is None
        assert config.debug_renewal_seconds is None
        assert config.policies.default == PolicySpec(managed=[DEFAULT_SESSION_POLICY]) == PolicySpec(["readonly"])
        assert config.policies.rules == []
        assert (config.tools, config.extensions, config.editor, config.agent_cli) == ([], [], None, False)

    def test_what_is_on_and_off_until_the_user_says_otherwise(self):
        """
        The defaults that decide what leaves the host or what the agent may do:
        nothing is sent to a model, the network is open as in plain Docker,
        the agent may ask for permissions, only the always-on deny is added,
        and git gets an identity but no credential.
        """
        config = Config()
        # The two background analyses are configured alike: minutes, 0 is off, off by default.
        assert (config.analysis.auto_minutes, config.analysis.monitor_minutes) == (0, 0)
        assert (config.analysis.auto, config.analysis.monitor, config.egress.mode) == (False, False, "open")
        assert (config.analysis.level, config.analysis.notify) == ("critical", True)
        assert config.ask_access is True and config.escalation_guard.session_level == "off"
        assert (config.git.identity, config.git.credentials) == ("host", [])
        assert Config._from_dict({key: None for key in ("escalation_guard", "egress", "git", "analysis")}) == config

    @pytest.mark.parametrize("path", [("ask_access",), ("agent_cli",), ("analysis", "notify"),
                                      ("egress", "packages"), ("egress", "analysis")])
    def test_switches_take_true_or_false_only(self, path):
        def nest(value):
            return {path[0]: value} if len(path) == 1 else {path[0]: {path[1]: value}}

        def read(config):
            section = getattr(config, path[0])
            return section if len(path) == 1 else getattr(section, path[1])

        assert read(Config._from_dict(nest(True))) is True and read(Config._from_dict(nest(False))) is False
        with pytest.raises(ValueError, match=f"{'.'.join(path)} must be true or false"):
            Config._from_dict(nest("yes"))

    def test_missing_default_file_is_fine(self, tmp_path, monkeypatch):
        monkeypatch.setattr("cactus.config.DEFAULT_CONFIG_PATH", tmp_path / "none.yaml")
        assert Config.load().source_profile == DEFAULT_SOURCE_PROFILE

    def test_missing_explicit_file_is_an_error(self, tmp_path):
        with pytest.raises(ValueError, match="cannot read config file"):
            Config.load(config_path=tmp_path / "none.yaml")


class TestFile:
    def test_all_keys(self, tmp_path):
        f = tmp_path / "c.yaml"
        f.write_text("source_profile: p\nregion: eu-west-1\ndebug_renewal_seconds: 60\n")
        config = Config.load(config_path=f)
        assert (config.source_profile, config.region, config.debug_renewal_seconds) == ("p", "eu-west-1", 60)

    def test_partial_and_empty(self, tmp_path):
        f = tmp_path / "c.yaml"
        f.write_text("region: eu-west-1\n")
        config = Config.load(config_path=f)
        assert config.source_profile == DEFAULT_SOURCE_PROFILE and config.region == "eu-west-1"

        f.write_text("")
        assert Config.load(config_path=f).region is None

    def test_the_role_keys_are_read_and_no_role_is_ignored_and_named(self, tmp_path, capsys):
        """role_name and roles name the optional cactus role; no_role has no meaning any more and says so."""
        f = tmp_path / "c.yaml"
        f.write_text("role_name: CactusAgentRole\nroles: {prod: R}\nno_role: true\n")
        config = Config.load(config_path=f)
        assert (config.role_name, config.roles) == ("CactusAgentRole", {"prod": "R"})
        err = capsys.readouterr().err
        assert "no_role no longer used and ignored" in err and "role_name" not in err

    def test_unknown_keys_warn_on_stderr(self, tmp_path, capsys):
        f = tmp_path / "c.yaml"
        f.write_text("source_profile: p\nnope: 1\nbogus: high\n")
        Config.load(config_path=f)
        assert "ignoring unknown config keys: bogus, nope" in capsys.readouterr().err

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

    @pytest.mark.parametrize("value", ["", ["../x"], ["a b"], [1], "a\nb"])
    def test_rejects_bad_profiles(self, value):
        with pytest.raises(ValueError, match="profiles"):
            Config._from_dict({"profiles": value})

    @pytest.mark.parametrize("value", [[], None, "none", "null", "NONE", ["-"], ["off"]])
    def test_no_profiles_means_no_aws(self, value):
        """`-p none` / `profiles: []` is a session with no AWS credentials, not an error."""
        config = Config._from_dict({"profiles": value})
        assert config.profiles == []
        assert config.no_aws is True
        assert config.source_profile is None

    def test_profiles_default_is_not_no_aws(self):
        assert Config().no_aws is False


class TestExampleConfig:
    def test_the_shipped_example_loads(self):
        """examples/cactus.yaml is what users copy; it must parse and validate as-is."""
        example = Path(__file__).resolve().parent.parent / "examples" / "cactus.yaml"
        config = Config.load(config_path=example)
        assert config.profiles == ["default"]
        assert config.escalation_guard.session_level == "off"

    def test_removed_settings_are_unknown_keys(self, tmp_path, capsys):
        """Settings that no longer exist are unknown keys: ignored with a warning at the top, refused in analysis."""
        path = tmp_path / "old.yaml"
        path.write_text("forward_host_sockets: true\n")
        config = Config.load(config_path=path)
        assert not hasattr(config, "forward_host_sockets")
        assert "ignoring unknown config keys: forward_host_sockets" in capsys.readouterr().err
        path.write_text("analysis:\n  image: my/img\n  token_file: /x\n")
        with pytest.raises(ValueError, match="analysis: unknown keys image, token_file"):
            Config.load(config_path=path)

    def test_a_bare_yaml_off_is_the_off_level(self):
        """YAML 1.1 reads `escalation_guard: off` as false."""
        assert Config._from_dict({"escalation_guard": False}).escalation_guard.session_level == "off"


class TestSplitProfilePrefix:
    def test_prefix_forms(self):
        assert split_profile_prefix("PowerUserAccess") == (None, "PowerUserAccess")
        assert split_profile_prefix("dev-*=PowerUserAccess") == ("dev-*", "PowerUserAccess")
        assert split_profile_prefix("prod=arn:aws:iam::aws:policy/ReadOnlyAccess") == ("prod", "arn:aws:iam::aws:policy/ReadOnlyAccess")
        assert split_profile_prefix("dev=~/p.json") == ("dev", "~/p.json")

    def test_values_with_equals_but_no_profile_are_kept_whole(self):
        assert split_profile_prefix("=x") == (None, "=x")
        assert split_profile_prefix("dev=") == (None, "dev=")
        assert split_profile_prefix("/tmp/a=b.json") == (None, "/tmp/a=b.json")  # a path parsed  # nosec B108


class TestPermissionArg:
    @pytest.mark.parametrize("value, parts", [
        ("dev", ("dev", None)),
        ("dev=readonly", ("dev", "readonly")),
        ("dev-*=arn:aws:iam::aws:policy/PowerUserAccess", ("dev-*", "arn:aws:iam::aws:policy/PowerUserAccess")),
        ("dev=Name=With=Equals", ("dev", "Name=With=Equals")),
        ("dev=team@policy", ("dev", "team@policy")),
    ])
    def test_parts(self, value, parts):
        arg = parse_permission_arg(value)
        assert (arg.profile, arg.policy) == parts and arg.role is None

    @pytest.mark.parametrize("value, profile, policy, role", [
        ("dev:TeamRole", "dev", None, "TeamRole"),                       # a cactus role for this profile
        ("dev:TeamRole=readonly", "dev", "readonly", "TeamRole"),
        ("dev/n", "dev", None, "own"),                                    # its own role_arn (discouraged)
        ("dev=readonly/n", "dev", "readonly", "own"),
        ("acme-*:OrganizationAccountAccessRole/n@mgmt", "acme-*", None,  # from another profile (discouraged)
         {"role": "OrganizationAccountAccessRole", "source": "mgmt"}),
    ])
    def test_role_forms(self, value, profile, policy, role):
        arg = parse_permission_arg(value)
        assert (arg.profile, arg.policy, arg.role) == (profile, policy, role)

    def test_permission_roles_and_dash_n(self):
        from cactus.config import permission_roles
        assert permission_roles(["dev:R", "prod", "ops/n"]) == {"dev": "R", "ops": "own"}
        assert permission_roles(["dev:R"], every_own=True) == {"dev": "R", "*": "own"}
        with pytest.raises(ValueError, match="two roles"):
            permission_roles(["dev:R", "dev:S"])

    @pytest.mark.parametrize("value, message", [
        ("dev:bad role", "not an IAM role name"),
        ("dev/n@sso", r"-p dev:ROLE/n@sso"),
        ("../evil", "not a valid profile name"),
        ("dev=", "the policy after '=' is empty"),
    ])
    def test_refused(self, value, message):
        with pytest.raises(ValueError, match=message):
            parse_permission_arg(value)

class TestParsePermissionArgs:
    def test_profiles_with_and_without_policies(self):
        profiles, managed = parse_permission_args(["dev=poweruser", "prod", "dev=AWSLambda_FullAccess", "sandbox-*=readonly", "prod"])
        assert profiles == ["dev", "prod", "sandbox-*"]
        assert managed == {"dev": ["poweruser", "AWSLambda_FullAccess"], "sandbox-*": ["readonly"]}

    def test_empty(self):
        assert parse_permission_args([]) == ([], {})

    def test_arn_value(self):
        assert parse_permission_args(["prod=arn:aws:iam::aws:policy/ReadOnlyAccess"]) == (
            ["prod"], {"prod": ["arn:aws:iam::aws:policy/ReadOnlyAccess"]},
        )


class TestApplyCliPolicies:
    FILE = PoliciesConfig(
        default=PolicySpec(managed=["FileDefault"]),
        rules=[PolicyRule(match=["prod-*"], spec=PolicySpec(managed=["FileProd"]))],
    )

    def test_profiles_with_policies_become_leading_rules(self):
        result = apply_cli_policies(self.FILE, {"dev-*": ["PowerUserAccess", "AWSLambda_FullAccess"]}, [])
        assert result.default == self.FILE.default  # profiles given without a policy fall through to it
        assert [r.match for r in result.rules] == [["dev-*"], ["prod-*"]]
        assert result.rules[0].spec == PolicySpec(managed=["PowerUserAccess", "AWSLambda_FullAccess"])
        assert result.rules[1] is self.FILE.rules[0]
        assert result.inline_overrides == {}

    def test_inline_files_are_overlays(self):
        result = apply_cli_policies(self.FILE, {}, ["dev=~/extra.json", "all.json"])
        assert result.rules == self.FILE.rules
        assert list(result.inline_overrides.items()) == [("dev", Path("~/extra.json").expanduser()), ("*", Path("all.json"))]

    def test_rejects_two_inline_files_for_one_target(self):
        with pytest.raises(ValueError, match="two inline files for every profile"):
            apply_cli_policies(PoliciesConfig(), {}, ["a.json", "b.json"])
        with pytest.raises(ValueError, match="two inline files for dev"):
            apply_cli_policies(PoliciesConfig(), {}, ["dev=a.json", "dev=b.json"])
        assert apply_cli_policies(PoliciesConfig(), {}, ["dev=a.json", "dev=a.json"]).inline_overrides == {"dev": Path("a.json")}

    def test_a_json_file_as_the_policy_is_the_profile_s_inline_file(self):
        """A policy saved in the Web UI (`-p dev=~/.cactus/policies/mine.json`): that profile's whole policy."""
        result = apply_cli_policies(PoliciesConfig(), {"dev": ["~/.cactus/policies/mine.json"]}, [])
        assert result.rules[0].spec == PolicySpec(managed=[], inline_file=Path("~/.cactus/policies/mine.json").expanduser())
        both = apply_cli_policies(PoliciesConfig(), {"dev": ["readonly", "/p/mine.json"]}, [])
        assert both.rules[0].spec == PolicySpec(managed=["readonly"], inline_file=Path("/p/mine.json"))
        with pytest.raises(ValueError, match="two policy files"):
            apply_cli_policies(PoliciesConfig(), {"dev": ["a.json", "b.json"]}, [])

    def test_a_saved_policy_is_never_replaced_by_an_inline_file(self):
        """The bare --policy-file (every profile) leaves it alone; one for that profile is refused, not laid over it."""
        result = apply_cli_policies(PoliciesConfig(), {"dev": ["/p/mine.json"], "ops": ["readonly"]}, ["all.json"])
        assert select_spec("dev", result).inline_file == Path("/p/mine.json")
        assert select_spec("ops", result).inline_file == Path("all.json")
        with pytest.raises(ValueError, match="is a saved policy"):
            apply_cli_policies(PoliciesConfig(), {"dev": ["/p/mine.json"]}, ["dev=other.json"])
        same = apply_cli_policies(PoliciesConfig(), {"dev": ["/p/mine.json"]}, ["dev=/p/mine.json"])
        assert select_spec("dev", same).inline_file == Path("/p/mine.json")

    def test_a_ceiling_per_profile(self):
        config = Config._from_dict({"ceiling": {"prod-*": "readonly", "sandbox": None, "*": "poweruser"}})
        assert [config.ceiling_for(p) for p in ("prod-eu", "sandbox", "dev")] == ["readonly", None, "poweruser"]
        assert config.ceilings == ["readonly", "poweruser"]
        assert Config._from_dict({"ceiling": "poweruser"}).ceiling_for("any") == "poweruser"
        assert Config._from_dict({"ceiling": {"dev": "readonly"}}).ceiling_for("prod") is None
        with pytest.raises(ValueError, match="not a valid profile name or glob"):
            Config._from_dict({"ceiling": {"bad name": "readonly"}})
        with pytest.raises(ValueError, match="ceiling: dev must be"):
            Config._from_dict({"ceiling": {"dev": ["x"]}})

    def test_guards_of_some_profiles_only(self):
        config = Config._from_dict({
            "escalation_guard": "low", "destructive_guard": "off",
            "profile_guards": {"prod-*": {"destructive_guard": "on", "escalation_guard": "high", "exfiltration_guard": "org"},
                               "sandbox": {"escalation_guard": "off"}}})
        prod, sandbox, dev = (config.for_profile(p) for p in ("prod-eu", "sandbox", "dev"))
        assert (prod.destructive_guard, prod.escalation_guard.session_level, prod.exfiltration_guard) == ("on", "high", "org")
        assert (sandbox.destructive_guard, sandbox.escalation_guard.session_level) == ("off", "off")
        assert dev is config and dev.escalation_guard.session_level == "low"
        # YAML's bare on/off, and `tagged` read as own; levels checked.
        on = Config._from_dict({"profile_guards": {"p": {"destructive_guard": True, "escalation_guard": False}}})
        assert on.guards_for("p") == {"destructive_guard": "on", "escalation_guard": "off"}
        assert Config._from_dict({"profile_guards": {"p": {"destructive_guard": "tagged"}}}).guards_for("p") == {
            "destructive_guard": "own"}
        for bad, match in (({"bad name": {}}, "not a valid profile name"), ({"p": {"ceiling": "x"}}, "give only"),
                           ({"p": {"escalation_guard": "max"}}, "escalation_guard must be"),
                           ({"p": {"exfiltration_guard": "all"}}, "exfiltration_guard must be"), ([], "must map")):
            with pytest.raises(ValueError, match=match):
                Config._from_dict({"profile_guards": bad})
        # As the Web UI sends it.
        from cactus.config import apply_settings
        data: dict = {}
        apply_settings(data, ['profile_guards={"prod":{"destructive_guard":"own"}}'])
        assert Config._from_dict(data).guards_for("prod") == {"destructive_guard": "own"}

    def test_a_role_for_one_profile_and_none_for_scoped(self):
        assert permission_roles(["dev:CactusAgentRole=readonly", "prod:none", "ops/n"]) == {
            "dev": "CactusAgentRole", "prod": "none", "ops": "own"}
        config = Config._from_dict({"role_name": "CactusAgentRole", "roles": {"prod": "none"}})
        assert config.role_for("prod") is None and config.role_for("dev") == "CactusAgentRole"

    def test_rejects_bad_names(self):
        with pytest.raises(ValueError, match="-p dev=.managed"):
            apply_cli_policies(PoliciesConfig(), {"dev": ["bad;name"]}, [])
        with pytest.raises(ValueError, match="at most 10"):
            apply_cli_policies(PoliciesConfig(), {"dev": [f"P{i}" for i in range(11)]}, [])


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
    @pytest.mark.parametrize(
        "section",
        [{"auto": "yes"}, {"auto_minutes": -1}, {"auto_minutes": 10 ** 6}, {"monitor_minutes": 2},
         {"level": "urgent"}, {"bogus": 1}, "x",
         # the earlier spellings of auto_minutes, and `false` for 0
         {"auto": True}, {"delay_minutes": 9}, {"auto_minutes": False}, {"monitor_minutes": False}],
    )
    def test_rejects_bad_analysis(self, section):
        with pytest.raises(ValueError, match="analysis"):
            Config._from_dict({"analysis": section})

    def test_analysis_o1_o3_values(self, tmp_path):
        config = Config._from_dict({"analysis": {"auto_minutes": 12, "level": "low"}})
        assert config.analysis.auto is True
        assert config.analysis.auto_minutes == 12
        assert Config._from_dict({"analysis": {"auto_minutes": 0}}).analysis.auto is False
        assert config.analysis.level == "low"


class TestClaudePermAndCli:
    def test_cli_flag_overrides_the_file(self, tmp_path):
        f = tmp_path / "c.yaml"
        f.write_text("ask_access: false\n")
        assert Config.load(config_path=f, cli_overrides={"ask_access": True}).ask_access is True
        assert Config.load(config_path=f, cli_overrides={"ask_access": None}).ask_access is False

    def test_the_editor_attaches_over_ssh_unless_told(self, tmp_path):
        """`attach:` and --ide attach=: ssh by default, dev-container for VS Code and Cursor; Kiro has SSH only."""
        assert Config._from_dict({}).editor_record.attach == "ssh"
        f = tmp_path / "c.yaml"
        f.write_text("attach: dev-container\n")
        config = Config.load(config_path=f)
        assert config.attach == "dev-container" and config.editor_record.remote_extension == \
            "ms-vscode-remote.remote-containers"
        assert Config.load(config_path=f, cli_overrides={"attach": "ssh"}).editor_record.attach == "ssh"
        assert Config.load(config_path=f, cli_overrides={"ide": "kiro"}).editor_record.attach == "ssh"
        f.write_text("attach: tunnel\n")
        with pytest.raises(ValueError, match="attach must be one of ssh, dev-container"):
            Config.load(config_path=f)

    def test_old_keys_are_unknown_keys(self, tmp_path, capsys):
        """`sandbox_context`, `permission_requests` and `claude_cli`, the earlier names, are ignored as unknown."""
        f = tmp_path / "c.yaml"
        f.write_text("sandbox_context: false\npermission_requests:\n  enabled: false\nclaude_cli: true\n")
        config = Config.load(config_path=f)
        assert config.ask_access is True and config.agent_cli is False  # the defaults; the old keys change nothing
        err = capsys.readouterr().err
        assert "ignoring unknown config keys: claude_cli, permission_requests, sandbox_context" in err


class TestEscalationGuard:
    def test_bare_string_is_the_session_level(self):
        guard = Config._from_dict({"escalation_guard": "medium"}).escalation_guard
        assert guard.level == "medium" and guard.inline is True and guard.session_level == "medium"
        guard = Config._from_dict({"escalation_guard": "off"}).escalation_guard
        assert guard.inline is False and guard.session_level == "off"

    def test_every_level_can_be_a_session_level(self):
        for level in ("off", "low", "medium", "high"):
            assert EscalationConfig.for_session(level).session_level == level
        assert Config._from_dict({"escalation_guard": "high"}).escalation_guard.session_level == "high"

    def test_cli_override_sets_the_session_level(self, tmp_path):
        path = tmp_path / "c.yaml"
        path.write_text("escalation_guard: medium\n")
        assert Config.load(path, {"escalation_guard": "off"}).escalation_guard.session_level == "off"
        assert Config.load(path, {"escalation_guard": None}).escalation_guard.session_level == "medium"

    @pytest.mark.parametrize(
        "value,match",
        [
            ("urgent", "escalation_guard must be one of off, low, medium, high"),
            # the earlier mapping form
            ({"level": "medium", "inline": True}, "escalation_guard must be one of"),
            ({"level": "urgent"}, "escalation_guard must be one of"),
            (5, "escalation_guard must be one of"),
            (True, "escalation_guard must be one of"),
        ],
    )
    def test_rejects_bad_values(self, value, match):
        with pytest.raises(ValueError, match=match):
            Config._from_dict({"escalation_guard": value})


class TestExfiltrationGuard:
    def test_follows_the_network_unless_set(self, tmp_path):
        """Unset: account with the allowlist (whose way out it closes inside AWS), off without."""
        assert Config().exfiltration_guard == "off"
        assert Config._from_dict({"egress": "allowlist"}).exfiltration_guard == "account"
        assert Config._from_dict({"egress": {"mode": "allowlist", "exfiltration_guard": None}}).exfiltration_guard == "account"
        assert Config._from_dict({"egress": {"exfiltration_guard": "org"}}).exfiltration_guard == "org"
        path = tmp_path / "c.yaml"
        path.write_text("egress:\n  mode: allowlist\n  exfiltration_guard: off\n")  # YAML 1.1: false
        assert Config.load(path).exfiltration_guard == "off"
        assert Config.load(path, {"exfiltration_guard": "org"}).exfiltration_guard == "org"
        assert Config.load(path, {"exfiltration_guard": None}).exfiltration_guard == "off"

    def test_a_start_sets_it_and_keeps_the_network_section(self, tmp_path):
        path = tmp_path / "c.yaml"
        path.write_text("egress:\n  mode: open\n  allow: [example.com]\n")
        config = Config.load(path, {"exfiltration_guard": "account"})
        assert config.exfiltration_guard == "account" and config.egress.allow == ["example.com"]
        # --egress allowlist alone turns it on; with exfiltration=off, off.
        assert Config.load(path, {"egress": "allowlist"}).exfiltration_guard == "account"
        assert Config.load(path, {"exfiltration_guard": "off", "egress": "allowlist"}).exfiltration_guard == "off"
        path.write_text("egress: allowlist\n")
        config = Config.load(path, {"exfiltration_guard": "org"})
        assert config.egress.allowlist and config.exfiltration_guard == "org"
        assert Config.load(path, settings=["egress.exfiltration_guard=org"]).exfiltration_guard == "org"

    @pytest.mark.parametrize("value", ["yes please", True, 1, "on", {"level": "org"}])
    def test_rejects_anything_but_a_level(self, value):
        with pytest.raises(ValueError, match="egress.exfiltration_guard must be one of off, org, account"):
            Config._from_dict({"egress": {"exfiltration_guard": value}})

    def test_the_top_level_key_is_gone(self, tmp_path, capsys):
        path = tmp_path / "c.yaml"
        path.write_text("exfiltration_guard: true\n")
        assert Config.load(path).exfiltration_guard == "off"
        assert "unknown config keys: exfiltration_guard" in capsys.readouterr().err


class TestTools:
    def test_sorted_and_deduplicated(self):
        assert Config._from_dict({"tools": ["ripgrep", "jq", "ripgrep"]}).tools == ["jq", "ripgrep"]
        assert Config._from_dict({"tools": "jq"}).tools == ["jq"]

    def test_cli_tools_and_extensions_are_added_to_the_files(self, tmp_path):
        path = tmp_path / "c.yaml"
        path.write_text("tools: [jq]\nextensions: [ms-python.python]\n")
        config = Config.load(path, {"tools": ["ripgrep"], "extensions": ["hashicorp.terraform"]})
        assert config.tools == ["jq", "ripgrep"]
        assert config.extensions == ["ms-python.python", "hashicorp.terraform"]

    @pytest.mark.parametrize("value", ["Jq", "jq;rm -rf /", "a", "../x", ["jq", 5]])
    def test_rejects_non_package_names(self, value):
        with pytest.raises(ValueError, match="tools"):
            Config._from_dict({"tools": value})


class TestLeavingOutBuiltIns:
    """`-<id>` in `extensions` or `tools` leaves a removable built-in one out."""

    def test_removable_ones_are_accepted(self):
        config = Config._from_dict({"tools": ["-terraform", "jq"], "extensions": ["-ms-vscode.live-server"]})
        assert config.tools == ["-terraform", "jq"]
        assert config.extensions == ["-ms-vscode.live-server"]

    @pytest.mark.parametrize("key,value", [("tools", "-git"), ("tools", "-python3"), ("tools", "-jq"),
                                           ("extensions", "-anthropic.claude-code"), ("extensions", "-x.y")])
    def test_others_are_refused(self, key, value):
        with pytest.raises(ValueError, match="can be left out"):
            Config._from_dict({key: [value]})

    def test_the_container_gets_the_rest(self):
        from cactus.agents import CLAUDE_CODE
        from cactus.config import session_extensions
        assert session_extensions([CLAUDE_CODE], None, ["-ms-vscode.live-server", "ms-python.python"]) == \
            [CLAUDE_CODE.vscode_extension, "ms-python.python"]
        assert "ms-vscode.live-server" in session_extensions([CLAUDE_CODE], None, [])


class TestEditor:
    def test_value_is_trimmed(self):
        assert Config._from_dict({"editor": "  vim  "}).editor == "vim"
        assert Config._from_dict({"editor": None}).editor is None

    @pytest.mark.parametrize("value", ["", "   ", 5, []])
    def test_rejects_bad_editor(self, value):
        with pytest.raises(ValueError, match="editor must be"):
            Config._from_dict({"editor": value})


class TestExtensions:
    def test_default_and_values(self):
        assert Config().extensions == []
        config = Config._from_dict({"extensions": ["hashicorp.terraform", "ms-python.python", "hashicorp.terraform"]})
        assert config.extensions == ["hashicorp.terraform", "ms-python.python"]  # de-duplicated, order kept

    def test_single_string(self):
        assert Config._from_dict({"extensions": "hashicorp.terraform"}).extensions == ["hashicorp.terraform"]

    @pytest.mark.parametrize("value", [["nodot"], ["a.b.c"], ["Bad Ext"], [123], "no dot"])
    def test_rejects_bad_extensions(self, value):
        with pytest.raises(ValueError, match="extension"):
            Config._from_dict({"extensions": value})


class TestValidation:
    @pytest.mark.parametrize("profile", [123, "", "../../etc/passwd", "/etc/shadow", "a\nb", "a b"])
    def test_rejects_unsafe_source_profile(self, profile):
        """Profile names become filenames and config sections - keep them plain."""
        with pytest.raises(ValueError, match="source_profile must be"):
            Config._from_dict({"source_profile": profile})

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
        f.write_text("profiles: [file-a, file-b]\nregion: us-east-1\nask_access: false\n")
        config = Config.load(
            config_path=f,
            cli_overrides={"profiles": ["cli-profile"], "region": None},
        )
        assert config.profiles == ["cli-profile"]  # CLI
        assert config.ask_access is False  # file
        assert config.region == "us-east-1"  # file

    def test_cli_values_are_validated_too(self, tmp_path):
        f = tmp_path / "c.yaml"
        f.write_text("")
        with pytest.raises(ValueError):
            Config.load(config_path=f, cli_overrides={"profiles": ["../x"]})


class TestSettings:
    """`cactus start --set KEY=VALUE`: a key of the file for one session, checked as in the file."""

    def test_set_replaces_and_plus_adds_to_a_list(self, tmp_path):
        f = tmp_path / "c.yaml"
        f.write_text("egress: {mode: allowlist, deny: [bad.example.com]}\ntools: jq\n")
        config = Config.load(config_path=f, settings=[
            "egress.deny+=*.Example.org", "egress.allow=[a.example.com, b.example.com]", "egress.packages=false",
            "tools+=ripgrep", "git.identity={name: Ada, email: ada@example.com}", "region=eu-west-1",
        ])
        assert config.egress.deny == ["bad.example.com", "*.example.org"]  # YAML reads * as an alias: taken as text
        assert config.egress.allow == ["a.example.com", "b.example.com"] and config.egress.packages is False
        assert config.tools == ["jq", "ripgrep"] and config.region == "eu-west-1"
        assert (config.git.name, config.git.email) == ("Ada", "ada@example.com")

    def test_a_mode_written_alone_becomes_a_section(self):
        data = {"egress": "allowlist"}
        apply_settings(data, ["egress.deny+=x.example.com", "git.ssh_key="])
        assert data == {"egress": {"mode": "allowlist", "deny": ["x.example.com"]}, "git": {"ssh_key": None}}

    def test_flags_still_win_over_a_setting(self, tmp_path):
        f = tmp_path / "c.yaml"
        f.write_text("")
        config = Config.load(config_path=f, settings=["egress.mode=open", "egress.allow+=a.example.com"],
                             cli_overrides={"egress": "allowlist"})
        assert config.egress.mode == "allowlist" and config.egress.allow == ["a.example.com"]

    @pytest.mark.parametrize("item, message", [
        ("egress.deny", "expected KEY=VALUE"),
        ("nope=1", "'nope' is not a config key"),
        ("git.identity.name=Ada", "git.identity is not a section"),
        ("egress.deny+=https://x.example.com/", "is not a host name"),
        ("egress.colour=red", "egress: unknown keys colour"),
    ])
    def test_a_bad_setting_is_refused_with_the_files_message(self, tmp_path, item, message):
        f = tmp_path / "c.yaml"
        f.write_text("git: {identity: host}\n")
        with pytest.raises(ValueError, match=message):
            Config.load(config_path=f, settings=[item])


class TestLayout:
    def test_paths(self, tmp_path):
        layout = Layout(tmp_path)
        assert layout.sessions == tmp_path / "sessions"
        assert layout.claude_auth == tmp_path / "claude-auth"
        assert layout.session_dir("claude-1") == tmp_path / "sessions" / "claude-1"
        assert layout.aws_dir("claude-1") == tmp_path / "sessions" / "claude-1" / "aws"
        assert layout.claude_data_dir("h") == tmp_path / "workspaces" / "h" / "claude-data"
        assert layout.active_file("h") == tmp_path / "workspaces" / "h" / "active.json"
        assert layout.workspace_policy_file("h", "dev") == tmp_path / "workspaces" / "h" / "policies" / "dev.json"
        session = tmp_path / "sessions" / "claude-1"
        assert layout.context_dir("claude-1") == session / "context"
        assert layout.bin_dir("claude-1") == session / "bin"
        assert layout.requests_dir("claude-1") == session / "requests"
        assert layout.responses_dir("claude-1") == session / "responses"
        assert layout.permission_log("claude-1") == session / "permission-requests.jsonl"

    def test_default_is_under_home(self, tmp_path, monkeypatch):
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        assert Layout().base == tmp_path / ".cactus"

    def test_ensure_creates_base_workspace_and_session_dirs(self, tmp_path):
        layout = Layout(tmp_path / "base").ensure("h", "claude-1")
        for d in (layout.sessions, layout.claude_auth, layout.claude_data_dir("h"), layout.aws_dir("claude-1")):
            assert d.is_dir()
        assert layout.ensure("h", "claude-1") is layout  # idempotent

    def test_directories_are_owner_only(self, tmp_path):
        """Credentials and login tokens live here - no group or world access."""
        layout = Layout(tmp_path / "base").ensure("h", "claude-1")
        for d in (layout.base, layout.claude_auth, layout.aws_dir("claude-1"), layout.claude_data_dir("h")):
            assert os.stat(d).st_mode & 0o777 == 0o700, d


class TestAllowedTools:
    def test_unset_is_every_tool_and_a_list_is_kept(self):
        assert Config._from_dict({}).allowed_tools is None
        assert Config._from_dict({"allowed_tools": ["Read", "mcp__github__*", "Read"]}).allowed_tools == [
            "Read", "mcp__github__*"]
        assert Config._from_dict({"allowed_tools": []}).allowed_tools == []

    @pytest.mark.parametrize("value", ["Bash", ["rm -rf"], ["a" * 129], [5]])
    def test_rejects_what_is_not_a_tool_name(self, value):
        with pytest.raises(ValueError, match="allowed_tools"):
            Config._from_dict({"allowed_tools": value})



class TestGitClone:
    def test_off_by_default_with_agent_branches(self):
        git = Config._from_dict({}).git
        assert git.clone is False and git.push_branches == ["agent/*"]
        git = Config._from_dict({"git": {"clone": True, "push_branches": "wip/*"}}).git
        assert git.clone is True and git.push_branches == ["wip/*"]

    @pytest.mark.parametrize("git, message", [
        ({"clone": "yes"}, "git.clone"),
        ({"push_branches": ["a..b"]}, "push_branches"),
        ({"push_branches": ["-f"]}, "push_branches"),
        ({"push_branches": ["/x"]}, "push_branches"),
    ])
    def test_rejects(self, git, message):
        with pytest.raises(ValueError, match=message):
            Config._from_dict({"git": git})


class TestRetiredKeys:
    """A config written for the versions that assumed a role still loads, and says what to remove."""

    def test_no_role_is_named_and_ignored(self, tmp_path, capsys):
        path = tmp_path / "cactus.yaml"
        path.write_text("no_role: true\nregion: eu-west-1\nnot_a_key: 1\n")
        config = Config.load(config_path=path)
        assert config.region == "eu-west-1"
        err = capsys.readouterr().err
        assert "no_role no longer used and ignored" in err and "sts:GetScopedCredentials" in err
        assert "ignoring unknown config keys: not_a_key" in err  # still told apart from a typo


class TestCactusRole:
    """The optional cactus role: role_name for every profile, roles per profile glob (null: scoped)."""

    def test_no_role_by_default(self):
        config = Config()
        assert config.role_name is None and config.role_for("dev") is None

    def test_role_name_and_roles(self, tmp_path):
        path = tmp_path / "cactus.yaml"
        path.write_text("role_name: CactusAgentRole\nroles:\n  'prod-*': ProdAgentRole\n  'sandbox': null\n")
        config = Config.load(config_path=path)
        assert config.role_for("dev") == "CactusAgentRole"
        assert config.role_for("prod-eu") == "ProdAgentRole"
        assert config.role_for("sandbox") is None  # scoped, whatever role_name says

    def test_none_and_empty_mean_no_role(self, tmp_path):
        path = tmp_path / "cactus.yaml"
        path.write_text("role_name: none\nroles: {dev: ''}\n")
        config = Config.load(config_path=path)
        assert config.role_name is None and config.roles == {"dev": None}

    def test_a_setting_for_one_session(self, tmp_path):
        """`cactus start -s role_name=ROLE`: the role for this session only."""
        path = tmp_path / "cactus.yaml"
        path.write_text("region: eu-west-1\n")
        config = Config.load(config_path=path, settings=["role_name=CactusAgentRole"])
        assert config.role_for("anything") == "CactusAgentRole"

    def test_the_discouraged_ways_are_read(self, tmp_path):
        """`own` (the profile's own role_arn) and {role, source} (a role assumed from another profile)."""
        path = tmp_path / "cactus.yaml"
        path.write_text("roles:\n  'admin-*': own\n  'acme-*': {role: OrganizationAccountAccessRole, source: mgmt}\n")
        config = Config.load(config_path=path)
        assert config.role_for("admin-x") == "own"
        assert config.role_for("acme-dev") == {"role": "OrganizationAccountAccessRole", "source": "mgmt"}

    @pytest.mark.parametrize("text, message", [
        ("roles: {dev: {role: R}}\n", "a mapping takes `role`"),
        ("roles: {dev: {role: R, source: '../x'}}\n", "source must be a host profile"),
        ("roles: {dev: {role: null, source: s}}\n", "role must name an IAM role"),
        ("role_name: 'bad role'\n", "role_name must be null or an IAM role name"),
        ("roles: [a]\n", "roles must be a mapping"),
        ("roles: {'../x': R}\n", "not a valid profile name or glob"),
        ("roles: {dev: 'no/slash'}\n", "roles: 'dev' must be null or an IAM role name"),
    ])
    def test_refused(self, tmp_path, text, message):
        path = tmp_path / "cactus.yaml"
        path.write_text(text)
        with pytest.raises(ValueError, match=message):
            Config.load(config_path=path)

    def test_remote_role_keys_are_a_warning_not_an_error(self, capsys):
        from cactus.config import parse_remote
        remote = parse_remote({"profile": "sandbox", "instance_profile": "CactusRemoteHost", "credentials": "role"})
        assert remote.profile == "sandbox"
        assert "remote: credentials, instance_profile no longer used" in capsys.readouterr().err
        with pytest.raises(ValueError, match="remote: unknown keys nope"):
            parse_remote({"nope": 1})


class TestDirect:
    def test_a_d_suffix_is_no_profile(self):
        with pytest.raises(ValueError, match="not a valid profile name"):
            parse_permission_arg("acme-dev/d")

