"""Argument handling and command dispatch."""

import builtins
from pathlib import Path

import pytest

from claude_session import cli
from claude_session.config import DEFAULT_SESSION_POLICY_ARN, PoliciesConfig, PolicyRule, PolicySpec
from claude_session.cli import build_parser, main, normalize_argv, resolve_workspace
from claude_session.session import SessionError


class TestArgv:
    def test_shorthand_start(self):
        assert normalize_argv(["~/p"]) == ["start", "~/p"]
        assert normalize_argv(["~/p", "--no-ide"]) == ["start", "~/p", "--no-ide"]

    def test_shorthand_with_options_before_the_workspace(self):
        argv = ["-a", "false", "-p", "default=poweruser", "-p", "acme-test-org=readonly", "~/p"]
        assert normalize_argv(argv) == ["start", *argv]
        argv = ["--config", "cfg.yaml", "-y", "~/p", "--no-ide"]
        assert normalize_argv(argv) == ["start", *argv]
        args = build_parser().parse_args(normalize_argv(["-a", "false", "-p", "x=poweruser", "-y", "ws", "--no-ide"]))
        assert (args.command, args.workspace, args.ask_access, args.permission, args.yes, args.no_ide) == (
            "start", "ws", False, ["x=poweruser"], True, True,
        )

    def test_value_options_do_not_hide_an_explicit_command(self):
        assert normalize_argv(["-p", "dev", "stop", "~/p"]) == ["-p", "dev", "stop", "~/p"]
        assert normalize_argv(["-c", "cfg", "report"]) == ["-c", "cfg", "report"]

    def test_only_start_options_imply_start(self):
        assert normalize_argv(["-a", "false"]) == ["start", "-a", "false"]
        with pytest.raises(SystemExit):  # "workspace required", not "invalid command"
            build_parser().parse_args(normalize_argv(["-a", "false"]))

    def test_explicit_commands_untouched(self):
        for argv in (["start", "x"], ["setup"], ["stop", "x"], ["--help"], ["-h"], [], ["start", "-a", "false", "x"]):
            assert normalize_argv(argv) == argv

    def test_start_options(self):
        args = build_parser().parse_args(
            ["start", "ws", "-c", "cfg.yaml", "-p", "prof", "-p", "dev-*=poweruser", "-r", "Role", "-r", "prod-*=Other",
             "--region", "eu-west-1", "--policy-file", "p.json", "-y", "--no-ide"]
        )
        assert (str(args.config), args.permission, args.role, args.region, args.no_ide) == (
            "cfg.yaml", ["prof", "dev-*=poweruser"], ["Role", "prod-*=Other"], "eu-west-1", True,
        )
        assert (args.policy_file, args.yes) == (["p.json"], True)

    def test_removed_flags(self):
        for argv in (["start", "ws", "--task", "t"], ["start", "ws", "--policy", "X"], ["start", "ws", "--profile", "p"],
                     ["start", "ws", "--sandbox-context"], ["start", "ws", "--permission-requests"],
                     ["start", "ws", "--claude-perm", "true"]):
            with pytest.raises(SystemExit):
                build_parser().parse_args(argv)

    def test_help_shows_the_permission_form(self, capsys):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["start", "--help"])
        out = " ".join(capsys.readouterr().out.split())  # argparse wraps lines
        assert "-p PROFILE[=POLICY]" in out
        assert "-p dev=poweruser -p prod" in out
        assert "permission level" not in out

    def test_report_options(self):
        args = build_parser().parse_args(["report", "claude-abc", "--no-analysis", "--build"])
        assert (args.session_id, args.no_analysis, args.build) == ("claude-abc", True, True)
        assert build_parser().parse_args(["report"]).session_id is None


