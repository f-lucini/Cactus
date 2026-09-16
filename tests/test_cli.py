"""Argument handling and command dispatch."""

import pytest

from claude_session import cli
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
            ["start", "ws", "-c", "cfg.yaml", "-p", "prof", "-r", "Role", "--region", "eu-west-1", "-t", "task", "--no-ide"]
        )
        assert (str(args.config), args.profile, args.role, args.region, args.task, args.no_ide) == (
            "cfg.yaml", "prof", "Role", "eu-west-1", "task", True,
        )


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
            def __init__(self, config, workspace, task_description=None, launch_ide=True):
                events.append(("init", config.source_profile, workspace, task_description, launch_ide))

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
            main(["start", str(tmp_path), "-c", str(cfg), "-p", "cli-profile", "-t", "t", "--no-ide"])

        assert events == [("init", "cli-profile", str(tmp_path.resolve()), "t", False), "start", "wait", "stop"]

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
        assert "source_profile" in capsys.readouterr().err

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
