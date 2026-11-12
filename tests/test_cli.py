"""Argument handling and command dispatch."""

import builtins
from pathlib import Path
from types import SimpleNamespace

import pytest

from cactus import cli
from cactus.config import DEFAULT_SESSION_POLICY_ARN, OwnRole, PoliciesConfig, PolicyRule, PolicySpec
from cactus.cli import agent_args, build_parser, main, normalize_argv, resolve_workspace, wants_no_aws
from cactus.session import SessionError

REAL_SHELL_BOX = cli.container_shell_box  # before the autouse fixture below stubs it

@pytest.fixture(autouse=True)
def no_container_lookup(monkeypatch):
    """--ide none prints the shell command from the container's id; the fake sessions have none."""
    monkeypatch.setattr(cli, "container_shell_box", lambda session: "")


class TestArgv:
    def test_shorthand_start(self):
        assert normalize_argv(["~/p"]) == ["start", "~/p"]
        assert normalize_argv(["~/p", "--ide", "none"]) == ["start", "~/p", "--ide", "none"]

    def test_shorthand_with_options_before_the_workspace(self):
        argv = ["-a", "false", "-p", "default=poweruser", "-p", "acme-test-org=readonly", "~/p"]
        assert normalize_argv(argv) == ["start", *argv]
        argv = ["--config", "cfg.yaml", "-y", "~/p", "--ide", "none"]
        assert normalize_argv(argv) == ["start", *argv]
        args = build_parser().parse_args(normalize_argv(["-a", "false", "-p", "x=poweruser", "-y", "ws", "--ide", "none"]))
        assert (args.command, args.workspace, args.ask_access, args.permission, args.yes, args.ide) == (
            "start", "ws", False, ["x=poweruser"], True, ["none"],
        )

    def test_a_value_named_like_a_command_is_not_the_command(self):
        assert normalize_argv(["--set", "report", "~/proj"]) == ["start", "--set", "report", "~/proj"]
        assert normalize_argv(["--git", "stop", "~/proj"]) == ["start", "--git", "stop", "~/proj"]
        assert normalize_argv(["--scan", "report", "~/proj"]) == ["start", "--scan", "report", "~/proj"]

    def test_value_options_do_not_hide_an_explicit_command(self):
        assert normalize_argv(["-p", "dev", "stop", "~/p"]) == ["-p", "dev", "stop", "~/p"]
        assert normalize_argv(["-c", "cfg", "scan"]) == ["-c", "cfg", "scan"]

    def test_report_is_no_command(self):
        """`report`, the earlier name of `scan`, is no longer a command: it reads as a workspace."""
        assert normalize_argv(["report", "cactus-abc"]) == ["start", "report", "cactus-abc"]

    def test_only_start_options_imply_start(self):
        assert normalize_argv(["-a", "false"]) == ["start", "-a", "false"]
        with pytest.raises(SystemExit):  # "workspace required", not "invalid command"
            build_parser().parse_args(normalize_argv(["-a", "false"]))

    def test_explicit_commands_untouched(self):
        for argv in (["start", "x"], ["setup"], ["stop", "x"], ["scan"], ["--help"], ["-h"], [], ["start", "-a", "false", "x"]):
            assert normalize_argv(argv) == argv

    def test_start_options(self):
        args = build_parser().parse_args(
            ["start", "ws", "-c", "cfg.yaml", "-p", "prof", "-p", "dev-*=poweruser", "-r", "Role", "-r", "prod-*=Other",
             "--region", "eu-west-1", "--policy-file", "p.json", "-y", "--ide", "none", "--egress", "allowlist"]
        )
        assert args.egress == ["allowlist"]  # KEY=VALUE items, read by grouped_options
        assert (str(args.config), args.permission, args.role, args.region, args.ide) == (
            "cfg.yaml", ["prof", "dev-*=poweruser"], ["Role", "prod-*=Other"], "eu-west-1", ["none"],
        )
        assert (args.policy_file, args.yes) == (["p.json"], True)

    def test_removed_flags(self):
        for argv in (["start", "ws", "--policy", "X"], ["start", "ws", "--profile", "p"],
                     ["start", "ws", "--sandbox-context"], ["start", "ws", "--permission-requests"],
                     ["start", "ws", "--cactus-perm", "true"], ["start", "ws", "--claude-cli"],
                     ["start", "ws", "--no-aws"], ["start", "ws", "--token-budget", "5"],
                     ["start", "ws", "--git-token", "github.com"], ["start", "ws", "-e", "x.y"], ["start", "ws", "-t", "jq"],
                     ["start", "ws", "--report-after", "5"], ["start", "ws", "--monitor-every", "5"],
                     ["start", "ws", "--no-ide"], ["start", "ws", "--attach", "ssh"], ["start", "ws", "--direct"],
                     ["start", "ws", "-x", "true"], ["start", "ws", "--task-file", "t.md"], ["continue", "r1"],
                     ["resume", "ws"], ["channel", "setup"], ["update"]):
            with pytest.raises(SystemExit):
                build_parser().parse_args(argv)

    def test_help_shows_the_permission_form(self, capsys):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["start", "--help"])
        out = " ".join(capsys.readouterr().out.split())  # the manual wraps lines
        assert "-p, --permission PROFILE[:ROLE][=POLICY][/n[@SOURCE]]" in out
        assert "-p dev=poweruser -p prod" in out
        assert "permission level" not in out

    def test_scan_options(self):
        args = build_parser().parse_args(["scan", "cactus-abc", "--no-analysis", "--build"])
        assert (args.session_id, args.no_analysis, args.build) == ("cactus-abc", True, True)
        assert build_parser().parse_args(["scan"]).session_id is None

    def test_help_lists_the_commands_in_order(self, capsys):
        assert main(["--help"]) == 0
        out = capsys.readouterr().out
        assert out.index("start <workspace>") < out.index("stop <workspace>") < out.index("scan [<session id>]") \
            < out.index("setup [<file>|remote|channel]") < out.index("settings [KEY[=VALUE]]")
        commands = out.split("commands:")[1]
        assert "report" not in commands and "continue <" not in commands and "update" not in commands
        assert "devcontainer" not in out and "in a container with temporary, restricted AWS credentials." in out
        assert "rotated" not in out
        assert out.index("stop <workspace>") < out.index("status ") < out.index("shell <workspace>")

    def test_start_help_lists_the_short_options_first(self, capsys):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["start", "-h"])
        out = capsys.readouterr().out
        options = out.split("OPTIONS")[1].split("\n\n")[0]
        assert options.index("-y, --yes") < options.index("--agent")
        assert "    -p, --permission PROFILE[:ROLE][=POLICY][/n[@SOURCE]]\n        host AWS profile" in options  # once
        assert "-n, --no-role [direct]" in options

    def test_a_manual_piped_is_plain_text(self, capsys):
        """Not a terminal (capsys): no pager, no bold, the man page's sections."""
        for command in ("start", "stop", "schedule", "scan", "setup", "settings"):
            with pytest.raises(SystemExit):
                build_parser().parse_args([command, "-h"])
            out = capsys.readouterr().out
            assert "\033[" not in out
            assert out.startswith(f"NAME\n    cactus {command} - ")
            assert out.index("SYNOPSIS") < out.index("OPTIONS") and "    -h, --help\n        this manual" in out

    def test_a_manual_taller_than_the_terminal_goes_through_the_pager(self, monkeypatch):
        paged = []
        monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(cli.shutil, "get_terminal_size", lambda *a: __import__("os").terminal_size((80, 10)))
        monkeypatch.setattr(cli.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setenv("PAGER", "less")
        monkeypatch.delenv("LESS", raising=False)
        monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: paged.append((cmd, kw["input"], kw["env"]["LESS"])))
        cli.show_page("line\n" * 30)
        assert paged and paged[0][0] == ["less"] and paged[0][2] == "FRX"
        paged.clear()
        monkeypatch.setenv("PAGER", "more")
        cli.show_page("\033[1mNAME\033[0m\n" * 30)  # another pager: the bold left out
        assert paged[0][0] == ["more"] and "\033" not in paged[0][1]

    def test_no_role_takes_direct_only(self):
        """-n takes a value only when it is `direct`: the workspace after it stays the workspace."""
        parse = lambda argv: build_parser().parse_args(normalize_argv(argv))  # noqa: E731
        assert (parse(["-n", "~/p"]).workspace, parse(["-n", "~/p"]).no_role) == ("~/p", "role")
        assert (parse(["-n", "direct", "~/p"]).workspace, parse(["-n", "direct", "~/p"]).no_role) == ("~/p", "direct")
        assert parse(["~/p", "--no-role"]).no_role == "role"
        assert parse(["~/p", "-p", "dev", "-n", "direct", "-y"]).no_role == "direct"
        assert parse(["~/p"]).no_role is None
        assert normalize_argv(["stop", "-n"]) == ["stop", "-n"]  # another command's arguments are left alone


