"""container-bin/cactus-claude: Claude Code started with the session's hooks as --settings, run from a copy."""

import json
import os
import subprocess
from pathlib import Path

import pytest

import cactus

SCRIPT = (Path(cactus.__file__).parent / "container-bin" / "cactus-claude").read_text()
OURS = {"disableAllHooks": False,
        "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "/usr/local/bin/cactus-record"}]}]}}
# Prints the arguments it was started with: what Claude Code would get.
FAKE_CLAUDE = "#!/usr/bin/python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n"

pytestmark = pytest.mark.skipif(not os.path.exists("/usr/bin/python3"), reason="needs /usr/bin/python3")


@pytest.fixture
def world(tmp_path):
    settings = tmp_path / "cactus-settings.json"
    settings.write_text(json.dumps(OURS))
    bin_dir, real_dir = tmp_path / "bin", tmp_path / "real"
    bin_dir.mkdir()
    real_dir.mkdir()
    fake = real_dir / "claude"
    fake.write_text(FAKE_CLAUDE)
    fake.chmod(0o755)
    script = SCRIPT.replace('SETTINGS = "/etc/claude-code/cactus-settings.json"', f'SETTINGS = "{settings}"') \
                   .replace('SHIM = "/usr/local/bin/claude"', f'SHIM = "{bin_dir / "claude"}"')
    for name in ("cactus-claude", "claude"):
        (bin_dir / name).write_text(script)
        (bin_dir / name).chmod(0o755)

    class World:
        pass
    w = World()
    w.tmp, w.settings, w.bin, w.fake = tmp_path, settings, bin_dir, fake
    w.env = {**os.environ, "PATH": f"{bin_dir}:{real_dir}:/usr/bin:/bin"}
    return w


def run(world, name, *args):
    return subprocess.run([str(world.bin / name), *args], capture_output=True, text=True, env=world.env, timeout=30)


def started_with(result):
    assert result.returncode == 0, result.stderr
    args = json.loads(result.stdout)
    assert args[0] == "--settings"
    return json.loads(args[1]), args[2:]


def test_the_extension_wrapper_adds_the_hooks(world):
    settings, rest = started_with(run(world, "cactus-claude", str(world.fake), "--output-format", "stream-json", "-p"))
    assert settings == OURS and rest == ["--output-format", "stream-json", "-p"]


def test_the_callers_settings_are_merged_not_dropped(world):
    """Only one --settings counts: the extension's own (a JSON string or a file) joins ours."""
    theirs = world.tmp / "theirs.json"
    theirs.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}, "model": "x"}))
    settings, rest = started_with(run(world, "cactus-claude", str(world.fake), "--settings",
                                      '{"permissions": {"deny": ["Bash(rm:*)"]}, "disableAllHooks": true}',
                                      f"--settings={theirs}", "-p"))
    assert settings["permissions"] == {"deny": ["Bash(rm:*)"]} and settings["model"] == "x"
    assert settings["disableAllHooks"] is False  # nobody turns the session's hooks off
    assert settings["hooks"]["PreToolUse"] == [{"matcher": "Bash", "hooks": []}, *OURS["hooks"]["PreToolUse"]]
    assert rest == ["-p"]


def test_settings_that_cannot_be_read_stop_the_start(world):
    result = run(world, "cactus-claude", str(world.fake), "--settings", str(world.tmp / "missing.json"))
    assert result.returncode == 1 and "cannot read the settings" in result.stderr and not result.stdout
    result = run(world, "cactus-claude", str(world.fake), "--settings", "{not json")
    assert result.returncode == 1 and "is not JSON" in result.stderr


def test_arguments_after_a_double_dash_are_left_alone(world):
    _settings, rest = started_with(run(world, "cactus-claude", str(world.fake), "--", "--settings", "x"))
    assert rest == ["--", "--settings", "x"]


def test_claude_on_path_starts_the_next_one(world):
    """The shim at /usr/local/bin/claude: a terminal's `claude`, a remote session's `claude -p`."""
    settings, rest = started_with(run(world, "claude", "-p", "--model", "haiku"))
    assert settings == OURS and rest == ["-p", "--model", "haiku"]


def test_without_the_session_settings_nothing_is_added(world):
    world.settings.unlink()
    result = run(world, "cactus-claude", str(world.fake), "-p")
    assert result.returncode == 0 and json.loads(result.stdout) == ["-p"]
