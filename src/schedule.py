"""
Scheduled starts on this computer: a remote session continued on its
instance at a time the user chose (`cactus start --continue --at`, the Web UI, the
phone), most often when its agent's usage limit resets; and a new session,
local or remote, started at a time set in the Web UI (the start panel's Schedule) or with
`cactus start --at`, with the options of its start and its first instruction.

A running local session given an instruction at a time is not a job here:
its own process holds it, as it holds the resume after a usage limit
(limits.py), and runs it whichever process started the session.

A remote session's run ends (idle, its time limit, its agent's limit, /stop)
with its work and its agent's conversation on its stopped instance, which
costs only its disk. Continuing it later is the computer's to do: the
instance has no secrets left once it stops, and nothing in AWS may start it
for the user (docs/design/remote.md: no Lambda, no queue, and the disk's key
answers only to the user). So the schedule lives here:

- the jobs, in ~/.cactus/schedule.json (0600), one per session at most;
- run by whichever cactus process keeps running on this computer: the Web
  UI's server (`cactus-ui`, which VS Code's extension can start), or
  `cactus schedule run` in a terminal (or as a login item: docs/remote.md).
  One at a time: the runner holds a lock for as long as it runs.

A job runs at its time, or as soon as a runner is up after it (a computer
that slept or was off): it says it ran late. One more than MAX_LATE late is
missed, not run: what the user wanted then may not hold a day later. Nothing
is decided at run time that the user did not decide when scheduling: the
continuation's plan is the settings', as when they continue it by hand, and
its checks (the instance's user data, no other way in) run all the same.
Each run's outcome is a notification (the Web UI, VS Code, the phone).

Between the jobs the runner also keeps the agents' logins equal with the
running remote sessions (remotelive.keep_logins), when one side may have
refreshed its token.

A new session is started by the Web UI's server's runner (api/schedule_runner.py,
`start_session`): its options are read with the start form's own parser, so
the checks of a start made by hand apply, then. A local one needs that
server, where its permission requests are answered; `cactus schedule run`
starts the remote ones only, and says so for a local one.
"""

import fcntl
import json
from contextlib import contextmanager
import re
import secrets
import threading
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from .config import Config, Layout
from .credentials import atomic_write

JOBS_FILE = "schedule.json"
LOCK_FILE = "schedule.lock"  # the runner's, held while it runs
STORE_LOCK_FILE = "schedule.store.lock"  # every change to the jobs, by any process (the server, the CLI, the phone)
LOG_DIR = "schedule-logs"
MAX_JOBS = 100
MAX_LATE = timedelta(hours=24)
HORIZON = timedelta(days=8)
TICK_SECONDS = 30
MAX_LOG_LINES = 400
JOB_KINDS = ("continue", "start")
WHERES = ("local", "remote")
MAX_OPTIONS_BYTES = 64 * 1024
STATUSES = ("scheduled", "running", "done", "failed", "missed", "cancelled")
JOB_ID = re.compile(r"^j[0-9a-f]{8}$")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Job:
    """One scheduled start: what (a remote session continued, a new session), when, by whom, with what instruction."""

    id: str
    kind: str
    target: str  # continue: the remote session's id; start: the workspace (or the new folder's name)
    at: str  # UTC ISO
    task: str = ""
    by: str = "cli"  # where it was scheduled: cli, web, phone
    status: str = "scheduled"
    created: str = ""
    finished: str = ""
    detail: str = ""
    config: Optional[str] = None  # the config file it was scheduled with (cactus start --continue -c), else the default
    where: str = ""  # start: local or remote
    options: Optional[dict[str, Any]] = None  # start: the Web UI's start request (api/models.py StartSessionRequest)
    started: str = ""  # start: the session it started (its id)

    @property
    def when(self) -> datetime:
        return datetime.fromisoformat(self.at)


def _path(layout: Layout) -> Path:
    return layout.base / JOBS_FILE


def load_jobs(layout: Layout) -> list[Job]:
    path = _path(layout)
    if not path.is_file() or path.is_symlink():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    known = {f.name for f in fields(Job)}
    jobs = []
    for entry in data if isinstance(data, list) else []:
        if isinstance(entry, dict) and JOB_ID.match(str(entry.get("id", ""))) and entry.get("kind") in JOB_KINDS:
            try:
                job = Job(**{k: v for k, v in entry.items() if k in known})
                job.when  # noqa: B018 (a time that does not read drops the entry)
            except (TypeError, ValueError):
                continue
            jobs.append(job)
    return jobs