class TestResolveWorkspace:
    def test_existing_dir(self, tmp_path):
        assert resolve_workspace(str(tmp_path)) == tmp_path.resolve()

    def test_missing_dir_is_an_error(self, tmp_path):
        with pytest.raises(ValueError, match="does not exist"):
            resolve_workspace(str(tmp_path / "nope"))
        assert not (tmp_path / "nope").exists()

    def test_missing_dir_is_created_after_confirmation(self, tmp_path, monkeypatch, capsys):
        """A new project: `claude-session ~/new-thing` asks, then creates it."""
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
            def __init__(self, config, workspace, launch_ide=True, assume_yes=False, config_path=None):
                events.append(("init", config.profiles, workspace, launch_ide, assume_yes))
                events.append(("policies", config.policies))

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
            main(["start", str(tmp_path), "-c", str(cfg), "-p", "cli-profile", "-p", "dev-*=poweruser", "--no-ide", "-y",
                  "--policy-file", "extra.json"])

        assert events == [
            ("init", ["cli-profile", "dev-*"], str(tmp_path.resolve()), False, True),
            ("policies", PoliciesConfig(
                rules=[PolicyRule(match=["dev-*"], spec=PolicySpec(managed=["poweruser"]))],
                inline_overrides={"*": Path("extra.json")},
            )),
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
        assert main(["start", str(target), "--no-ide"]) == 0
        assert target.is_dir()
        assert seen == [str(target.resolve())]

    def test_start_declined_workspace_creates_nothing(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(cli, "Session", lambda *a, **k: pytest.fail("Session must not be created"))
        monkeypatch.setattr(builtins, "input", lambda _prompt: "")
        target = tmp_path / "brand-new"
        assert main(["start", str(target), "--no-ide"]) == 1
        assert "does not exist" in capsys.readouterr().err
        assert not target.exists()

    def test_stop_does_not_create_a_workspace(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(cli, "stop_workspace", lambda ws: pytest.fail("must not be reached"))
        assert main(["stop", str(tmp_path / "nope")]) == 1
        assert "does not exist" in capsys.readouterr().err
        assert not (tmp_path / "nope").exists()

    def test_role_flags_reach_the_config(self, monkeypatch, tmp_path):
        """-r is the IAM role name; PROFILE=NAME limits it to matching profiles."""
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

        assert main(["start", str(tmp_path), "-c", str(cfg), "-r", "CliRole", "-r", "prod-*=CliProdRole", "-r", "dev-*=CliDevRole"]) == 1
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

        # claude_cli is config-only now (no CLI flag): it is baked into the tools image.
        assert not configs[-1].claude_cli
        cli_cfg = tmp_path / "cli.yaml"
        cli_cfg.write_text("claude_cli: true\n")
        main(["start", str(tmp_path), "-c", str(cli_cfg)])
        assert configs[-1].claude_cli

    def test_claude_cli_flag_is_removed(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["start", "ws", "--claude-cli"])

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
        assert "profiles" in capsys.readouterr().err

    def test_start_rejects_bad_role_flag(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(cli, "Session", lambda *a, **k: pytest.fail("Session must not be created"))
        assert main(["start", str(tmp_path), "-r", "bad/role"]) == 1
        assert "--role" in capsys.readouterr().err
        assert main(["start", str(tmp_path), "-r", "A", "-r", "B"]) == 1
        assert "PROFILE=NAME" in capsys.readouterr().err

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
        assert "profiles" in capsys.readouterr().err

    def test_setup_creates_base_dirs(self, monkeypatch, tmp_path):
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        assert main(["setup"]) == 0
        for name in ("sessions", "claude-auth", "workspaces"):
            assert (tmp_path / ".claude-session" / name).is_dir()

    def test_stop_dispatches(self, monkeypatch, tmp_path):
        seen = []
        monkeypatch.setattr(cli, "stop_workspace", lambda ws: seen.append(ws) or True)
        assert main(["stop", str(tmp_path)]) == 0
        assert seen == [str(tmp_path.resolve())]

    def test_stop_without_session_fails(self, monkeypatch, tmp_path):
        monkeypatch.setattr(cli, "stop_workspace", lambda ws: False)
        assert main(["stop", str(tmp_path)]) == 1

    def test_report_without_id_lists_sessions(self, monkeypatch, tmp_path, capsys):
        from claude_session.session import SessionMetadata, save_metadata

        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        assert main(["report"]) == 1
        assert "No sessions" in capsys.readouterr().out

        session_dir = tmp_path / ".claude-session" / "sessions" / "claude-abc"
        save_metadata(SessionMetadata("claude-abc", "2024-01-01T00:00:00+00:00", profiles=["default"]), session_dir)
        assert main(["report"]) == 0
        assert "claude-abc" in capsys.readouterr().out

    def test_report_dispatches(self, monkeypatch, tmp_path):
        seen = []
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        cfg = tmp_path / "c.yaml"
        cfg.write_text("")
        monkeypatch.setattr(
            "claude_session.report.run_report",
            lambda sid, config, layout, analyze, rebuild_image: seen.append((sid, analyze, rebuild_image)) or 0,
        )
        assert main(["report", "claude-abc", "-c", str(cfg), "--no-analysis"]) == 0
        assert seen == [("claude-abc", False, False)]
