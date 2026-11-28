"""The work images' cleanup (src/cleanup.py): what goes, what stays, and when it is refused."""

import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from cactus import cleanup, devcontainer
from cactus.cleanup import WorkImage, plan
from cactus.config import Layout
from cactus.session import SessionMetadata, save_metadata

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
CURRENT = "current-label"


def image(name, layers, days_old=1, label=CURRENT, tags=None):
    return WorkImage(id=f"sha256:{name}", tags=[f"{name}:latest"] if tags is None else tags,
                     created=NOW - timedelta(days=days_old), label=label, layers=layers)


TOOLS = image("tools", ["a", "b"], days_old=60)
EDITOR = image("tools-vscode", ["a", "b", "c"], days_old=60)
WORKSPACE = image("vsc-proj-uid", ["a", "b", "c", "d"], days_old=60)


def removed(result):
    return [i.id.removeprefix("sha256:") for i, _ in result.remove]


class TestPlan:
    def test_an_untagged_image_from_an_older_dockerfile_goes_whatever_its_age(self):
        old = image("cactus-devcontainer-old", ["x"], days_old=0, label="older", tags=[])
        result = plan([old, TOOLS], set(), {TOOLS.id}, CURRENT, days=30, now=NOW)
        assert removed(result) == ["cactus-devcontainer-old"] and "older Dockerfile" in result.remove[0][1]

    def test_a_tagged_image_from_an_older_dockerfile_stays_while_recent(self):
        """A start whose rebuild fails (offline, a proxy) runs on it: only its age takes it."""
        old = image("cactus-devcontainer", ["x"], days_old=0, label="older")
        assert plan([old], set(), set(), CURRENT, days=30, now=NOW).remove == []
        assert removed(plan([old], set(), set(), CURRENT, days=30, everything=True, now=NOW)) == ["cactus-devcontainer"]

    def test_unused_for_days_goes_recent_or_young_stays(self):
        young = image("young", ["y"], days_old=2)
        result = plan([TOOLS, young], set(), set(), CURRENT, days=30, now=NOW)
        assert removed(result) == ["tools"]
        assert plan([TOOLS, young], set(), {TOOLS.id}, CURRENT, days=30, now=NOW).remove == []  # used lately
        assert plan([TOOLS, young], set(), set(), CURRENT, days=0, now=NOW).remove == []  # 0 keeps them

    def test_an_image_a_container_uses_always_stays(self):
        old = image("old", ["o"], label="older")
        assert plan([old], {old.id}, set(), CURRENT, days=30, everything=True, now=NOW).remove == []

    def test_what_a_kept_image_is_built_on_stays(self):
        """The workspace's image was used lately: its editor and tools images under it stay (layers shared)."""
        result = plan([TOOLS, EDITOR, WORKSPACE], set(), {WORKSPACE.id}, CURRENT, days=30, now=NOW)
        assert result.remove == [] and result.keep == 3

    def test_children_go_before_their_parents(self):
        result = plan([TOOLS, EDITOR, WORKSPACE], set(), set(), CURRENT, days=30, now=NOW)
        assert removed(result) == ["vsc-proj-uid", "tools-vscode", "tools"]

    def test_everything_keeps_only_what_containers_use_and_their_bases(self):
        result = plan([TOOLS, EDITOR, WORKSPACE], {EDITOR.id}, set(), CURRENT, days=30, everything=True, now=NOW)
        assert removed(result) == ["vsc-proj-uid"]

    def test_no_current_label_counts_no_image_as_older(self):
        old = image("old", ["o"], days_old=1, label="older")
        assert plan([old], set(), set(), "", days=30, now=NOW).remove == []


def test_docker_times_with_nanoseconds():
    assert cleanup._parse_time("2026-11-21T08:32:59.031359599+01:00") == \
        datetime(2026, 11, 21, 7, 32, 59, 31359, tzinfo=timezone.utc)
    assert cleanup._parse_time("2026-11-21T07:32:59Z").tzinfo is not None
    assert cleanup._parse_time("yesterday") is None