def save_jobs(layout: Layout, jobs: list[Job]) -> None:
    layout.ensure_dirs(layout.base)
    # The finished ones are kept for the UI, the newest first to go when the list is full.
    open_jobs = [j for j in jobs if j.status in ("scheduled", "running")]
    closed = sorted((j for j in jobs if j.status not in ("scheduled", "running")), key=lambda j: j.finished or j.at)
    kept = open_jobs + closed[-(MAX_JOBS - len(open_jobs)):] if len(open_jobs) < MAX_JOBS else open_jobs[:MAX_JOBS]
    atomic_write(_path(layout), json.dumps([asdict(j) for j in kept], indent=2) + "\n", 0o600)


_store_lock = threading.Lock()


@contextmanager
def _locked(layout: Layout) -> Iterator[None]:
    """One change to the jobs at a time: across this process's threads, and across processes (flock)."""
    layout.ensure_dirs(layout.base)
    with _store_lock, open(layout.base / STORE_LOCK_FILE, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def add_job(layout: Layout, target: str, at: datetime, task: str = "", by: str = "cli",
            now: Optional[datetime] = None, config: Optional[str] = None) -> Job:
    """
    Continue remote session `target` at `at`: replaces a job of the same
    session still waiting. ValueError for a time past its horizon, or a
    session this computer has no open record of.
    """
    from .remote import OPEN_STATUSES, RemoteError, load_state

    now = now or _now()
    if at.tzinfo is None:
        raise ValueError("a time with its zone")
    if at > now + HORIZON:
        raise ValueError(f"more than {HORIZON.days} days away")
    try:
        state = load_state(layout, target)
    except RemoteError as e:
        raise ValueError(str(e)) from e
    if state.status not in OPEN_STATUSES or not state.instance_id:
        raise ValueError(f"remote session {target} has no work on an instance to continue")
    with _locked(layout):
        jobs = [j for j in load_jobs(layout) if not (j.target == target and j.status == "scheduled")]
        job = Job(id=f"j{secrets.token_hex(4)}", kind="continue", target=target, at=_iso(max(at, now)),
                  task=task.strip()[:4000], by=re.sub(r"[^a-z]", "", by)[:10] or "cli", created=_iso(now),
                  config=str(config) if config else None)
        save_jobs(layout, jobs + [job])
    return job


def add_start_job(layout: Layout, at: datetime, where: str, options: dict[str, Any], target: str, task: str = "",
                  by: str = "web", now: Optional[datetime] = None) -> Job:
    """
    Start a new session at `at`, with the start form's `options` (checked by
    the caller with the form's own parser, and again when it runs). Several
    may wait, even on one workspace: the second finds the first running and
    fails, as a start by hand would.
    """
    now = now or _now()
    if at.tzinfo is None:
        raise ValueError("a time with its zone")
    if at > now + HORIZON:
        raise ValueError(f"more than {HORIZON.days} days away")
    if where not in WHERES:
        raise ValueError(f"where: local or remote, not {where!r}")
    if len(json.dumps(options)) > MAX_OPTIONS_BYTES:
        raise ValueError("the session's options are too long")
    with _locked(layout):
        jobs = load_jobs(layout)
        if sum(j.status == "scheduled" for j in jobs) >= MAX_JOBS:
            raise ValueError(f"{MAX_JOBS} starts are waiting already")
        job = Job(id=f"j{secrets.token_hex(4)}", kind="start", target=target[:400], at=_iso(max(at, now)),
                  task=task.strip()[:20000], by=re.sub(r"[^a-z]", "", by)[:10] or "web", created=_iso(now),
                  where=where, options=dict(options))
        save_jobs(layout, jobs + [job])
    return job


def cancel_job(layout: Layout, job_or_target: str) -> Optional[Job]:
    """A waiting job, by its id or its session's: cancelled. None when there was none."""
    with _locked(layout):
        jobs = load_jobs(layout)
        found = next((j for j in jobs if j.status == "scheduled" and job_or_target in (j.id, j.target)), None)
        if found is None:
            return None
        found.status, found.finished, found.detail = "cancelled", _iso(_now()), "cancelled"
        save_jobs(layout, jobs)
    return found


def waiting_for(layout: Layout, target: str) -> Optional[Job]:
    return next((j for j in load_jobs(layout) if j.target == target and j.status == "scheduled"), None)


def _claim(layout: Layout, job_id: str, now: datetime) -> Optional[Job]:
    """The job, marked running, when it is still waiting and due (not cancelled or moved meanwhile); else None."""
    with _locked(layout):
        jobs = load_jobs(layout)
        job = next((j for j in jobs if j.id == job_id and j.status == "scheduled" and j.when <= now), None)
        if job is not None:
            job.status = "running"
            save_jobs(layout, jobs)
        return job


def _update(layout: Layout, job_id: str, **changes: Any) -> None:
    with _locked(layout):
        jobs = load_jobs(layout)
        for job in jobs:
            if job.id == job_id:
                for key, value in changes.items():
                    setattr(job, key, value)
        save_jobs(layout, jobs)


def log_path(layout: Layout, job_id: str) -> Path:
    return layout.base / LOG_DIR / f"{job_id}.log"


class Runner:
    """
    Runs the jobs that are due, in the process that keeps running (the Web
    UI's server, `cactus schedule run`). With `channel.commands`, it also
    reads the cactus chat between them (phone.py).
    """

    def __init__(self, layout: Layout, load_config: Callable[[], Config], say: Callable[[str], None] = print,
                 continue_session: Optional[Callable[..., Any]] = None,
                 start_session: Optional[Callable[[Job, Callable[[str], None]], str]] = None):
        self.layout = layout
        self.load_config = load_config
        self.say = say
        self._continue = continue_session
        # A new session's start (api/schedule_runner.py): returns the id of the session it started.
        self._start = start_session
        self._lock_handle: Any = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.phone: Any = None

    # --- one runner per computer ---------------------------------------------------

    def acquire(self) -> bool:
        """The runner's lock: False when another cactus process runs the schedule already."""
        self.layout.ensure_dirs(self.layout.base)
        handle = open(self.layout.base / LOCK_FILE, "a")  # noqa: SIM115 (held while the runner runs)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._lock_handle = handle
        # Whatever a runner left running died with it.
        for job in load_jobs(self.layout):
            if job.status == "running":
                _update(self.layout, job.id, status="failed", finished=_iso(_now()),
                        detail="interrupted: cactus stopped while it ran")
        return True

    def release(self) -> None:
        if self._lock_handle is not None:
            self._lock_handle.close()
            self._lock_handle = None

    # --- the jobs ------------------------------------------------------------------------

    def due(self, now: Optional[datetime] = None) -> list[Job]:
        now = now or _now()
        return sorted((j for j in load_jobs(self.layout) if j.status == "scheduled" and j.when <= now),
                      key=lambda j: j.when)

    def run_once(self, now: Optional[datetime] = None) -> list[Job]:
        now = now or _now()
        ran = []
        for due in self.due(now):
            job = _claim(self.layout, due.id, now)
            if job is None:
                continue  # cancelled, moved or taken meanwhile
            if now - job.when > MAX_LATE:
                _update(self.layout, job.id, status="missed", finished=_iso(now),
                        detail=f"not run: cactus was not running within {int(MAX_LATE.total_seconds() // 3600)} "
                               f"hours of its time")
                again = "Start it now" if job.kind == "start" else "Continue it now from Sessions"
                self._tell(job, "missed", [f"It was due at {job.when.astimezone():%a %d %b %H:%M}; nothing ran it "
                                           f"in time. {again}, or schedule it again."])
                continue
            self.run_job(job, late=now - job.when > timedelta(minutes=5))
            ran.append(job)
        return ran

    def run_job(self, job: Job, late: bool = False) -> None:
        from .remote import RemoteError, continue_session

        log = log_path(self.layout, job.id)
        self.layout.ensure_dirs(log.parent)
        lines: list[str] = []

        def say(line: str) -> None:
            lines.append(line)
            try:
                atomic_write(log, "\n".join(lines[-MAX_LOG_LINES:]) + "\n", 0o600)
            except OSError:
                pass
            self.say(line)

        started = ""
        try:
            if job.kind == "start":
                if self._start is None:
                    raise ValueError("a scheduled session starts only while the Web UI's server (cactus-ui) runs the "
                                     "schedule")
                started = self._start(job, say)
            else:
                config = Config.load(config_path=Path(job.config)) if job.config else self.load_config()
                (self._continue or continue_session)(config, self.layout, job.target, job.task,
                                                     confirm_send=lambda _plan: True, say=say)
        except (RemoteError, ValueError, OSError) as e:
            self._failed(job, str(e))
        except Exception as e:  # botocore's errors, an SSH failure: the job's outcome, never the runner's end
            self._failed(job, f"{type(e).__name__}: {e}")
        else:
            _update(self.layout, job.id, status="done", finished=_iso(_now()), started=started,
                    detail="ran late: cactus was not running at its time" if late else "")
            job.started = started
            done = ("It started" + (f" ({started})" if started else "")) if job.kind == "start" \
                else "It is running again on its instance"
            self._tell(job, "done", [done + (" (late: cactus was not running at its time)." if late else ".")])

    def _failed(self, job: Job, error: str) -> None:
        _update(self.layout, job.id, status="failed", finished=_iso(_now()), detail=error[:500])
        self._tell(job, "failed", [f"It could not be {'started' if job.kind == 'start' else 'continued'}: "
                                   f"{error[:280]}"])

    def _tell(self, job: Job, outcome: str, reasons: list[str]) -> None:
        from .notify import Notification, publish

        if job.kind == "start":
            name = f"The {job.where} session on {Path(job.target).name or job.target}"
            title = {"done": f"{name} started as scheduled",
                     "failed": f"{name}: the scheduled start failed",
                     "missed": f"{name}: the scheduled start was missed"}[outcome]
        else:
            title = {"done": f"Remote session {job.target} continued as scheduled",
                     "failed": f"Remote session {job.target}: the scheduled continuation failed",
                     "missed": f"Remote session {job.target}: the scheduled continuation was missed"}[outcome]
        session_id = job.started or (job.target if job.kind == "continue" else "")
        publish(Notification(session_id=session_id, severity="info" if outcome == "done" else "medium",
                             kind="schedule", title=title, reasons=reasons), self.layout.notifications)
        if outcome != "done":  # a start that went as planned needs nothing from the user
            self._tell_phone(f"cactus · {title}.\n{reasons[0][:400]}")

    def _tell_phone(self, text: str) -> None:
        """A start that failed or was missed, on the mobile device too, from the cactus bot: the user may be away."""
        from .channel import ChannelError, ChannelStore, connect, untrusted

        try:
            config = self.load_config()
            if not config.channel.enabled:
                return
            first, _, rest = text.partition("\n")
            # The reason can carry what the instance said (an error): shown as such.
            connect(config.channel.type, ChannelStore(self.layout.channel)).send(
                first + ("\n" + untrusted(rest, 400) if rest else ""))
        except (ChannelError, ValueError, OSError) as e:
            self.say(f"schedule: the phone was not told ({e})")

    # --- the loop -----------------------------------------------------------------------

    def start(self) -> bool:
        """In a thread of this process (the Web UI's server); False when another process runs the schedule."""
        if not self.acquire():
            return False
        self._thread = threading.Thread(target=self.loop, name="cactus-schedule", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        if self.phone is not None:
            self.phone.stop()

    def loop(self) -> None:
        from .phone import PhoneCommands

        try:
            while not self._stop.is_set():
                try:
                    self.run_once()
                except Exception as e:  # the next tick tries again
                    self.say(f"schedule: {type(e).__name__}: {e}")
                try:
                    # The agents' logins kept equal with the running remote sessions, when one side may have
                    # refreshed (remotelive.py): a refresh token is good for one refresh.
                    from .remotelive import keep_logins
                    keep_logins(self.layout, say=self.say)
                except Exception as e:  # the next tick tries again
                    self.say(f"remote logins: {type(e).__name__}: {e}")
                try:
                    config = self.load_config()
                except ValueError:
                    config = None
                if config is not None and config.channel.enabled and config.channel.commands:
                    if self.phone is None:
                        self.phone = PhoneCommands(self.layout, self.load_config, say=self.say)
                    if self.phone.poll(self._stop):
                        continue  # it waited for the chat: the jobs are looked at again at once
                elif self.phone is not None:
                    self.phone.stop()
                    self.phone = None
                self._stop.wait(TICK_SECONDS)
        finally:
            self.release()
