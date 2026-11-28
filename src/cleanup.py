"""
The disk the sessions' images take, and giving it back (`cactus clean`, `cleanup:`).

Every session runs on a work image: the tools image (devcontainer.py), the
user's own layer on it (`dockerfile:`), an editor's image on top
(sshremote.py), and the image the Dev Containers CLI derives from that one for
each workspace (`vsc-<folder>-<hash>-uid`). They all carry the tools image's
label (DOCKERFILE_LABEL, inherited by what is built on it), which is how they
are found; nothing else in Docker is touched: not the analysis sandbox's or the
egress proxy's images, not other projects', not Docker's build cache (shared
with everything else built on the machine), and no volume (sessions create
none; their containers and networks go when they stop).

What goes: an image built from another Dockerfile or other extra CAs that a
newer build has untagged, which no start can use again (a tagged one stays:
a start whose rebuild fails runs on it); and, with `days`, one neither
built nor used by a session (meta.json's `images`) in that many days. What
stays: an image a container uses, running or stopped, and every image another
kept one is built on. Docker does not always know the latter (BuildKit leaves
no parent): removing the tools image under a workspace's recent image would
free nothing, its layers being shared, and only make the next start rebuild
it, so ancestry is read from the layers (one image's are a prefix of the
other's). Removal is by id and never forced.

Host files are not touched: the sessions' records (the analyses' evidence),
the workspaces' agent homes and the workspace folders stay.
"""

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from . import devcontainer
from .config import Layout
from .devcontainer import DOCKERFILE_LABEL, dockerfile_digest, extra_ca, with_ca

try:
    import fcntl
except ImportError:  # cactus runs on Linux and macOS (WSL on Windows); without it the lock is a no-op
    fcntl = None  # type: ignore[assignment]

INSPECT_BATCH = 50
# A start holds this lock, shared, from its images' build until its session is
# marked active (live_sessions sees it from then on, and Docker protects the
# image of a container): a cleanup takes it exclusively, so it never removes an
# image a start has just checked and is about to run.
LOCK_FILE = "images.lock"


def _lock(layout: Layout, mode: int) -> Optional[int]:
    """The images lock's descriptor in `mode` (fcntl.LOCK_SH/EX, LOCK_NB), None when it is held otherwise."""
    if fcntl is None:
        return -1
    layout.ensure_dirs(layout.base)
    fd = os.open(layout.base / LOCK_FILE, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(fd, mode)
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise
    return fd


def release(fd: Optional[int]) -> None:
    """Let go of the images lock (closing the descriptor releases it)."""
    if fd is not None and fd >= 0:
        os.close(fd)


def hold_images(layout: Layout, say: Callable[[str], None] = print) -> Optional[int]:
    """A start's shared hold on the work images, waiting for a cleanup in progress to finish."""
    if fcntl is None:
        return None
    fd = _lock(layout, fcntl.LOCK_SH | fcntl.LOCK_NB)
    if fd is None:
        say("Waiting for the cleanup of the work images to finish...")
        fd = _lock(layout, fcntl.LOCK_SH)
    return fd


@dataclass
class WorkImage:
    id: str
    tags: list[str]
    created: Optional[datetime]
    label: str
    layers: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.tags[0] if self.tags else f"<untagged {self.id.removeprefix('sha256:')[:12]}>"


@dataclass
class Plan:
    remove: list[tuple[WorkImage, str]]  # the image and why it goes
    keep: int


def _parse_time(value: str) -> Optional[datetime]:
    """Docker's RFC 3339 times (nanoseconds, Z or an offset) as an aware datetime; None when unreadable."""
    value = value.strip()
    if "." in value:  # Python takes at most microseconds
        head, _, rest = value.partition(".")
        fraction = len(rest) - len(rest.lstrip("0123456789"))  # the digits before the offset, only
        value = f"{head}.{rest[:min(fraction, 6)]}{rest[fraction:]}"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def work_images() -> list[WorkImage]:
    """The work images Docker has (every one carrying DOCKERFILE_LABEL), untagged parents included."""
    listed = devcontainer._docker("image", "ls", "-a", "-q", "--no-trunc", "--filter", f"label={DOCKERFILE_LABEL}")
    ids = list(dict.fromkeys(listed.stdout.split())) if listed.returncode == 0 else []
    found: list[WorkImage] = []
    template = (f'{{{{json (index .Config.Labels "{DOCKERFILE_LABEL}")}}}}\t{{{{.Id}}}}\t{{{{json .RepoTags}}}}\t'
                f'{{{{.Created}}}}\t{{{{json .RootFS.Layers}}}}')
    for start in range(0, len(ids), INSPECT_BATCH):
        inspected = devcontainer._docker("image", "inspect", "--format", template, *ids[start:start + INSPECT_BATCH])
        for line in inspected.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) != 5:
                continue
            try:
                label, tags, layers = json.loads(parts[0]), json.loads(parts[2]), json.loads(parts[4])
            except ValueError:
                continue
            found.append(WorkImage(id=parts[1], tags=[t for t in tags or [] if isinstance(t, str)],
                                   created=_parse_time(parts[3]), label=label if isinstance(label, str) else "",
                                   layers=[x for x in layers or [] if isinstance(x, str)]))
    return found


def images_in_use() -> set[str]:
    """The ids of the images Docker's containers (running or stopped) are made from."""
    listed = devcontainer._docker("ps", "-a", "-q", "--no-trunc")
    containers = listed.stdout.split() if listed.returncode == 0 else []
    if not containers:
        return set()
    inspected = devcontainer._docker("container", "inspect", "--format", "{{.Image}}", *containers)
    return set(inspected.stdout.split())