def test_recently_used_reads_the_sessions_records(tmp_path):
    layout = Layout(tmp_path)
    for sid, when, images in (("cactus-0000000000000001", NOW - timedelta(days=2),
                               {"tools": {"name": "t", "id": "sha256:t"}, "container": "sha256:c"}),
                              ("cactus-0000000000000002", NOW - timedelta(days=90), {"tools": {"id": "sha256:old"}})):
        save_metadata(SessionMetadata(session_id=sid, start_time=when.isoformat(), images=images),
                      layout.session_dir(sid))
    assert cleanup.recently_used(layout, NOW - timedelta(days=30)) == {"sha256:t", "sha256:c"}


class FakeDocker:
    """devcontainer._docker for the cleanup: two work images, the tools one with a child, nothing in use."""

    def __init__(self, refuse_first=()):
        self.calls, self.refuse = [], set(refuse_first)
        self.images = {
            "sha256:p": ("older", ["cactus-devcontainer:latest"], ["a"]),
            "sha256:c": ("older", [], ["a", "b"]),
        }

    def __call__(self, *args, timeout=None, env=None):
        self.calls.append(args)
        out = ""
        if args[:2] == ("image", "ls"):
            out = "\n".join(self.images)
        elif args[:2] == ("image", "inspect"):
            out = "\n".join(f"{json.dumps(label)}\t{i}\t{json.dumps(tags)}\t2026-01-01T00:00:00Z\t{json.dumps(layers)}"
                            for i, (label, tags, layers) in self.images.items() if i in args)
        elif args[:2] == ("image", "rm"):
            if args[2] in self.refuse:
                self.refuse.discard(args[2])
                return subprocess.CompletedProcess(args, 1, "", "conflict")
            self.images.pop(args[2], None)
        elif args[:2] == ("system", "df"):
            out = "Images\t1GB"
        return subprocess.CompletedProcess(args, 0, out, "")


@pytest.fixture
def docker(monkeypatch):
    fake = FakeDocker(refuse_first={"sha256:p"})
    monkeypatch.setattr(devcontainer, "_docker", fake)
    monkeypatch.setattr(cleanup, "current_label", lambda layout: CURRENT)
    return fake


def test_clean_removes_by_id_never_forced_and_retries(tmp_path, docker):
    lines = []
    result = cleanup.clean(Layout(tmp_path), 30, say=lines.append)
    assert sorted(result["removed"]) == ["<untagged c>", "cactus-devcontainer:latest"] and result["left"] == []
    removals = [c for c in docker.calls if c[:2] == ("image", "rm")]
    assert all(len(c) == 3 and c[2].startswith("sha256:") for c in removals)  # by id, no -f
    assert removals[0][2] == "sha256:c"  # the child first
    assert any("Removed 2 image(s)" in line for line in lines)


def test_dry_run_and_a_no_remove_nothing(tmp_path, docker):
    assert cleanup.clean(Layout(tmp_path), 30, dry_run=True, say=lambda _: None)["planned"]
    assert cleanup.clean(Layout(tmp_path), 30, confirm=lambda plan: False, say=lambda _: None)["removed"] == []
    assert not any(c[:2] == ("image", "rm") for c in docker.calls)


def test_refused_while_a_session_runs(tmp_path, docker, monkeypatch):
    from cactus import session
    monkeypatch.setattr(session, "live_sessions", lambda layout: [({"session_id": "x"}, None)])
    assert cleanup.clean(Layout(tmp_path), 30, say=lambda _: None)["refused"] == "a session is running"
    assert docker.calls == []


@pytest.mark.skipif(cleanup.fcntl is None, reason="no flock here")
def test_refused_while_a_session_starts_and_a_start_waits_for_it(tmp_path, docker):
    layout = Layout(tmp_path)
    hold = cleanup.hold_images(layout)  # a start between its images' build and its active mark
    try:
        assert cleanup.clean(layout, 30, say=lambda _: None)["refused"] == "a session is starting"
        assert docker.calls == []
        second = cleanup.hold_images(layout)  # two starts at once share it
        cleanup.release(second)
    finally:
        cleanup.release(hold)
    assert "refused" not in cleanup.clean(layout, 30, say=lambda _: None)