class TestNoAws:
    """`-p none` (and --no-aws): a session with no AWS credentials at all."""

    @pytest.mark.parametrize("token", ["none", "null", "no", "off", "-", "NONE", " None "])
    def test_tokens(self, token):
        assert wants_no_aws([token], False) is True

    def test_flag(self):
        assert wants_no_aws([], True) is True

    def test_real_profiles_are_not_no_aws(self):
        assert wants_no_aws(["dev", "prod-*=readonly"], False) is False

    def test_cannot_be_mixed_with_a_profile(self):
        with pytest.raises(ValueError, match="cannot be combined"):
            wants_no_aws(["none", "dev"], False)

    def test_start_passes_empty_profiles_and_records_the_option(self, monkeypatch, tmp_path):
        """[] must reach the config as a real override, or the config file's profiles would win."""
        seen = {}

        class FakeSession:
            def __init__(self, config, workspace, options=None, **kwargs):
                seen["profiles"] = config.profiles
                seen["no_aws"] = config.no_aws
                seen["options"] = options

            def start(self):
                pass

            def wait(self):
                pass

            def stop(self):
                pass

        monkeypatch.setattr(cli, "Session", FakeSession)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("profiles: [from-file]\n")
        assert main(["start", str(tmp_path), "-c", str(cfg), "-p", "none", "--ide", "none", "-y"]) == 0
        assert seen["profiles"] == [] and seen["no_aws"] is True
        assert seen["options"]["no_aws"] is True

    def test_start_takes_the_budget_flags(self, monkeypatch, tmp_path):
        seen = {}

        class FakeSession:
            def __init__(self, config, workspace, options=None, **kwargs):
                seen.update(budget=config.budget, options=options)

            def start(self):
                pass

            def wait(self):
                pass

            def stop(self):
                pass

        monkeypatch.setattr(cli, "Session", FakeSession)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("budget: {agent_tokens: 9000, enforce: true}\n")
        assert main(["start", str(tmp_path), "-c", str(cfg), "-b", "aws=2.5", "--budget", "tokens=0",
                     "--ide", "none", "-y"]) == 0
        assert (seen["budget"].agent_tokens, seen["budget"].aws_usd, seen["budget"].enforce) == (None, 2.5, True)
        assert seen["options"]["aws_budget"] == 2.5 and seen["options"]["token_budget"] == 0

    def test_mixing_is_reported_as_an_error(self, monkeypatch, tmp_path, capsys):
        assert main(["start", str(tmp_path), "-p", "none", "-p", "dev", "-y"]) == 1
        assert "cannot be combined" in capsys.readouterr().err


class TestOrg:
    """`--org`: the organization laid over the main config, else the one Settings selects."""

    def test_empty_means_the_main_config_whatever_settings_select(self):
        """The Web UI's "Main config only" prints `--org ''`: it must not fall back to Settings' choice."""
        from cactus.config import write_active_org

        write_active_org("acme")
        parse = build_parser().parse_args
        assert cli.selected_org(parse(["start", "/w"])) == "acme"
        assert cli.selected_org(parse(["start", "--org", "", "/w"])) is None
        assert cli.selected_org(parse(["start", "--org", "beta", "/w"])) == "beta"


class TestResolveWorkspace:
    def test_existing_dir(self, tmp_path):
        assert resolve_workspace(str(tmp_path)) == tmp_path.resolve()

    def test_missing_dir_is_an_error(self, tmp_path):
        with pytest.raises(ValueError, match="does not exist"):
            resolve_workspace(str(tmp_path / "nope"))
        assert not (tmp_path / "nope").exists()

    def test_missing_dir_is_created_after_confirmation(self, tmp_path, monkeypatch, capsys):
        """A new project: `cactus ~/new-thing` asks, then creates it."""
        target = tmp_path / "new" / "project"
        prompts = []
        monkeypatch.setattr(builtins, "input", lambda prompt: prompts.append(prompt) or "y")
        assert resolve_workspace(str(target), create=True) == target.resolve()
        assert target.is_dir()
        assert "does not exist. Create it?" in prompts[0] and str(target.resolve()) in prompts[0]
        assert "Created workspace directory" in capsys.readouterr().out

    def test_declined_or_no_terminal_does_not_create(self, tmp_path, monkeypatch):
        target = tmp_path / "nope"
        monkeypatch.setattr(builtins, "input", lambda _prompt: "n")
        with pytest.raises(ValueError, match="does not exist"):
            resolve_workspace(str(target), create=True)
        assert not target.exists()

        def eof(_prompt):
            raise EOFError

        monkeypatch.setattr(builtins, "input", eof)
        with pytest.raises(ValueError, match="pass --yes"):
            resolve_workspace(str(target), create=True)
        assert not target.exists()

    def test_yes_skips_the_question(self, tmp_path, monkeypatch):
        monkeypatch.setattr(builtins, "input", lambda _prompt: pytest.fail("must not ask"))
        target = tmp_path / "new"
        assert resolve_workspace(str(target), create=True, assume_yes=True) == target.resolve()
        assert target.is_dir()

    def test_file_is_an_error(self, tmp_path):
        (tmp_path / "f").write_text("")
        with pytest.raises(ValueError, match="not a directory"):
            resolve_workspace(str(tmp_path / "f"))
        with pytest.raises(ValueError, match="not a directory"):
            resolve_workspace(str(tmp_path / "f"), create=True, assume_yes=True)

    def test_uncreatable_dir_is_an_error(self, tmp_path):
        (tmp_path / "f").write_text("")
        with pytest.raises(ValueError, match="cannot create workspace"):
            resolve_workspace(str(tmp_path / "f" / "child"), create=True, assume_yes=True)


