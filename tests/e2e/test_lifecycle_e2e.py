"""
A session's life at its edges (session.py stop_workspace, gitguard.py).

- The session's process killed outright (SIGKILL):
  nothing tears down, so the container, the egress proxy, both networks, the
  git token and the active record outlive it. `cactus stop <workspace>` must
  clear all of them and close the session's record.
- The git review at stop: hooks and config that git would run on the host,
  written where the read-only mounts of .git/hooks and .git/config do not
  reach (a repository the container creates inside the workspace) and from
  the host side during the session, are reported when the session stops and
  kept in meta.json. Nothing is moved or deleted: the user decides.

No AWS and no internet beyond the image builds.

    CACTUS_E2E=1 pytest tests/e2e/test_lifecycle_e2e.py -v -s
"""

import json
import shutil

import pytest

from cactus.session import load_metadata, read_active

from .conftest import new_workspace, running_session, stop
from .session_helpers import cactus, kill_hard, leftovers

pytestmark = pytest.mark.e2e

TOKEN = "ghp_e2eKilledTokenNotReal00"


def test_stop_cleans_up_after_a_killed_session(docker_env, tmp_path_factory):
    workspace = new_workspace(tmp_path_factory, "e2e-killed")
    token = workspace.parent / "killed-git-token"
    token.write_text(TOKEN + "\n")
    token.chmod(0o600)
    # The allowlist and a git token: the most a crash can leave behind without AWS.
    config = ("profiles: []\nanalysis:\n  auto_minutes: 0\negress: allowlist\n"
              f"git:\n  credentials:\n    - {{host: github.com, token_file: {json.dumps(str(token))}}}\n")
    with running_session(docker_env, workspace, config) as state:
        layout, ws_hash = state["layout"], state["ws_hash"]
        active_file = layout.active_file(ws_hash)
        credentials = layout.git_dir(state["session_id"]) / "credentials"
        assert credentials.exists()

        # The pid in the active record: the process that runs the session.
        kill_hard(int(read_active(active_file)["pid"]))
        state["proc"].wait(timeout=60)

        # A crash tears nothing down.
        assert state["container"].inspect()["State"]["Running"]
        assert len(leftovers(ws_hash)) == 4, leftovers(ws_hash)  # container, proxy, both networks
        assert active_file.exists() and credentials.exists()
        assert not load_metadata(state["session_dir"]).end_time

        stopped = cactus("stop", str(workspace))
        assert stopped.returncode == 0, stopped.stdout + stopped.stderr
        assert f"Cleaned up after session {state['session_id']}" in stopped.stdout

        assert leftovers(ws_hash) == []
        assert not active_file.exists() and not credentials.exists()
        assert load_metadata(state["session_dir"]).end_time

        # Done once: a second stop finds nothing.
        again = cactus("stop", str(workspace))
        assert again.returncode == 1 and "No active session" in again.stdout


def test_the_git_review_reports_what_git_would_run_on_the_host(docker_env, tmp_path_factory):
    if shutil.which("git") is None:
        pytest.skip("needs git on this machine: the workspace must be a repository")
    workspace = new_workspace(tmp_path_factory, "e2e-gitreview")
    folder = f"/workspaces/{workspace.name}"
    with running_session(docker_env, workspace, "profiles: []\nanalysis:\n  auto_minutes: 0\n") as state:
        container = state["container"]
        # The container cannot write the workspace's own hooks or config...
        assert container.sh(f"touch {folder}/.git/hooks/pre-commit", check=False).returncode != 0
        assert container.sh(f"echo '[alias]' >> {folder}/.git/config", check=False).returncode != 0
        # ...nor move the repository aside to put a .git of its own in its place.
        assert container.sh(f"mv {folder}/.git {folder}/.git-old", check=False).returncode != 0
        # ...but a repository it makes inside the workspace is all its own, and
        # git on the host runs that one's hooks too.
        container.sh(f"cd {folder} && git init -q nested && "
                     "printf '#!/bin/sh\\necho planted\\n' > nested/.git/hooks/post-checkout && "
                     "chmod +x nested/.git/hooks/post-checkout && "
                     "git -C nested config alias.st '!echo planted'")
        # From the host side, where the mounts are not read-only (another tool, a
        # host process the agent reached): the review compares, it does not trust the mounts.
        hook = workspace / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho planted\n")
        with open(workspace / ".git" / "config", "a", encoding="utf-8") as config:
            config.write("[core]\n\tpager = planted\n")

        stop(state)

        log = state["log_text"]()
        assert "GIT REVIEW" in log, log
        for shown in ("pre-commit", "post-checkout", "core.pager", "alias.st", "new repo"):
            assert shown in log, shown
        findings = [f.replace("\\", "/") for f in load_metadata(state["session_dir"]).git_findings]

        def found(kind: str, *parts: str) -> bool:
            return any(f.startswith(kind + ":") and all(p in f for p in parts) for f in findings)

        assert found("hook", "/.git/hooks/pre-commit"), findings
        assert found("config", "/.git/config:core.pager#"), findings
        assert found("repo", "/nested/.git"), findings
        assert found("hook", "/nested/.git/hooks/post-checkout"), findings
        assert found("config", "/nested/.git/config:alias.st#"), findings
        # What was there before the session is not a finding: the workspace's own repository.
        assert not any(f.startswith("repo:") and f.endswith(f"/{workspace.name}/.git") for f in findings), findings
        # Reported, not removed.
        assert hook.exists() and (workspace / "nested" / ".git" / "hooks" / "post-checkout").exists()
