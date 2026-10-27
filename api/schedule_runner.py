"""
The schedule's runner in the Web UI's server (src/schedule.py): the remote
sessions scheduled to continue, the new sessions scheduled to start, and with
`channel.commands` the cactus chat's commands (src/phone.py), for as long as
this server runs. Another cactus process that runs it already (`cactus
schedule run`) keeps it: one runner per computer.
"""

from typing import Any, Callable, Optional

from cactus.config import Config, Layout
from cactus.schedule import LOCK_FILE, Job, Runner

# How long a scheduled local session may take to start (the image built, the container up) before its first
# instruction is given up.
START_WAIT_SECONDS = 30 * 60

_runner: Optional[Runner] = None


def _load_config() -> Config:
    return Config.load()


def start_session(job: Job, say: Callable[[str], None], local: bool = True) -> str:
    """
    A scheduled new session (the start panel's Schedule): its options read as a start
    from the form is (routes/sessions.py), then a remote one launched as the
    form launches it, a local one started by this server, which then gives
    its agent the first instruction the way a resume does (limits.py), once
    the session runs. `local` is False in `cactus schedule run`, which has no
    one to answer a local session's permission requests.
    """
    from .models import StartSessionRequest
    from .routes.sessions import session_config

    request = StartSessionRequest(**(job.options or {}))
    workspace, config, options, config_path = session_config(request)
    if job.where == "remote":
        from cactus.remote import launch, new_remote_id

        remote_id = new_remote_id()
        launch(config, Layout(), workspace, job.task, options, confirm_send=lambda _plan: True, say=say,
               remote_id=remote_id, template=request.template, new_folder=bool(request.new_folder))
        return remote_id
    if not local:
        raise ValueError("a scheduled local session starts only while the Web UI's server (cactus-ui) runs the "
                         "schedule: its permission requests are answered there")
    from cactus.limits import write_request

    from .session_manager import get_session_manager

    manager = get_session_manager()
    session_id = manager.start_session(workspace=str(workspace), config=config, launch_ide=request.launch_ide,
                                       config_path=config_path, options=options)
    say(f"Started session {session_id} on {workspace}.")
    if job.task:
        if not manager.wait_running(session_id, START_WAIT_SECONDS):
            raise ValueError(f"session {session_id} did not start, so its first instruction was not given")
        write_request(manager.layout.session_dir(session_id), "now", by="schedule", message=job.task, fresh=True)
        say("Its first instruction goes to the agent once its container is up.")
    return session_id


def start(layout: Layout) -> bool:
    """Started with the server; False when another process runs the schedule."""
    global _runner
    runner = Runner(layout, _load_config, say=lambda line: print(f"schedule: {line}", flush=True),
                    start_session=start_session)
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