def recently_used(layout: Layout, since: datetime) -> set[str]:
    """The image ids the sessions that ran since `since` recorded (meta.json's `images`)."""
    from .session import list_sessions  # session.py runs the automatic cleanup at its stop

    used: set[str] = set()
    for meta in list_sessions(layout, limit=100_000):
        when = _parse_time(meta.end_time or meta.start_time or "")
        if when is None or when < since:
            continue
        for value in (meta.images or {}).values():
            if isinstance(value, dict) and isinstance(value.get("id"), str):
                used.add(value["id"])
            elif isinstance(value, str):
                used.add(value)
    return used


def current_label(layout: Layout) -> str:
    """The label a tools image built now would carry ("" when it cannot be told: no image counts as older)."""
    digest = dockerfile_digest()
    if not digest:
        return ""
    try:
        return with_ca(digest, extra_ca(layout.ca_file))
    except (ValueError, OSError):
        return ""


def _is_ancestor(parent: WorkImage, child: WorkImage) -> bool:
    return parent.id != child.id and 0 < len(parent.layers) < len(child.layers) and \
        child.layers[:len(parent.layers)] == parent.layers


def plan(images: list[WorkImage], in_use: set[str], recent: set[str], label: str, days: int,
         everything: bool = False, now: Optional[datetime] = None) -> Plan:
    """
    What to remove, with why; see the module's docstring. `everything`:
    every work image no container uses (nor is built on one that does).
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    reasons: dict[str, str] = {}
    for image in images:
        if image.id in in_use:
            continue
        if everything:
            reasons[image.id] = "not in use"
        elif label and image.label != label and not image.tags:
            # Replaced by a newer build. One still tagged is what a start falls back on when its
            # rebuild fails (offline, a proxy): only `days` (or --all) takes it.
            reasons[image.id] = "built from an older Dockerfile"
        elif days and image.id not in recent and (image.created is None or image.created < cutoff):
            reasons[image.id] = f"not built nor used in {days} days"
    kept = [image for image in images if image.id not in reasons]
    for image in images:  # what a kept image is built on stays too
        if image.id in reasons and any(_is_ancestor(image, other) for other in kept):
            del reasons[image.id]
    removable = [image for image in images if image.id in reasons]
    # Children first: they have more layers than what they are built on.
    removable.sort(key=lambda image: len(image.layers), reverse=True)
    return Plan(remove=[(image, reasons[image.id]) for image in removable], keep=len(images) - len(removable))


def remove(images: list[WorkImage]) -> tuple[list[WorkImage], list[WorkImage]]:
    """Remove by id, never forced; what failed is tried once more after the others. (removed, left)."""
    pending, removed = list(images), []
    for _attempt in range(2):
        left = []
        for image in pending:
            if devcontainer._docker("image", "rm", image.id, timeout=120).returncode == 0:
                removed.append(image)
            else:
                left.append(image)
        pending = left
    return removed, pending


def images_size() -> str:
    """Docker's own figure for all its images (`docker system df`), for a before and after."""
    result = devcontainer._docker("system", "df", "--format", "{{.Type}}\t{{.Size}}")
    for line in result.stdout.splitlines():
        kind, _, size = line.partition("\t")
        if kind.strip() == "Images":
            return size.strip()
    return "?"


def clean(layout: Layout, days: int, everything: bool = False, dry_run: bool = False,
          confirm: Optional[Callable[[Plan], bool]] = None, say: Callable[[str], None] = print) -> dict[str, Any]:
    """
    Plan, show and carry out a cleanup. Refused while a session runs or
    starts (the images lock): it could be about to use an image the plan
    names. `confirm` is asked before anything is removed (None: not asked).
    """
    from .session import live_sessions  # session.py runs the automatic cleanup at its stop

    lock = _lock(layout, fcntl.LOCK_EX | fcntl.LOCK_NB) if fcntl is not None else -1
    if lock is None:
        say("A session is starting: nothing is removed while one does (clean once it runs or ends).")
        return {"refused": "a session is starting", "removed": [], "left": []}
    try:
        if live_sessions(layout):
            say("A session is running: nothing is removed while one does (stop it, then clean).")
            return {"refused": "a session is running", "removed": [], "left": []}
        return _clean(layout, days, everything, dry_run, confirm, say)
    finally:
        release(lock)


def _clean(layout: Layout, days: int, everything: bool, dry_run: bool,
           confirm: Optional[Callable[[Plan], bool]], say: Callable[[str], None]) -> dict[str, Any]:
    images = work_images()
    if not images:
        say("Nothing to remove: no work image.")
        return {"removed": [], "left": []}
    since = datetime.now(timezone.utc) - timedelta(days=days)
    result = plan(images, images_in_use(), recently_used(layout, since) if days else set(), current_label(layout),
                  days, everything)
    if not result.remove:
        say(f"Nothing to remove: {result.keep} work image(s), each in use, current or recent.")
        return {"removed": [], "left": []}
    for image, reason in result.remove:
        say(f"  {image.name}: {reason}")
    say(f"{len(result.remove)} work image(s) to remove, {result.keep} kept.")
    if dry_run or (confirm is not None and not confirm(result)):
        return {"removed": [], "left": [], "planned": [i.name for i, _ in result.remove]}
    before = images_size()
    removed, left = remove([image for image, _ in result.remove])
    say(f"Removed {len(removed)} image(s)" + (f"; {len(left)} still in use by another image or container"
                                              if left else "") + f". Docker's images: {before} -> {images_size()}.")
    return {"removed": [i.name for i in removed], "left": [i.name for i in left]}