class TestCommands:
    def test_start_runs_the_lifecycle_and_always_stops(self, monkeypatch, tmp_path):
        events = []

        class FakeSession:
            def __init__(self, config, workspace, launch_ide=True, assume_yes=False, config_path=None, options=None):
                events.append(("init", config.profiles, workspace, launch_ide, assume_yes))
                events.append(("policies", config.policies))
                events.append(("options", options))

            def start(self):
                events.append("start")

            def wait(self):
                events.append("wait")
                raise KeyboardInterrupt

            def stop(self):
                events.append("stop")

        monkeypatch.setattr(cli, "Session", FakeSession)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("source_profile: file-profile\n")

        with pytest.raises(KeyboardInterrupt):
            main(["start", str(tmp_path), "-c", str(cfg), "-p", "cli-profile", "-p", "dev-*=poweruser", "--ide", "none", "-y",
                  "--policy-file", "extra.json"])

        assert events == [
            ("init", ["cli-profile", "dev-*"], str(tmp_path.resolve()), False, True),
            ("policies", PoliciesConfig(
                rules=[PolicyRule(match=["dev-*"], spec=PolicySpec(managed=["poweruser"]))],
                inline_overrides={"*": Path("extra.json")},
            )),
            # The record kept in meta.json for "start again": the flags as given, config file included
            ("options", {"workspace": str(tmp_path.resolve()), "launch_ide": False, "config_path": str(cfg),
                         "permissions": ["cli-profile", "dev-*=poweruser"], "policy_files": ["extra.json"]}),
            "start", "wait", "stop",
        ]

    def test_start_creates_a_missing_workspace(self, monkeypatch, tmp_path):
        seen = []

        class FakeSession:
            def __init__(self, config, workspace, **kwargs):
                seen.append(workspace)

            def start(self):
                pass

            def wait(self):
                pass

            def stop(self):
                pass

        monkeypatch.setattr(cli, "Session", FakeSession)
        target = tmp_path / "brand-new"
        monkeypatch.setattr(builtins, "input", lambda _prompt: "y")
        assert main(["start", str(target), "--ide", "none"]) == 0
        assert target.is_dir()
        assert seen == [str(target.resolve())]

    def test_start_declined_workspace_creates_nothing(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(cli, "Session", lambda *a, **k: pytest.fail("Session must not be created"))
        monkeypatch.setattr(builtins, "input", lambda _prompt: "")
        target = tmp_path / "brand-new"
        assert main(["start", str(target), "--ide", "none"]) == 1
        assert "does not exist" in capsys.readouterr().err
        assert not target.exists()

    def test_stop_does_not_create_a_workspace(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(cli, "stop_workspace", lambda ws: pytest.fail("must not be reached"))
        assert main(["stop", str(tmp_path / "nope")]) == 1
        assert "does not exist" in capsys.readouterr().err
        assert not (tmp_path / "nope").exists()

    def test_role_flags_reach_the_config(self, monkeypatch, tmp_path):
        """-r is the IAM role of every profile; -p PROFILE:NAME one profile's, before the file's roles."""
        configs = []

        class FakeSession:
            def __init__(self, config, workspace, **kwargs):
                configs.append(config)

            def start(self):
                raise SessionError("stop here")

            def stop(self):
                pass

        monkeypatch.setattr(cli, "Session", FakeSession)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("role_name: FileRole\nroles:\n  'prod-*': FileProdRole\n  sandbox: FileSandboxRole\n")

        assert main(["start", str(tmp_path), "-c", str(cfg), "-r", "CliRole", "-p", "prod-*:CliProdRole", "-p", "dev-*:CliDevRole"]) == 1
        config = configs[0]
        assert config.role_name == "CliRole"
        assert config.roles == {"prod-*": "CliProdRole", "dev-*": "CliDevRole", "sandbox": "FileSandboxRole"}
        assert config.role_for("prod-a") == "CliProdRole"
        assert config.role_for("sandbox") == "FileSandboxRole"
        assert config.role_for("other") == "CliRole"

    def test_ask_access_and_cli_flags_reach_the_config(self, monkeypatch, tmp_path):
        configs = []

        class FakeSession:
            def __init__(self, config, workspace, **kwargs):
                configs.append(config)

            def start(self):
                raise SessionError("stop here")

            def stop(self):
                pass

        monkeypatch.setattr(cli, "Session", FakeSession)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("ask_access: false\n")

        main(["start", str(tmp_path)])
        assert configs[-1].ask_access  # on by default
        main(["start", str(tmp_path), "-c", str(cfg)])
        assert not configs[-1].ask_access  # the file
        main(["start", str(tmp_path), "-c", str(cfg), "--ask-access", "true"])
        assert configs[-1].ask_access  # the flag wins
        main(["start", str(tmp_path), "-a", "False"])
        assert not configs[-1].ask_access

        # agent_cli is config-only: it is baked into the tools image.
        assert not configs[-1].agent_cli
        cli_cfg = tmp_path / "cli.yaml"
        cli_cfg.write_text("agent_cli: true\n")
        main(["start", str(tmp_path), "-c", str(cli_cfg)])
        assert configs[-1].agent_cli

    def test_escalation_guard_extension_and_tool_flags_reach_the_config(self, monkeypatch, tmp_path, capsys):
        configs = []

        class FakeSession:
            def __init__(self, config, workspace, **kwargs):
                configs.append(config)

            def start(self):
                raise SessionError("stop here")

            def stop(self):
                pass

        monkeypatch.setattr(cli, "Session", FakeSession)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("escalation_guard: low\ntools: [jq]\nextensions: [ms-python.python]\n")

        assert normalize_argv(["-g", "medium", "-w", "ext=x.y,tool=jq", str(tmp_path)]) == \
            ["start", "-g", "medium", "-w", "ext=x.y,tool=jq", str(tmp_path)]
        main(["start", str(tmp_path), "-c", str(cfg)])
        assert configs[-1].escalation_guard.session_level == "low"
        main(["start", str(tmp_path), "-c", str(cfg), "--escalation-guard", "off", "-w", "ext=hashicorp.terraform", "--with", "tool=ripgrep"])
        assert configs[-1].escalation_guard.session_level == "off"
        assert configs[-1].extensions == ["ms-python.python", "hashicorp.terraform"]  # added to the file's
        assert configs[-1].tools == ["jq", "ripgrep"]
        assert build_parser().parse_args(["start", "ws", "-g", "high"]).escalation_guard == "high"
        args = build_parser().parse_args(["start", "ws", "--agent", "claude-code", "--agent", "codex"])
        assert agent_args(args.agent) == ["claude-code", "codex"]
        assert agent_args(build_parser().parse_args(["start", "ws", "--agent", "codex, claude-code"]).agent) == \
            ["codex", "claude-code"]
        assert agent_args(build_parser().parse_args(["start", "ws"]).agent) is None
        assert build_parser().parse_args(["start", "ws", "--ide", "cursor,attach=dev-container"]).ide == \
            ["cursor,attach=dev-container"]
        assert build_parser().parse_args(["start", "ws"]).ide is None
        assert main(["start", str(tmp_path), "--ide", "attach=tunnel"]) == 1
        assert "--ide attach='tunnel': expected ssh, dev-container" in capsys.readouterr().err
        assert main(["start", str(tmp_path), "--ide", "emacs"]) == 1
        assert "--ide 'emacs': expected vscode, cursor, kiro, none or KEY=VALUE (attach)" in capsys.readouterr().err
        with pytest.raises(SystemExit):
            build_parser().parse_args(["start", "ws", "-g", "extreme"])
        assert main(["start", str(tmp_path), "-w", "tool=Not a package"]) == 1
        assert "not a valid package name" in capsys.readouterr().err

    def test_exfiltration_guard_flag_reaches_the_config_and_the_record(self, monkeypatch, tmp_path, capsys):
        seen = []

        class FakeSession:
            def __init__(self, config, workspace, **kwargs):
                seen.append((config, kwargs["options"]))

            def start(self):
                raise SessionError("stop here")

            def stop(self):
                pass

        monkeypatch.setattr(cli, "Session", FakeSession)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("egress: {exfiltration_guard: org}\n")
        main(["start", str(tmp_path), "-c", str(cfg)])
        assert seen[-1][0].exfiltration_guard == "org" and "exfiltration_guard" not in seen[-1][1]
        main(["start", str(tmp_path), "-c", str(cfg), "--egress", "exfiltration=off"])
        assert seen[-1][0].exfiltration_guard == "off" and seen[-1][1]["exfiltration_guard"] == "off"
        plain = tmp_path / "plain.yaml"
        plain.write_text("region: eu-west-1\n")
        main(["start", str(tmp_path), "-c", str(plain), "--egress", "allowlist,exfiltration=account"])
        assert seen[-1][0].exfiltration_guard == "account" and seen[-1][1]["exfiltration_guard"] == "account"
        assert seen[-1][1]["egress"] == "allowlist"
        assert main(["start", str(tmp_path), "--egress", "exfiltration=maybe"]) == 1
        assert "--egress exfiltration='maybe': expected off, org, account" in capsys.readouterr().err

    def test_set_and_git_token_reach_the_config_and_the_record(self, monkeypatch, tmp_path, capsys):
        seen = []

        class FakeSession:
            def __init__(self, config, workspace, **kwargs):
                seen.append((config, kwargs["options"]))

            def start(self):
                raise SessionError("stop here")

            def stop(self):
                pass

        monkeypatch.setattr(cli, "Session", FakeSession)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("egress: allowlist\ngit:\n  credentials:\n"
                       f"    - {{host: github.com, token_file: {tmp_path / 'gh.token'}}}\n"
                       f"    - {{host: gitlab.example.com, token_file: {tmp_path / 'gl.token'}}}\n")
        main(["start", str(tmp_path), "-c", str(cfg), "--set", "egress.deny+=pypi.org", "-s", "egress.packages=false",
              "--git", "token=GitHub.com"])
        config, options = seen[-1]
        assert config.egress.deny == ["pypi.org"] and config.egress.packages is False
        assert config.git.hosts == ["github.com"] and "gitlab.example.com" in config.egress.allow
        assert options["settings"] == ["egress.deny+=pypi.org", "egress.packages=false"]
        assert options["git_credentials"] == ["github.com"]
        main(["start", str(tmp_path), "-c", str(cfg), "--git", "token=none"])
        assert seen[-1][0].git.credentials == [] and seen[-1][1]["git_credentials"] == []
        assert main(["start", str(tmp_path), "-c", str(cfg), "--git", "token=bitbucket.org"]) == 1
        assert "no token for bitbucket.org" in capsys.readouterr().err
        assert main(["start", str(tmp_path), "-c", str(cfg), "--set", "egress.deny+=https://x/"]) == 1
        assert "is not a host name" in capsys.readouterr().err

    def test_grouped_options_reach_the_config_and_the_record(self, monkeypatch, tmp_path):
        """--egress, --git and --scan items: the Web UI's option names in the record, other keys as --set."""
        seen = []

        class FakeSession:
            def __init__(self, config, workspace, **kwargs):
                seen.append((config, kwargs["options"]))

            def start(self):
                raise SessionError("stop here")

            def stop(self):
                pass

        monkeypatch.setattr(cli, "Session", FakeSession)
        key = tmp_path / "id_ed25519"
        cfg = tmp_path / "c.yaml"
        cfg.write_text(f"egress: {{allow: [a.example.com]}}\ngit:\n  ssh_key: {key}\n")
        main(["start", str(tmp_path), "-c", str(cfg),
              "--egress", "allowlist,allow=b.example.com,packages=false", "--egress", "analysis=false",
              "--git", "identity=Ada Lovelace <ada@example.com>,ssh_key=false,host_config=pull.rebase",
              "--git", "clone=true,push_branches=fix/*",
              "--scan", "after=5,every=15,level=low", "-b", "enforce=true"])
        config, options = seen[-1]
        assert (config.egress.mode, config.egress.allow, config.egress.packages, config.egress.analysis) == (
            "allowlist", ["a.example.com", "b.example.com"], False, False)
        assert (config.git.name, config.git.email, config.git.ssh_key, config.git.host_config) == (
            "Ada Lovelace", "ada@example.com", None, ["pull.rebase"])
        assert (config.analysis.auto_minutes, config.analysis.monitor_minutes, config.analysis.level) == (5, 15, "low")
        assert config.budget.enforce is True
        assert (config.git.clone, config.git.push_branches) == (True, ["fix/*"])
        assert {k: options[k] for k in ("egress", "egress_allow", "egress_packages", "git_identity", "git_ssh_key",
                                        "git_host_config", "git_clone", "git_push_branches", "report_after",
                                        "monitor_every", "settings")} == {
            "egress": "allowlist", "egress_allow": ["b.example.com"], "egress_packages": False,
            "git_identity": {"name": "Ada Lovelace", "email": "ada@example.com"}, "git_ssh_key": False,
            "git_host_config": ["pull.rebase"], "git_clone": True, "git_push_branches": ["fix/*"],
            "report_after": 5, "monitor_every": 15,
            "settings": ["budget.enforce=true", "egress.analysis=false", "analysis.level=low"],
        }

    @pytest.mark.parametrize("argv, message", [
        (["--egress", "closed"], "expected open, allowlist or KEY=VALUE"),
        (["-b", "tokens=many"], "expected a number"),
        (["--git", "identity=Ada"], "'Name <email>'"),
        (["-w", "image=x"], "the keys are tool, ext"),
        (["--egress", "packages=maybe"], "expected true or false"),
        (["--git", "clone=maybe"], "expected true or false"),
        (["--git", "token="], "the value is empty"),
        (["--scan", "every=3"], "analysis.monitor_minutes"),
    ])
    def test_grouped_options_refuse_bad_items_before_creating_the_workspace(self, monkeypatch, tmp_path, capsys,
                                                                             argv, message):
        monkeypatch.setattr(cli, "Session", lambda *a, **k: pytest.fail("Session must not be created"))
        monkeypatch.setattr(builtins, "input", lambda _prompt: "y")
        assert main(["start", str(tmp_path / "new"), *argv]) == 1
        assert message in capsys.readouterr().err
        assert message == "analysis.monitor_minutes" or not (tmp_path / "new").exists()

    def test_ask_access_needs_true_or_false(self):
        for argv in (["start", "ws", "--ask-access"], ["start", "ws", "--ask-access", "maybe"]):
            with pytest.raises(SystemExit):
                build_parser().parse_args(argv)
        for value, expected in (("yes", True), ("0", False), ("ON", True)):
            assert build_parser().parse_args(["start", "ws", "--ask-access", value]).ask_access is expected

    def test_per_profile_policy_flags(self, monkeypatch, tmp_path):
        configs = []

        class FakeSession:
            def __init__(self, config, workspace, **kwargs):
                configs.append(config)

            def start(self):
                raise SessionError("stop here")

            def stop(self):
                pass

        monkeypatch.setattr(cli, "Session", FakeSession)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("policies:\n  rules:\n    - match: 'prod-*'\n      managed: [FileProd]\n")

        # `-p PROFILE=POLICY` goes in front of the file's rules; `-p PROFILE` alone keeps the file's mapping.
        assert main(["start", str(tmp_path), "-c", str(cfg), "-p", "dev-*=PowerUserAccess", "-p", "prod-a", "-p", "sandbox"]) == 1
        config = configs[-1]
        assert config.profiles == ["dev-*", "prod-a", "sandbox"]
        assert [(r.match, r.spec.managed) for r in config.policies.rules] == [(["dev-*"], ["PowerUserAccess"]), (["prod-*"], ["FileProd"])]
        assert config.policies.default == PolicySpec(managed=[DEFAULT_SESSION_POLICY_ARN])
        assert config.policies.inline_overrides == {}

        # --policy-file is laid over whatever the profile gets.
        assert main(["start", str(tmp_path), "-c", str(cfg), "-p", "dev", "--policy-file", "dev=extra.json", "--policy-file", "all.json"]) == 1
        assert configs[-1].policies.inline_overrides == {"dev": Path("extra.json"), "*": Path("all.json")}
        assert configs[-1].policies.rules == configs[-1].policies.rules[:1]  # only the file's rule

    def test_start_rejects_bad_permission_flag(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(cli, "Session", lambda *a, **k: pytest.fail("Session must not be created"))
        assert main(["start", str(tmp_path), "-p", "dev=bad;name"]) == 1
        assert "-p dev=" in capsys.readouterr().err
        assert main(["start", str(tmp_path), "-p", "../evil=readonly"]) == 1
        assert "not a valid profile name" in capsys.readouterr().err

    def test_start_rejects_bad_role_flag(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(cli, "Session", lambda *a, **k: pytest.fail("Session must not be created"))
        assert main(["start", str(tmp_path), "-r", "bad/role"]) == 1
        assert "--role" in capsys.readouterr().err
        assert main(["start", str(tmp_path), "-r", "A", "-r", "B"]) == 1
        assert "-p PROFILE:NAME" in capsys.readouterr().err

    def test_start_roles_from_p_and_n(self, monkeypatch, tmp_path):
        """-p PROFILE:ROLE names that profile's role, /n and -n its own role; all recorded for Start again."""
        seen = []

        class FakeSession:
            def __init__(self, config, workspace, launch_ide=True, assume_yes=False, config_path=None, options=None):
                seen.append((config, options))

            def start(self):
                pass

            def wait(self):
                pass

            def stop(self):
                pass

        monkeypatch.setattr(cli, "Session", FakeSession)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("roles: {other: FileRole}\n")
        assert main(["start", str(tmp_path), "-c", str(cfg), "-y", "--ide", "none",
                     "-p", "dev:TeamRole=readonly", "-p", "mgmt=readonly/n", "-p", "sbx/n", "-r", "Everyone"]) == 0
        config, options = seen.pop()
        assert config.profiles == ["dev", "mgmt", "sbx"]
        assert config.role_name == "Everyone" and config.role_for("dev") == "TeamRole"
        assert config.role_for("other") == "FileRole"
        assert config.no_role == [OwnRole("mgmt"), OwnRole("sbx")]
        assert config.uses_profile_role("mgmt") and not config.uses_profile_role("dev")
        assert config.policies.rules[0].match == ["dev"] and config.policies.rules[1].match == ["mgmt"]
        assert options["permissions"] == ["dev:TeamRole=readonly", "mgmt=readonly/n", "sbx/n"]

        assert main(["start", str(tmp_path), "-y", "--ide", "none", "-p", "a", "-p", "b=readonly", "-n"]) == 0
        config, options = seen.pop()
        assert config.no_role == [OwnRole("*")] and config.uses_profile_role("b") and options["no_role"] is True

        assert main(["start", str(tmp_path), "-y", "--ide", "none", "-p", "acme-*:OrgRole=readonly/n@acme-mgmt"]) == 0
        config, options = seen.pop()
        assert config.own_role("acme-dev") == OwnRole("acme-*", "OrgRole", "acme-mgmt") and config.roles == {}
        assert options["permissions"] == ["acme-*:OrgRole=readonly/n@acme-mgmt"]

    def test_start_refuses_a_role_with_no_role(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(cli, "Session", lambda *a, **k: pytest.fail("Session must not be created"))
        assert main(["start", str(tmp_path), "-p", "dev/n@acme-*"]) == 1
        assert "not a host profile name" in capsys.readouterr().err
        assert main(["start", str(tmp_path), "-p", "dev", "-r", "Role", "-n"]) == 1
        assert "every profile on its own role (no_role)" in capsys.readouterr().err
        assert main(["start", str(tmp_path), "-p", "dev:Role", "-p", "dev:Other"]) == 1
        assert "two roles" in capsys.readouterr().err

    def test_start_direct(self, monkeypatch, tmp_path, capsys):
        """-p PROFILE/d and -n direct: the profiles' own credentials; a role or policy with them is refused."""
        seen = []

        class FakeSession:
            def __init__(self, config, workspace, launch_ide=True, assume_yes=False, config_path=None, options=None):
                seen.append((config, options))

            def start(self):
                pass

            def wait(self):
                pass

            def stop(self):
                pass

        monkeypatch.setattr(cli, "Session", FakeSession)
        assert main(["start", str(tmp_path), "-y", "--ide", "none", "-p", "acme-dev/d", "-p", "dev=readonly"]) == 0
        config, options = seen.pop()
        assert config.profiles == ["acme-dev", "dev"] and config.direct == ["acme-dev"]
        assert config.is_direct("acme-dev") and not config.is_direct("dev")
        assert options["permissions"] == ["acme-dev/d", "dev=readonly"] and "direct" not in options
        assert main(["start", "-n", "direct", str(tmp_path), "-y", "--ide", "none", "-p", "a"]) == 0
        config, options = seen.pop()
        assert config.direct == ["*"] and options["no_role"] == "direct"
        assert main(["start", str(tmp_path), "-p", "dev=readonly", "-n", "direct"]) == 1
        assert "gives every profile its own credentials" in capsys.readouterr().err
        assert main(["start", str(tmp_path), "-p", "dev=readonly/d"]) == 1
        assert "/d alone" in capsys.readouterr().err

    def test_start_reports_session_errors_and_cleans_up(self, monkeypatch, tmp_path, capsys):
        events = []

        class FakeSession:
            def __init__(self, *a, **k):
                pass

            def start(self):
                raise SessionError("your AWS SSO session has expired")

            def stop(self):
                events.append("stop")

        monkeypatch.setattr(cli, "Session", FakeSession)
        assert main(["start", str(tmp_path)]) == 1
        assert "SSO session has expired" in capsys.readouterr().err
        assert events == ["stop"]

    def test_start_rejects_bad_config_before_touching_aws(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(cli, "Session", lambda *a, **k: pytest.fail("Session must not be created"))
        assert main(["start", str(tmp_path), "-p", "../evil"]) == 1
        assert "not a valid profile name" in capsys.readouterr().err

    def test_stop_dispatches(self, monkeypatch, tmp_path):
        seen = []
        monkeypatch.setattr(cli, "stop_workspace", lambda ws: seen.append(ws) or True)
        assert main(["stop", str(tmp_path)]) == 0
        assert seen == [str(tmp_path.resolve())]

    def test_stop_stops_a_local_session_before_a_remote_one(self, monkeypatch, tmp_path, capsys):
        """CORE-4: a live local session on the workspace is the one stopped; the remote one by its id."""
        import json
        import os

        from cactus import remote
        from cactus.config import Layout
        from cactus.devcontainer import workspace_hash

        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")  # never the real ~/.cactus
        layout = Layout()
        workspace = str(tmp_path.resolve())
        remote.RemoteState(id="r20300101-000000-abcdef", workspace=workspace, ws_hash="h", profile="sandbox",
                           region="eu-west-1", status="launched", instance_id="i-0123456789abcdef0").save(layout)
        monkeypatch.setattr(remote, "fetch", lambda *a, **kw: pytest.fail("the remote session must not be fetched"))
        seen = []
        monkeypatch.setattr(cli, "stop_workspace", lambda ws: seen.append(ws) or True)
        active = layout.active_file(workspace_hash(workspace))
        active.parent.mkdir(parents=True, exist_ok=True)
        active.write_text(json.dumps({"session_id": "cactus-abc", "pid": os.getpid()}))
        assert main(["stop", workspace]) == 0
        assert seen == [workspace] and "cactus stop r20300101-000000-abcdef" in capsys.readouterr().out
        active.unlink()
        fetched = []
        monkeypatch.setattr(remote, "fetch", lambda layout, remote_id, assume_yes: fetched.append(remote_id))
        assert main(["stop", workspace]) == 0 and fetched == ["r20300101-000000-abcdef"]

    def test_continue_stops_the_local_session_only_after_the_yes(self, monkeypatch, tmp_path):
        """CORE-3: launch runs the plan's checks and asks first; the stop is its carry_on."""
        from cactus import remote

        stopped = []
        monkeypatch.setattr(cli, "stop_workspace", lambda ws, layout=None: stopped.append(ws) or True)
        monkeypatch.setattr(remote, "find_handoff", lambda *a: remote.Handoff("claude-code", "0" * 36, []))
        calls = []

        def fake_launch(config, layout, workspace, task, options, confirm_send, carry_on=None, **kw):
            calls.append((stopped[:], carry_on is not None))
            raise remote.RemoteError("aborted by the user")
        monkeypatch.setattr(remote, "launch", fake_launch)
        from cactus.config import Layout
        from cactus.devcontainer import workspace_hash

        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")  # never the real ~/.cactus
        layout_active = Layout().active_file(workspace_hash(str(tmp_path.resolve())))
        layout_active.parent.mkdir(parents=True, exist_ok=True)
        layout_active.write_text("{}")
        assert main(["start", str(tmp_path), "--remote", "--task", "go on", "--continue", "--agent", "claude-code"]) == 1
        assert calls == [([], True)] and stopped == []

    def test_stop_without_session_fails(self, monkeypatch, tmp_path):
        monkeypatch.setattr(cli, "stop_workspace", lambda ws: False)
        assert main(["stop", str(tmp_path)]) == 1

    def test_scan_without_id_lists_sessions(self, monkeypatch, tmp_path, capsys):
        from cactus.session import SessionMetadata, save_metadata

        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        assert main(["scan"]) == 1
        assert "No sessions" in capsys.readouterr().out

        session_dir = tmp_path / ".cactus" / "sessions" / "cactus-abc"
        save_metadata(SessionMetadata("cactus-abc", "2024-01-01T00:00:00+00:00", profiles=["default"]), session_dir)
        assert main(["scan"]) == 0
        assert "cactus scan <session-id>" in capsys.readouterr().out

    def test_status_lists_the_running_sessions_and_the_version(self, monkeypatch, tmp_path, capsys):
        """Local sessions whose process is alive, remote ones not brought back; a dead pid is not listed."""
        import json
        import os

        from cactus import __version__, remote
        from cactus.config import Layout
        from cactus.session import SessionMetadata, save_metadata

        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")  # never the real ~/.cactus
        layout = Layout()
        assert main(["status"]) == 0
        out = capsys.readouterr().out
        assert f"Cactus {__version__}" in out and "No session is running." in out

        for name, pid in (("live", os.getpid()), ("dead", 2 ** 22 + 7)):
            active = layout.active_file(name)
            active.parent.mkdir(parents=True, exist_ok=True)
            active.write_text(json.dumps({"session_id": f"cactus-{name}", "pid": pid, "workspace": f"/w/{name}"}))
        save_metadata(SessionMetadata("cactus-live", "2030-01-01T09:30:00+00:00", profiles=["dev"],
                                      agents=["claude-code"], ide="vscode", direct=["dev"]),
                      layout.session_dir("cactus-live"))
        remote.RemoteState(id="r20300101-000000-abcdef", workspace="/w/far", ws_hash="h", profile="sandbox",
                           region="eu-west-1", status="launched", instance_id="i-0123456789abcdef0").save(layout)
        assert main(["status"]) == 0
        out = capsys.readouterr().out
        assert "cactus-live  started 2030-01-01 09:30  /w/live" in out and "claude-code; vscode; dev=direct" in out
        assert "cactus-dead" not in out
        assert "r20300101-000000-abcdef" in out and "sandbox, eu-west-1; instance i-0123456789abcdef0" in out

    def test_scan_dispatches(self, monkeypatch, tmp_path):
        seen = []
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("")
        monkeypatch.setattr(
            "cactus.report.run_report",
            lambda sid, config, layout, analyze, rebuild_image: seen.append((sid, analyze, rebuild_image)) or 0,
        )
        assert main(["scan", "cactus-abc", "-c", str(cfg), "--no-analysis"]) == 0
        assert seen == [("cactus-abc", False, False)]


class TestBanner:
    def test_cactus_alone_shows_the_banner_and_the_help(self, capsys):
        from cactus.cli import main
        assert main([]) == 0
        out = capsys.readouterr().out
        assert "C A C T U S" in out and "usage: cactus" in out
        assert "\033[" not in out  # not a terminal: no colour codes


def test_companion_pairing_records_the_page_only_with_its_new_key(monkeypatch, layout):
    """S4: a new key that fails half-way (the cactus bot, say) leaves the page unrecorded: the next check fails."""
    import shutil
    import subprocess
    from types import SimpleNamespace

    import botocore.session

    from cactus import companion, remotesetup, sessionbots
    from cactus.channel import ChannelError
    from cactus.config import Config

    monkeypatch.setattr(cli, "Layout", lambda: layout)
    store = SimpleNamespace(pairing=lambda service: SimpleNamespace(bot="cactus_bot"), dir=layout.channel)
    monkeypatch.setattr(botocore.session, "get_session", lambda: SimpleNamespace(full_config={"profiles": {"dev": {
        "sso_start_url": "https://d-1234567890.awsapps.com/start", "sso_region": "eu-west-1",
        "sso_account_id": "111122223333", "sso_role_name": "Dev"}}}))
    monkeypatch.setattr(remotesetup, "hosted_page", lambda layout: {"url": "https://d1.cloudfront.net/"})
    done = []
    monkeypatch.setattr(remotesetup, "prepare_page", lambda *a, **k: done.append(("prepared", k["restore"])) or (
        "https://d1.cloudfront.net/", {}))
    monkeypatch.setattr(remotesetup, "record_page", lambda layout, record: done.append("recorded"))
    monkeypatch.setattr(companion.Pairing, "ensure", classmethod(lambda cls, *a: done.append("new key") or (
        SimpleNamespace(text=lambda: "cactus-pair:x", fingerprint=lambda: "AAAA", portals=[]), True)))
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert cli.companion_pairing(store, None, True, Config()) == 1 and done == []  # checked before anything is sent

    def bot_down(api, chat, url):
        raise ChannelError("the cactus bot is down")
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/qrencode")
    monkeypatch.setattr(sessionbots, "cactus_bot", lambda store: ("api", SimpleNamespace(chat="42")))
    monkeypatch.setattr(companion, "open_from_chat", bot_down)
    assert cli.companion_pairing(store, None, True, Config()) == 1 and done == [("prepared", True)]
    monkeypatch.setattr(companion, "open_from_chat", lambda api, chat, url: None)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: None)
    assert cli.companion_pairing(store, None, True, Config()) == 0
    assert done[1:] == [("prepared", True), "new key", "recorded"]


# --- start --continue, --at, --task @FILE ----------------------------------------------------

REMOTE_ID = "r20300101-000000-abcdef"


@pytest.fixture
def cactus_home(monkeypatch, layout, tmp_path):
    """Every Layout() of the CLI on the test's ~/.cactus; the real home never read."""
    monkeypatch.setattr(cli, "Layout", lambda: layout)
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
    return layout


def running_local(layout, workspace, session_id="cactus-abc"):
    """A local session that runs (this test's own pid) on `workspace`."""
    import json
    import os

    from cactus.devcontainer import workspace_hash

    active = layout.active_file(workspace_hash(str(workspace)))
    active.parent.mkdir(parents=True, exist_ok=True)
    active.write_text(json.dumps({"session_id": session_id, "pid": os.getpid(), "workspace": str(workspace)}))
    session_dir = layout.session_dir(session_id)
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "meta.json").write_text("{}")
    return session_dir


def open_remote(layout, workspace):
    from cactus import remote

    remote.RemoteState(id=REMOTE_ID, workspace=str(workspace), ws_hash="h", profile="sandbox", region="eu-west-1",
                       status="launched", instance_id="i-0123456789abcdef0").save(layout)


class TestContinue:
    def test_the_target_is_resolved_by_what_runs(self, cactus_home, tmp_path):
        layout, workspace = cactus_home, tmp_path / "proj"
        workspace.mkdir()
        assert cli.continue_target(layout, REMOTE_ID) == ("remote", REMOTE_ID)
        with pytest.raises(ValueError, match="cactus start --remote --continue"):
            cli.continue_target(layout, str(workspace))
        open_remote(layout, workspace.resolve())
        assert cli.continue_target(layout, str(workspace)) == ("remote", REMOTE_ID)
        running_local(layout, workspace.resolve())
        # A local session running there comes first; the remote one stays reachable by its id.
        assert cli.continue_target(layout, str(workspace)) == ("local", "cactus-abc")
        assert cli.continue_target(layout, "cactus-abc") == ("local", "cactus-abc")
        stopped = layout.session_dir("cactus-old")
        stopped.mkdir(parents=True)
        (stopped / "meta.json").write_text("{}")
        with pytest.raises(ValueError, match="cactus-old is not running"):
            cli.continue_target(layout, "cactus-old")

    def test_a_local_session_is_resumed_then_cancelled(self, cactus_home, tmp_path, capsys):
        import json

        from cactus.limits import REQUEST_FILE

        layout, workspace = cactus_home, tmp_path / "proj"
        workspace.mkdir()
        session_dir = running_local(layout, workspace.resolve())
        assert main([str(workspace), "--continue"]) == 1
        assert "has not reached a usage limit" in capsys.readouterr().err
        instruction = tmp_path / "next.md"
        instruction.write_text("Carry on with the tests.\n")
        assert main([str(workspace), "--continue", "--at", "+2h", "--task", f"@{instruction}"]) == 0
        request = json.loads((session_dir / REQUEST_FILE).read_text())
        assert (request["action"], request["by"], request["message"]) == ("schedule", "cli", "Carry on with the tests.")
        assert "cactus schedule cancel cactus-abc" in capsys.readouterr().out
        assert main(["schedule", "cancel", str(workspace)]) == 0
        assert json.loads((session_dir / REQUEST_FILE).read_text())["action"] == "cancel"

    def test_continue_takes_no_option_of_a_new_session(self, cactus_home, tmp_path, capsys):
        running_local(cactus_home, tmp_path.resolve())
        for extra in (["-p", "dev"], ["-a", "false"], ["--ide", "none"], ["-n"], ["--egress", "allowlist"]):
            assert main(["start", str(tmp_path), "--continue", "--at", "now", *extra]) == 1
            assert "--continue carries a session on as it started" in capsys.readouterr().err

    def test_a_remote_session_is_scheduled_to_continue(self, cactus_home, tmp_path, monkeypatch, capsys):
        from cactus import remote
        from cactus.schedule import load_jobs

        open_remote(cactus_home, tmp_path.resolve())
        monkeypatch.setattr(remote, "continue_session", lambda *a, **k: pytest.fail("scheduled, not now"))
        assert main([REMOTE_ID, "--continue", "--at", "+2h", "--task", "go on"]) == 0
        (job,) = load_jobs(cactus_home)
        assert (job.kind, job.target, job.task, job.by) == ("continue", REMOTE_ID, "go on", "cli")
        assert f"cactus schedule cancel {job.id}" in capsys.readouterr().out
        assert main(["schedule", "cancel", str(tmp_path)]) == 0  # by its workspace
        assert load_jobs(cactus_home)[0].status == "cancelled"
        continued = []
        monkeypatch.setattr(remote, "continue_session", lambda config, layout, target, task, confirm_send: (
            continued.append((target, task))))
        cfg = tmp_path / "c.yaml"
        cfg.write_text("")
        assert main(["start", str(tmp_path), "--continue", "-y", "-c", str(cfg)]) == 0
        assert continued == [(REMOTE_ID, "")]


class TestScheduledStart:
    def test_at_schedules_a_new_session_with_the_starts_record(self, cactus_home, tmp_path, monkeypatch, capsys):
        from api.models import StartSessionRequest
        from cactus.schedule import load_jobs

        monkeypatch.setattr(cli, "Session", lambda *a, **k: pytest.fail("scheduled, not started"))
        cfg = tmp_path / "c.yaml"
        cfg.write_text("")
        workspace = tmp_path / "proj"
        workspace.mkdir()
        assert main(["start", str(workspace), "-c", str(cfg), "-p", "none", "--ide", "none", "--at", "+1h",
                     "--task", "write the README", "--egress", "allowlist,allow=example.com"]) == 0
        (job,) = load_jobs(cactus_home)
        assert (job.kind, job.where, job.target, job.task) == ("start", "local", str(workspace), "write the README")
        assert job.options["launch_ide"] is False and job.options["egress_allow"] == ["example.com"]
        StartSessionRequest(**job.options)  # what the Web UI's runner reads it with
        assert "Web UI's server (cactus-ui)" in capsys.readouterr().out
        task = tmp_path / "task.md"
        task.write_text("Fix the build.")
        assert main(["start", str(workspace), "-c", str(cfg), "-p", "none", "--remote", "--task", f"@{task}",
                     "--at", "+1h"]) == 0
        remote_job = load_jobs(cactus_home)[-1]
        assert (remote_job.where, remote_job.task, remote_job.options["remote"]) == ("remote", "Fix the build.", True)
        assert "cactus schedule run" in capsys.readouterr().out

    def test_task_and_at_are_checked(self, cactus_home, tmp_path, capsys):
        cfg = tmp_path / "c.yaml"
        cfg.write_text("")
        assert main(["start", str(tmp_path), "-c", str(cfg), "--task", "go"]) == 1
        assert "--task is for --remote sessions, --continue and --at" in capsys.readouterr().err
        assert main(["start", str(tmp_path), "-c", str(cfg), "--remote", "--continue", "--at", "+1h"]) == 1
        assert "a scheduled start has none" in capsys.readouterr().err
        assert main(["start", str(tmp_path), "-c", str(cfg), "--remote", "--task", "@/nonexistent/task.md"]) == 1
        assert "--task @/nonexistent/task.md" in capsys.readouterr().err
        assert main(["start", str(tmp_path), "-c", str(cfg), "-p", "none", "--remote", "--at", "+1h"]) == 1
        assert "--remote needs the agent's first instruction" in capsys.readouterr().err


# --- --ide none ----------------------------------------------------------------------------------


class TestNoEditor:
    def test_ide_none_starts_the_container_the_ssh_way(self, cactus_home, tmp_path, monkeypatch):
        seen = []

        class FakeSession:
            def __init__(self, config, workspace, launch_ide=True, assume_yes=False, config_path=None, options=None):
                seen.append((config, launch_ide, options))

            def start(self):
                raise SessionError("stop here")

            def stop(self):
                pass

        monkeypatch.setattr(cli, "Session", FakeSession)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("attach: dev-container\n")
        main(["start", str(tmp_path), "-c", str(cfg), "-p", "none", "--ide", "none"])
        config, launch_ide, options = seen.pop()
        assert (launch_ide, config.attach, options["launch_ide"]) == (False, "dev-container", False)
        assert "attach" not in options  # the session attaches the SSH way itself (test_session)
        main(["start", str(tmp_path), "-c", str(cfg), "-p", "none", "--ide", "none,attach=dev-container"])
        config, launch_ide, options = seen.pop()
        assert (launch_ide, config.attach, options["attach"]) == (False, "dev-container", "dev-container")
        main(["start", str(tmp_path), "-c", str(cfg), "-p", "none", "--ide", "kiro", "--ide", "attach=ssh"])
        config, launch_ide, options = seen.pop()
        assert (launch_ide, config.ide, options["ide"], options["attach"]) == (True, "kiro", "kiro", "ssh")

    def test_the_box_names_the_container_shell(self, monkeypatch):
        from types import SimpleNamespace

        from cactus import devcontainer

        from cactus.agents import CLAUDE_CODE

        monkeypatch.setattr(devcontainer, "running_container", lambda ws: "0123456789abcdef0123")
        session = SimpleNamespace(editor=SimpleNamespace(attach="ssh"), workspace_path="/home/me/my proj",
                                  folder="/home/me/my proj", agents=(CLAUDE_CODE,))
        box = REAL_SHELL_BOX(session)
        assert "cactus shell '/home/me/my proj'  " in box and "cactus shell '/home/me/my proj' claude" in box
        assert "\033[" not in box and box.splitlines()[1].startswith("┌")  # not a terminal: no colour
        session.editor.attach = "dev-container"
        assert "devcontainer up --workspace-folder '/home/me/my proj'" in REAL_SHELL_BOX(session)

    def test_shell_opens_the_running_container_in_its_folder(self, monkeypatch, tmp_path, capsys):
        from cactus import devcontainer

        ran = []
        monkeypatch.setattr(devcontainer, "running_container", lambda ws: "c0ffee" if ws == str(tmp_path) else None)
        monkeypatch.setattr(devcontainer, "container_folder", lambda c: "/workspaces/proj-clone")
        monkeypatch.setattr(cli.subprocess, "run", lambda cmd, check: ran.append(cmd) or SimpleNamespace(returncode=0))
        assert main(["shell", str(tmp_path)]) == 0
        assert main(["shell", str(tmp_path), "claude", "--resume"]) == 0
        assert ran == [["docker", "exec", "-i", "-u", "vscode", "-w", "/workspaces/proj-clone", "c0ffee", "bash", "-l"],
                       ["docker", "exec", "-i", "-u", "vscode", "-w", "/workspaces/proj-clone", "c0ffee", "claude",
                        "--resume"]]  # not a terminal here: no -t
        other = tmp_path / "other"
        other.mkdir()
        assert main(["shell", str(other)]) == 1
        assert "no session's container runs on" in capsys.readouterr().err

    def test_the_sessions_questions_are_tagged_as_the_hosts(self, monkeypatch):
        asked = []
        monkeypatch.setattr(builtins, "input", lambda prompt="": asked.append(prompt) or "y")

        class FakeSession:
            def handle_requests(self, prompt_input=input):
                return prompt_input("\nApprove? [y/N] ")

            def handle_alerts(self, prompt_input=input):
                return prompt_input("Over budget: ")

        session = FakeSession()
        cli.tag_host_prompts(session)
        assert session.handle_requests() == "y" and session.handle_alerts() == "y"
        assert asked == ["\ncactus (host) Approve? [y/N] ", "cactus (host) Over budget: "]


# --- setup channel ---------------------------------------------------------------------------------


class TestSetupChannel:
    def test_dispatch_and_its_flags(self, cactus_home, tmp_path, monkeypatch, capsys):
        cfg = tmp_path / "c.yaml"
        cfg.write_text("")
        seen = []
        monkeypatch.setattr(cli, "session_bots", lambda store, remove: seen.append(("bots", remove)) or 0)
        monkeypatch.setattr(cli, "companion_pairing", lambda store, service, new, config: seen.append(("companion", new)) or 0)
        assert main(["setup", "channel", "bots", "--cleanup", "-c", str(cfg)]) == 0
        assert main(["setup", "channel", "companion", "--new", "-c", str(cfg)]) == 0
        assert seen == [("bots", True), ("companion", True)]
        assert main(["setup", "channel", "nope", "-c", str(cfg)]) == 1
        assert "the actions are test, companion, bots" in capsys.readouterr().err
        assert main(["setup", "teams.yaml", "test"]) == 1
        assert "an action follows `setup channel` only" in capsys.readouterr().err
        assert main(["setup", "-p", "dev=readonly", "--totp"]) == 1
        assert "--totp and --new are for `setup channel`" in capsys.readouterr().err


# --- settings --------------------------------------------------------------------------------------


class TestSettings:
    def test_show_read_write_and_remove(self, cactus_home, tmp_path, capsys):
        cfg = tmp_path / "c.yaml"
        cfg.write_text("region: eu-west-1\n")
        assert main(["settings", "-c", str(cfg)]) == 0
        assert capsys.readouterr().out == f"# {cfg}\nregion: eu-west-1\n"
        assert main(["settings", "-c", str(cfg), "region", "egress.mode", "ask_access"]) == 0
        out = capsys.readouterr().out
        assert "region: eu-west-1\n" in out and "egress.mode: open  (default)" in out and "ask_access: true  (default)" in out
        assert main(["settings", "-c", str(cfg), "egress.mode=allowlist", "egress.allow+=example.com", "region="]) == 0
        assert "Written to" in capsys.readouterr().out
        import yaml
        assert yaml.safe_load(cfg.read_text()) == {"egress": {"mode": "allowlist", "allow": ["example.com"]}}
        assert (cfg.stat().st_mode & 0o777) == 0o600

    def test_a_refused_value_is_never_written(self, cactus_home, tmp_path, capsys):
        cfg = tmp_path / "c.yaml"
        cfg.write_text("region: eu-west-1\n")
        for item, why in (("egress.mode=nope", "egress.mode must be one of"), ("colour=green", "not a config key")):
            assert main(["settings", "-c", str(cfg), item]) == 1
            assert why in capsys.readouterr().err
        assert cfg.read_text() == "region: eu-west-1\n"

    def test_a_file_with_comments_is_rewritten_only_once_asked(self, cactus_home, tmp_path, monkeypatch, capsys):
        cfg = tmp_path / "c.yaml"
        cfg.write_text("# my notes\nregion: eu-west-1\n")
        monkeypatch.setattr(builtins, "input", lambda prompt="": "n")
        assert main(["settings", "-c", str(cfg), "agent=codex"]) == 1
        assert cfg.read_text().startswith("# my notes")
        assert main(["settings", "-c", str(cfg), "agent=codex", "-y"]) == 0
        assert "agent: codex" in cfg.read_text() and "# my notes" not in cfg.read_text()

    def test_an_organizations_file(self, cactus_home, tmp_path):
        orgs = tmp_path / "orgs"
        cfg = tmp_path / "c.yaml"
        cfg.write_text(f"orgs_dir: {orgs}\n")
        assert main(["settings", "-c", str(cfg), "--org", "acme", "region=eu-south-1"]) == 0
        assert (orgs / "acme.yaml").read_text() == "region: eu-south-1\n"
        assert main(["settings", "-c", str(cfg), "--org", "acme", "orgs_dir=/tmp/x"]) == 1

    def test_edit_saves_only_what_passes(self, cactus_home, tmp_path, monkeypatch, capsys):
        cfg = tmp_path / "c.yaml"
        cfg.write_text("# kept\nregion: eu-west-1\n")
        drafts = iter(["# kept\negress: {mode: nope}\n", "# kept\negress: allowlist\n"])
        monkeypatch.setenv("EDITOR", "my-editor --wait")
        monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **k: Path(cmd[-1]).write_text(next(drafts)))
        monkeypatch.setattr(builtins, "input", lambda prompt="": "y")
        assert main(["settings", "-c", str(cfg), "-e"]) == 0
        assert cfg.read_text() == "# kept\negress: allowlist\n"  # as typed, comments kept
        assert "egress.mode must be one of" in capsys.readouterr().err
        assert list(tmp_path.glob(".c-*")) == []  # the draft is gone


class TestScheduleList:
    def test_resumes_set_on_local_sessions_are_listed(self, cactus_home, tmp_path, capsys):
        import json

        from cactus.limits import RESUME_FILE

        session_dir = running_local(cactus_home, tmp_path.resolve())
        assert main(["schedule"]) == 0 and "Nothing scheduled." in capsys.readouterr().out
        (session_dir / RESUME_FILE).write_text(json.dumps({"status": "scheduled", "at": "2030-01-01T07:30:00+00:00"}))
        assert main(["schedule"]) == 0
        assert f"cactus-abc  scheduled  resume {tmp_path.resolve()}" in capsys.readouterr().out
