"""Argument handling and command dispatch."""

from pathlib import Path

import pytest

from claude_session import cli
from claude_session.config import PolicySpec
from claude_session.cli import build_parser, main, normalize_argv, resolve_workspace
from claude_session.session import SessionError


class TestArgv:
    def test_shorthand_start(self):
        assert normalize_argv(["~/p"]) == ["start", "~/p"]
        assert normalize_argv(["~/p", "--no-ide"]) == ["start", "~/p", "--no-ide"]

    def test_explicit_commands_untouched(self):
        for argv in (["start", "x"], ["setup"], ["stop", "x"], ["--help"], []):
            assert normalize_argv(argv) == argv

    def test_start_options(self):
        args = build_parser().parse_args(
            ["start", "ws", "-c", "cfg.yaml", "-p", "prof", "-p", "dev-*", "-r", "Role", "--region", "eu-west-1",
             "--policy", "ReadOnlyAccess", "--policy", "X", "--policy-file", "p.json", "-t", "task", "-y", "--no-ide"]
        )
        assert (str(args.config), args.profile, args.role, args.region, args.task, args.no_ide) == (
            "cfg.yaml", ["prof", "dev-*"], "Role", "eu-west-1", "task", True,
        )
        assert (args.policy, str(args.policy_file), args.yes) == (["ReadOnlyAccess", "X"], "p.json", True)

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

    def test_file_is_an_error(self, tmp_path):
        (tmp_path / "f").write_text("")
        with pytest.raises(ValueError, match="not a directory"):
            resolve_workspace(str(tmp_path / "f"))


class TestCommands:
    def test_start_runs_the_lifecycle_and_always_stops(self, monkeypatch, tmp_path):
        events = []

        class FakeSession:
            def __init__(self, config, workspace, task_description=None, launch_ide=True, assume_yes=False):
                events.append(("init", config.profiles, workspace, task_description, launch_ide, assume_yes))
                events.append(("override", config.policy_override))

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
            main(["start", str(tmp_path), "-c", str(cfg), "-p", "cli-profile", "-p", "dev-*", "-t", "t", "--no-ide", "-y",
                  "--policy", "arn:aws:iam::aws:policy/ReadOnlyAccess", "--policy-file", "extra.json"])

        assert events == [
            ("init", ["cli-profile", "dev-*"], str(tmp_path.resolve()), "t", False, True),
            ("override", PolicySpec(managed=["arn:aws:iam::aws:policy/ReadOnlyAccess"], inline_file=Path("extra.json"))),
            "start", "wait", "stop",
        ]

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

    def test_start_rejects_bad_policy_flag(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setattr(cli, "Session", lambda *a, **k: pytest.fail("Session must not be created"))
        assert main(["start", str(tmp_path), "--policy", "bad;name"]) == 1
        assert "--policy" in capsys.readouterr().err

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
