"""
The schedule's runner in the Web UI's server (src/schedule.py): the remote
sessions scheduled to continue, and with `channel.commands` the cactus
chat's commands (src/phone.py), for as long as this server runs. Another
cactus process that runs it already (`cactus schedule run`) keeps it: one
runner per computer.
"""

from typing import Any, Optional

from cactus.config import Config, Layout
from cactus.schedule import LOCK_FILE, Runner

_runner: Optional[Runner] = None


def _load_config() -> Config:
    return Config.load()


def start(layout: Layout) -> bool:
    """Started with the server; False when another process runs the schedule."""
    global _runner
    runner = Runner(layout, _load_config, say=lambda line: print(f"schedule: {line}", flush=True))
    if runner.start():
        _runner = runner
        return True
    return False


def stop() -> None:
    global _runner
    if _runner is not None:
        _runner.stop()
        _runner = None


def runner_status() -> dict[str, Any]:
    """Whether the schedule runs here, elsewhere on this computer, or nowhere (and so waits)."""
    import fcntl

    if _runner is not None:
        return {"running": True, "here": True}
    layout = Layout()
    path = layout.base / LOCK_FILE
    if not path.is_file():
        return {"running": False, "here": False}
    with open(path, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {"running": True, "here": False}
        fcntl.flock(handle, fcntl.LOCK_UN)
    return {"running": False, "here": False}
