"""
The session budget, end to end (budget.py, its wiring in session.py).

The real Claude Code CLI runs in the container (agent_cli: true) on the
scripted model (mock_models.py), whose answers carry token usage, against a
budget the first prompt goes over. Nothing is stubbed on the host: the
journal copies the transcript, the budget's own thread counts it every
minute, and the session reacts as docs/reports.md#session-budget says.

- Alert only (`budget.agent_tokens` in the config file, enforce off by
  default): the count passes the budget, a notification is raised, the agent
  can read it in its read-only cactus-budget.txt, and the session runs on:
  the next prompt's tool still runs.
- Enforced (`-b tokens=N,enforce=true`, the CLI's flags): the session stops by
  itself, its container is removed and its record says why.

No AWS, no account and no token spent; each scenario waits for the next
check (up to a few minutes).

    CACTUS_E2E=1 pytest tests/e2e/test_budget_e2e.py -v -s
"""

import pytest

from cactus.budget import CHECK_SECONDS, load_usage
from cactus.session import load_metadata

from .conftest import new_workspace, running_session, stop, wait_for
from .session_helpers import (copy_mock, forget_notifications, notifications_of, run_claude, start_mock,
                              workspace_containers)

pytestmark = pytest.mark.e2e

CONFIG = "profiles: []\nagent_cli: true\nanalysis:\n  auto_minutes: 0\n"
# The scripted model's two answers to one prompt carry more tokens than this.
BUDGET = 10
# A check runs every CHECK_SECONDS from the session's start: the first one
# after the prompt, with room for a slow machine.
CHECK_WAIT = 4 * CHECK_SECONDS + 60


def over_budget(state: dict):
    """budget.json once the host has found the session over its token budget, else None."""
    usage = load_usage(state["session_dir"]) or {}
    return usage if (usage.get("exceeded") or {}).get("agent_tokens") else None


def budget_alerts(state: dict) -> list[dict]:
    return [n for n in notifications_of(state["layout"], state["session_id"]) if n.get("kind") == "budget"]


def tool_runs(workspace) -> int:
    """How many times the scripted model's Bash call ran (one line each)."""
    path = workspace / "runs.txt"
    return len(path.read_text().splitlines()) if path.exists() else 0


def test_over_the_budget_the_user_is_alerted_and_the_session_runs_on(docker_env, tmp_path_factory):
    workspace = new_workspace(tmp_path_factory, "budget-alert")
    folder = copy_mock(workspace)
    config = CONFIG + f"budget:\n  agent_tokens: {BUDGET}\n"
    with running_session(docker_env, workspace, config) as state:
        try:
            container = state["container"]
            start_mock(container, folder, f"echo run >> {folder}/runs.txt")
            first = run_claude(container, folder, "run the check")
            assert tool_runs(workspace) == 1, first.stdout

            usage = wait_for(lambda: over_budget(state), timeout=CHECK_WAIT,
                             what="the host's count to pass the token budget")
            tokens = usage["agent_tokens"]
            assert tokens["budget"] == BUDGET and tokens["used"] > BUDGET, tokens
            assert tokens["by_agent"].get("claude-code", 0) == tokens["used"], tokens
            assert usage["enforce"] is False and usage["actions"] == []

            # Said once, offering the stop it would not do on its own.
            [alert] = budget_alerts(state)
            assert alert["severity"] == "high" and alert["actions"] == ["stop"], alert
            assert any("budget.agent_tokens" in reason for reason in alert["reasons"]), alert

            # The agent sees what it used, and cannot rewrite it.
            seen = container.sh("cat /etc/claude-code/cactus-budget.txt").stdout
            assert f"of {BUDGET:,}" in seen and "over budget: agent_tokens" in seen, seen
            assert container.sh("echo 0 > /etc/claude-code/cactus-budget.txt", check=False).returncode != 0

            # A warning, not a stop: the session and the agent carry on.
            assert state["proc"].poll() is None, state["log_text"]()
            again = run_claude(container, folder, "run the check again")
            assert tool_runs(workspace) == 2, again.stdout
            assert len(budget_alerts(state)) == 1  # each limit is reported once

            stop(state)
            assert over_budget(state), "the last count at stop keeps the record of the budget passed"
        finally:
            forget_notifications(state["layout"], state["session_id"])


def test_with_enforce_the_session_stops_itself(docker_env, tmp_path_factory):
    workspace = new_workspace(tmp_path_factory, "budget-enforce")
    folder = copy_mock(workspace)
    with running_session(docker_env, workspace, CONFIG, "-b", f"tokens={BUDGET},enforce=true") as state:
        try:
            container = state["container"]
            start_mock(container, folder, f"echo run >> {folder}/runs.txt")
            # Not checked: whether the tool ran. A check that falls between the
            # model's answer and the tool call may stop the session first.
            result = run_claude(container, folder, "run the check")

            # Nobody runs `cactus stop`: the budget's own check ends the session.
            try:
                wait_for(lambda: state["proc"].poll() is not None, timeout=CHECK_WAIT,
                         what="the session to stop itself over its budget")
            except AssertionError:
                raise AssertionError(f"still running; the agent said:\n{result.stdout}\n"
                                     f"budget.json: {load_usage(state['session_dir'])}") from None
            assert state["proc"].returncode == 0, state["log_text"]()

            usage = load_usage(state["session_dir"])
            assert usage["enforce"] is True and usage["exceeded"]["agent_tokens"], usage
            assert usage["agent_tokens"]["used"] > BUDGET
            assert any("budget.enforce" in action for action in usage["actions"]), usage

            # The user is told what was done; there is nothing left to offer.
            [alert] = budget_alerts(state)
            assert alert["actions"] == [] and any("being stopped" in r for r in alert["reasons"]), alert

            # Torn down as `cactus stop` would: no container, no active record, the record closed.
            assert workspace_containers(state["ws_hash"]) == []
            assert not state["layout"].active_file(state["ws_hash"]).exists()
            meta = load_metadata(state["session_dir"])
            assert meta.end_time and meta.start_options["token_budget"] == BUDGET
            assert "budget.enforce=true" in meta.start_options["settings"]
        finally:
            forget_notifications(state["layout"], state["session_id"])
