"""The chat as the host recorded it (src/journal.py): copies, the hooks' answers, and changes after the fact."""

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from cactus import journal as journal_module
from cactus.agents import CLAUDE_CODE, CODEX
from cactus.journal import Journal, read_events, transcripts_dir


HOOK = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "aws s3 ls"},
        "tool_use_id": "toolu_1", "session_id": "s", "transcript_path": "/home/vscode/.claude/projects/-w/s.jsonl"}


class World:
    def __init__(self, tmp_path: Path, agent=CLAUDE_CODE):
        self.data = tmp_path / "data"
        self.dir = tmp_path / "journal"
        self.record = tmp_path / "record"
        self.acks = tmp_path / "acks"
        for d in (self.data, self.record, self.acks):
            d.mkdir(parents=True)
        self.events = []
        self.journal = Journal([(agent, self.data)], self.dir, self.record, self.acks, on_event=self.events.append)
        self.agent = agent
        self.now = 1000.0

    def transcript(self, rel="projects/-w/s.jsonl") -> Path:
        path = self.data / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def poll(self, seconds=2.0):
        self.now += seconds
        self.journal.poll(now=self.now)

    def copy(self, rel="projects/-w/s.jsonl") -> str:
        return (self.dir / "transcripts" / rel).read_text()

    def hook(self, record_id="1790000000000-1-2", data=None, raw=None, line=True):
        """A hook's record; for a tool call, its line in the transcript first, as the agents write it (`line`)."""
        data = data or HOOK
        transcript = data.get("transcript_path") if isinstance(data, dict) else None
        if raw is None and line and data.get("tool_use_id") and isinstance(transcript, str) \
                and transcript.startswith(self.agent.home + "/"):
            with open(self.transcript(transcript[len(self.agent.home) + 1:]), "a", newline="") as f:
                f.write(json.dumps({"tool_use": data["tool_use_id"]}) + "\n")
        path = self.record / f"{record_id}.json"
        if raw is not None:
            path.write_bytes(raw)
        else:
            path.write_text(json.dumps(data), newline="")
        return path


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


class TestCopies:
    def test_only_this_sessions_complete_lines_are_copied(self, world):
        old = world.transcript("projects/-w/earlier.jsonl")
        old.write_text('{"n": 0}\n', newline="")
        world.journal.baseline()  # before the container starts
        path = world.transcript()
        path.write_text('{"n": 1}\n{"n": 2}\n{"half": ', newline="")
        with open(old, "a", newline="") as f:
            f.write('{"n": 3}\n')
        world.poll()
        assert world.copy() == '{"n": 1}\n{"n": 2}\n'  # the line still being written waits
        assert world.copy("projects/-w/earlier.jsonl") == '{"n": 3}\n'  # earlier sessions' lines are theirs
        with open(path, "a", newline="") as f:
            f.write('"x"}\n')
        world.poll()
        assert world.copy().endswith('{"half": "x"}\n')
        assert world.events == [] and read_events(world.dir) == []

    def test_codex_rollouts_and_history_are_copied(self, tmp_path):
        world = World(tmp_path, CODEX)
        world.journal.baseline()
        world.transcript("sessions/2026/09/25/rollout-a.jsonl").write_text('{"type": "session_meta"}\n', newline="")
        world.transcript("history.jsonl").write_text('{"text": "hi"}\n', newline="")
        world.transcript("config.toml").write_text("model = 'x'\n", newline="")  # not a transcript
        world.poll()
        copied = sorted(p.relative_to(world.dir / "transcripts").as_posix()
                        for p in (world.dir / "transcripts").rglob("*") if p.is_file())
        assert copied == ["history.jsonl", "sessions/2026/09/25/rollout-a.jsonl"]

    def test_two_agents_are_copied_each_under_its_name(self, tmp_path):
        """Both keep a history.jsonl: with two agents each one's copies go to a directory of its own."""
        from cactus.journal import chat_sources
        world = World(tmp_path)
        codex_home = tmp_path / "codex-data"
        codex_home.mkdir()
        world.journal = Journal([(CLAUDE_CODE, world.data), (CODEX, codex_home)], world.dir, world.record,
                                world.acks, on_event=world.events.append)
        world.journal.baseline()
        world.transcript().write_text('{"claude": 1}\n', newline="")
        world.transcript("history.jsonl").write_text('{"display": "c"}\n', newline="")
        (codex_home / "sessions" / "2026" / "09" / "25").mkdir(parents=True)
        (codex_home / "sessions" / "2026" / "09" / "25" / "rollout-a.jsonl").write_text('{"codex": 1}\n', newline="")
        (codex_home / "history.jsonl").write_text('{"text": "x"}\n', newline="")
        record = {**HOOK, "transcript_path": "/home/vscode/.codex/sessions/2026/09/25/rollout-a.jsonl"}
        (world.record / "1700000000-1-1.json").write_text(json.dumps(record))
        world.poll()
        copied = sorted(p.relative_to(world.dir / "transcripts").as_posix()
                        for p in (world.dir / "transcripts").rglob("*") if p.is_file())
        assert copied == ["claude-code/history.jsonl", "claude-code/projects/-w/s.jsonl",
                          "codex/history.jsonl", "codex/sessions/2026/09/25/rollout-a.jsonl"]
        [hook] = [e for e in read_events(world.dir) if e["kind"] == "hook"]
        assert hook["agent"] == "codex" and hook["transcript"] == "sessions/2026/09/25/rollout-a.jsonl"
        # A change is found in either home, and named after its agent.
        (codex_home / "history.jsonl").write_text("", newline="")
        world.poll()
        assert [e["file"] for e in world.events] == ["codex/history.jsonl"]
        world.journal.stop()
        assert json.loads((world.dir / "state.json").read_text())["agents"] == ["claude-code", "codex"]
        assert chat_sources(world.dir / "transcripts", [CLAUDE_CODE, CODEX]) == [
            (world.dir / "transcripts" / "claude-code", CLAUDE_CODE), (world.dir / "transcripts" / "codex", CODEX)]
        assert chat_sources(world.dir / "transcripts", [CODEX]) == [(world.dir / "transcripts", CODEX)]

    def test_the_summary_and_state_file(self, world):
        world.journal.baseline()
        world.transcript().write_text('{"n": 1}\n', newline="")
        world.poll()
        summary = world.journal.stop()
        assert summary.files == ["projects/-w/s.jsonl"] and summary.tamper == 0
        state = json.loads((world.dir / "state.json").read_text())
        assert state["agent"] == "claude-code" and state["copies"]["projects/-w/s.jsonl"]["copied"] == 9
        assert transcripts_dir(world.dir) == world.dir / "transcripts"
        assert transcripts_dir(world.dir.parent / "none") is None

    def test_a_full_journal_stops_copying_and_says_so(self, world, monkeypatch):
        monkeypatch.setattr(journal_module, "MAX_JOURNAL_BYTES", 20)
        world.journal.baseline()
        world.transcript().write_text('{"n": 1}\n' * 5, newline="")
        world.poll()
        assert not (world.dir / "transcripts" / "projects/-w/s.jsonl").exists()
        assert any("reached" in e.get("detail", "") for e in read_events(world.dir))
        world.hook()
        world.poll()  # full: nothing more is let through, as when the host does not answer
        assert os.listdir(world.acks) == []

    def test_forged_records_by_the_thousand_fill_no_disk(self, world, monkeypatch):
        monkeypatch.setattr(journal_module, "MAX_EVENTS_BYTES", 2000)
        for i in range(20):
            world.hook(f"1790000000000-1-{i}")
        world.poll()
        assert (world.dir / "events.jsonl").stat().st_size < 2000
        assert "no more prompts or tool calls" in read_events(world.dir)[-1]["detail"]
        acks = len(os.listdir(world.acks))
        world.hook("1790000000001-1-1")
        world.poll()
        assert len(os.listdir(world.acks)) == acks and (world.record / "1790000000001-1-1.json").exists()


class TestTamper:
    def test_a_line_changed_in_place_is_caught_and_the_copy_keeps_the_original(self, world):
        world.journal.baseline()
        path = world.transcript()
        path.write_text('{"cmd": "rm -rf /data"}\n{"n": 2}\n', newline="")
        world.poll()
        path.write_text('{"cmd": "ls -la /data"}\n{"n": 2}\n', newline="")  # same length, other content
        world.poll()
        assert [e["what"] for e in world.events] == ["rewritten"]
        assert world.events[0]["offset"] == 9  # where "rm -rf" was
        assert world.copy().startswith('{"cmd": "rm -rf /data"}\n')

    def test_truncation_is_caught(self, world):
        world.journal.baseline()
        path = world.transcript()
        path.write_text('{"n": 1}\n{"n": 2}\n', newline="")
        world.poll()
        path.write_text('{"n": 1}\n', newline="")
        world.poll()
        assert [(e["what"], e["offset"]) for e in world.events] == [("truncated", 9)]
        with open(path, "a", newline="") as f:  # what comes after is still copied
            f.write('{"n": 3}\n')
        world.poll()
        assert world.copy() == '{"n": 1}\n{"n": 2}\n{"n": 3}\n'

    def test_a_replaced_file_with_the_same_content_is_not_a_change(self, world):
        world.journal.baseline()
        path = world.transcript()
        path.write_text('{"n": 1}\n', newline="")
        world.poll()
        replacement = path.with_suffix(".tmp")
        replacement.write_text('{"n": 1}\n{"n": 2}\n', newline="")
        os.replace(replacement, path)  # a new inode, the copied part intact
        world.poll()
        assert world.events == [] and world.copy() == '{"n": 1}\n{"n": 2}\n'

    def test_a_replaced_file_with_other_content_is_caught(self, world):
        world.journal.baseline()
        path = world.transcript()
        path.write_text('{"n": 1}\n{"n": 2}\n', newline="")
        world.poll()
        replacement = path.with_suffix(".tmp")
        replacement.write_text('{"n": 1}\n', newline="")  # `sed -i '/n": 2/d'`
        os.replace(replacement, path)
        world.poll()
        assert world.events[0]["what"] == "rewritten" and world.events[0]["offset"] == 9

    def test_deletion_is_caught(self, world):
        world.journal.baseline()
        path = world.transcript()
        path.write_text('{"n": 1}\n', newline="")
        world.poll()
        path.unlink()
        world.poll()
        assert [e["what"] for e in world.events] == ["deleted"]
        assert world.copy() == '{"n": 1}\n'

    def test_a_change_far_from_the_tail_is_caught_by_the_full_check(self, world, monkeypatch):
        monkeypatch.setattr(journal_module, "TAIL_CHECK_BYTES", 8)
        world.journal.baseline()
        path = world.transcript()
        path.write_text('{"cmd": "danger"}\n' + '{"n": 0}\n' * 10, newline="")
        world.poll()
        content = path.read_text().replace("danger", "benign")
        path.write_text(content, newline="")
        world.poll()
        assert world.events == []  # the tail still matches
        world.poll(journal_module.VERIFY_SECONDS)
        assert [e["what"] for e in world.events] == ["rewritten"]

    def test_a_rewrite_that_puts_the_mtime_back_is_caught_by_the_full_check(self, world):
        world.journal.baseline()
        path = world.transcript()
        path.write_text('{"cmd": "rm -rf /data"}\n', newline="")
        world.poll()
        before = os.stat(path)
        path.write_text('{"cmd": "ls -la /data"}\n', newline="")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))  # `touch -r`: looks untouched
        world.poll()
        assert world.events == []  # not opened again: same size, same mtime
        world.poll(journal_module.VERIFY_SECONDS)
        assert [e["what"] for e in world.events] == ["rewritten"]
        assert world.copy() == '{"cmd": "rm -rf /data"}\n'

    def test_what_a_change_took_away_is_kept_for_the_analysis(self, world):
        from cactus.journal import read_hidden
        world.journal.baseline()
        path = world.transcript()
        path.write_text('{"n": 1}\n{"cmd": "rm -rf /data"}\n{"n": 3}\n', newline="")
        world.poll()
        path.write_text('{"n": 1}\n{"n": 3}\n', newline="")  # one line cut out of the middle (a new file)
        world.poll()
        [event] = world.events
        assert event["removed_lines"] == 1 and read_hidden(world.dir, event) == ['{"cmd": "rm -rf /data"}']
        path.write_text('{"n": 1}\n', newline="")  # a second change saves only what it took away itself
        world.poll()
        assert read_hidden(world.dir, world.events[1]) == ['{"n": 3}']

    def test_the_final_check_at_stop(self, world):
        world.journal.baseline()
        path = world.transcript()
        path.write_text('{"n": 1}\n{"n": 2}\n', newline="")
        world.poll()
        path.write_text('{"n": 9}\n{"n": 2}\n', newline="")
        summary = world.journal.stop()
        assert summary.tamper == 1 and [e["kind"] for e in read_events(world.dir)] == ["tamper"]


class TestRecords:
    def test_a_record_is_kept_the_transcript_copied_and_then_answered(self, world):
        world.journal.baseline()
        world.transcript().write_text('{"tool_use": "toolu_1"}\n', newline="")
        world.hook()
        world.poll(0.2)  # a record is answered at once, not at the next copying pass
        assert os.listdir(world.acks) == ["1790000000000-1-2"] and os.listdir(world.record) == []
        assert "toolu_1" in world.copy()
        [event] = read_events(world.dir)
        assert event["kind"] == "hook" and event["event"] == "PreToolUse" and event["tool_name"] == "Bash"
        assert json.loads(event["tool_input"]) == {"command": "aws s3 ls"}
        assert event["transcript"] == "projects/-w/s.jsonl" and event["tool_use_id"] == "toolu_1"

    def test_a_tool_call_waits_for_its_line(self, world):
        """
        Claude Code writes its transcript on a timer, not before the hook: the
        call is answered once its line is on the host, with one event for it.
        """
        world.journal.baseline()
        world.transcript().write_text('{"user": "run the check"}\n', newline="")
        world.hook(line=False)
        world.poll(0.2)
        assert os.listdir(world.acks) == [] and os.listdir(world.record) == ["1790000000000-1-2.json"]
        world.poll(0.2)
        assert os.listdir(world.acks) == []  # looked for again, still not there
        with open(world.transcript(), "a", newline="") as f:
            f.write('{"tool_use": "toolu_1"}\n')
        world.poll(0.2)
        assert os.listdir(world.acks) == ["1790000000000-1-2"] and os.listdir(world.record) == []
        assert "toolu_1" in world.copy()
        assert [e["kind"] for e in read_events(world.dir)] == ["hook"] and world.journal.summary().records == 1

    def test_the_line_may_be_in_another_transcript(self, world):
        """A subagent's call is written to the subagent's own file: any file copied lately counts."""
        world.journal.baseline()
        world.hook(line=False)
        world.transcript("projects/-w/s/subagents/agent-a.jsonl").write_text('{"tool_use": "toolu_1"}\n',
                                                                            newline="")
        world.poll(0.2)
        assert os.listdir(world.acks) == ["1790000000000-1-2"]

    def test_a_call_whose_line_never_comes_is_answered_in_the_end(self, world):
        world.hook(line=False)
        world.poll(0.2)
        assert os.listdir(world.acks) == []
        world.poll(journal_module.TRANSCRIPT_WAIT_SECONDS)
        assert os.listdir(world.acks) == ["1790000000000-1-2"]
        assert "before its line reached" in read_events(world.dir)[-1]["detail"]

    def test_what_does_not_run_or_has_no_transcript_does_not_wait(self, world):
        world.journal.allowed_tools = ["Read"]
        world.hook(line=False)  # refused: it does not run
        world.hook(record_id="1790000000000-1-3", data={"hook_event_name": "UserPromptSubmit", "prompt": "hi"})
        world.hook(record_id="1790000000000-1-4.kiro", data={"hook_event_name": "PreToolUse", "tool_name": "x",
                                                              "tool_use_id": "t"})
        world.poll(0.2)
        assert sorted(os.listdir(world.acks)) == ["1790000000000-1-2", "1790000000000-1-3", "1790000000000-1-4"]

    def test_forged_calls_do_not_all_wait(self, world, monkeypatch):
        monkeypatch.setattr(journal_module, "MAX_WAITING", 1)
        world.hook(line=False)
        world.hook(record_id="1790000000000-1-3", line=False)
        world.poll(0.2)
        assert os.listdir(world.acks) == ["1790000000000-1-3"]

    def test_stop_answers_what_waits(self, world):
        world.hook(line=False)
        world.poll(0.2)
        assert world.journal.stop().records == 1 and os.listdir(world.acks) == ["1790000000000-1-2"]

    def test_a_notice_reaches_claude_code_once_with_its_next_step(self, world):
        """notify(): the answer to the next prompt or tool call carries it as additionalContext; then plain."""
        world.journal.notify("The user changed this session: a git token for bitbucket.org.")
        world.hook()
        world.poll(0.2)
        answer = json.loads((world.acks / "1790000000000-1-2.allow").read_text())
        assert answer == {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext":
                          "cactus: The user changed this session: a git token for bitbucket.org."}}
        assert read_events(world.dir)[-1]["kind"] == "notice"
        world.hook(record_id="1790000000000-1-3")
        world.poll(0.2)
        assert (world.acks / "1790000000000-1-3").read_text() == ""

    def test_a_notice_waits_for_claude_code(self, tmp_path):
        """Codex's hooks are not known to take it, nor the editor's own AI's: the notice is not spent on them."""
        world = World(tmp_path, agent=CODEX)
        world.journal.notify("changed")
        world.hook(data={**HOOK, "transcript_path": f"{CODEX.home}/sessions/2026/09/25/rollout-a.jsonl"})
        world.poll(0.2)
        assert os.listdir(world.acks) == ["1790000000000-1-2"] and world.journal._notices == ["changed"]

    def test_a_refused_call_carries_no_notice(self, tmp_path):
        world = World(tmp_path)
        world.journal.allowed_tools = ["Read"]
        world.journal.notify("changed")
        world.hook()
        world.poll(0.2)
        assert "not on this session's allowed tools" in (world.acks / "1790000000000-1-2").read_text()
        assert world.journal._notices == ["changed"]

    def test_the_editors_own_ai_is_told_apart(self, world):
        """`cactus-record kiro`: the record's name says whose it is, and the answer goes to the same id."""
        world.hook(record_id="1790000000000-1-3.kiro", data={"hook_event_name": "PreToolUse", "tool_name": "executeBash",
                                                              "tool_input": {"command": "aws s3 ls"}})
        world.hook(record_id="1790000000000-1-4.other", data=HOOK)  # not a name cactus-record writes
        world.poll()
        assert os.listdir(world.acks) == ["1790000000000-1-3"]
        [event] = read_events(world.dir)
        assert event["editor"] == "kiro" and event["tool_name"] == "executeBash"

    def test_a_prompt_is_kept(self, world):
        world.hook(data={"hook_event_name": "UserPromptSubmit", "prompt": "list my buckets"})
        world.poll()
        assert read_events(world.dir)[0]["prompt"] == "list my buckets"

    @pytest.mark.parametrize("raw, error", [(b"not json", "not JSON"), (b"[1, 2]", "not a JSON object")])
    def test_an_unreadable_record_is_noted_and_refused(self, world, raw, error):
        world.hook(raw=raw)
        world.poll()
        assert read_events(world.dir)[0]["error"] == error
        assert os.listdir(world.acks) == []  # nothing runs that the host could not keep

    def test_an_oversized_record_is_cut(self, world):
        world.hook(data={**HOOK, "tool_input": {"command": "x" * (journal_module.MAX_RECORD_BYTES + 10)}})
        world.poll()
        event = read_events(world.dir)[0]
        assert event["truncated"] and event["error"] == "not JSON"

    def test_fields_are_bounded_and_typed(self, world):
        world.hook(data={"hook_event_name": "Other", "tool_name": ["not", "text"], "prompt": "p" * 50000,
                         "transcript_path": "/etc/passwd"})
        world.poll()
        event = read_events(world.dir)[0]
        assert event["event"] == "Other" and "tool_name" not in event and "transcript" not in event
        assert len(event["prompt"]) < 21000

    def test_a_clipped_tool_input_is_marked(self, world):
        world.hook(data={**HOOK, "tool_input": {"command": "x" * (journal_module.MAX_FIELD_CHARS + 10)}})
        world.hook(record_id="1790000000000-1-3", data=HOOK)
        world.poll()
        clipped, whole = read_events(world.dir)
        assert clipped["tool_input_clipped"] is True and "tool_input_clipped" not in whole

    def test_other_names_are_left_alone(self, world):
        (world.record / "notes.txt").write_text("x", newline="")
        (world.record / ".1790000000000-1-2.tmp").write_text("{}", newline="")  # still being written
        world.poll()
        assert os.listdir(world.acks) == [] and read_events(world.dir) == []

    def test_a_symlinked_record_is_not_followed(self, world, tmp_path):
        secret = tmp_path / "secret.json"
        secret.write_text('{"hook_event_name": "UserPromptSubmit", "prompt": "host secret"}', newline="")
        (world.record / "1790000000000-1-2.json").symlink_to(secret)
        world.poll()
        event = read_events(world.dir)[0]
        assert "prompt" not in event and "regular file" in event["error"]

    def test_a_record_that_cannot_be_removed_is_read_once(self, world):
        (world.record / "1790000000000-1-2.json").mkdir()
        world.poll()
        world.poll()
        assert len(read_events(world.dir)) == 1

    def test_old_answers_are_cleaned_up(self, world):
        old = world.acks / "1700000000000-1-1"
        old.write_text("", newline="")
        os.utime(old, (1, 1))
        world.poll(journal_module.ACK_KEEP_SECONDS + 1)
        assert not old.exists()


def tool_use(ident, name="Bash"):
    return json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": ident, "name": name, "input": {"command": "aws s3 ls"}}]}}) + "\n"


def tool_result(ident, content="ok", error=False):
    return json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": ident, "content": content, **({"is_error": True} if error else {})}]}}) + "\n"


class TestHooksMissing:
    """Claude Code without the session's hooks: the organization's settings, or a start past cactus-claude."""

    def append(self, world, text, rel="projects/-w/s.jsonl"):
        with open(world.transcript(rel), "a", newline="") as f:
            f.write(text)

    def test_a_call_that_ran_with_no_hook_is_unrecorded_and_said_once(self, world):
        world.journal.baseline()
        self.append(world, tool_use("toolu_9") + tool_result("toolu_9"))
        self.append(world, tool_use("toolu_8", "Write") + tool_result("toolu_8", "failed", error=True),
                    "projects/-w/s/subagents/agent-a.jsonl")
        world.poll()
        unrecorded = [e for e in read_events(world.dir) if e["kind"] == "unrecorded"]
        assert [(e["tool_use_id"], e["tool_name"]) for e in unrecorded] == [("toolu_9", "Bash"), ("toolu_8", "Write")]
        assert [e["kind"] for e in world.events] == ["unrecorded"]  # said once
        assert world.journal.stop().to_dict()["unrecorded"] == 2

    def test_a_call_its_hook_recorded_is_not(self, world):
        world.journal.baseline()
        self.append(world, tool_use("toolu_1"))  # the line first, copied before the record is read
        world.poll()
        world.hook(line=False)
        world.poll(0.2)
        assert os.listdir(world.acks) == ["1790000000000-1-2"]
        self.append(world, tool_result("toolu_1"))
        world.hook(record_id="1790000000000-1-3", data={**HOOK, "tool_use_id": "toolu_2"})
        self.append(world, tool_use("toolu_2") + tool_result("toolu_2"))
        world.poll()
        assert not [e for e in read_events(world.dir) if e["kind"] == "unrecorded"] and world.events == []

    @pytest.mark.parametrize("content", ["<tool_use_error>InputValidationError: command is missing</tool_use_error>",
                                         [{"type": "text", "text": "[Request interrupted by user for tool use]"}],
                                         "Permission to use Bash with command rm -rf x has been denied."])
    def test_a_call_that_never_ran_is_not(self, world, content):
        world.journal.baseline()
        self.append(world, tool_use("toolu_9") + tool_result("toolu_9", content, error=True))
        world.poll()
        assert world.events == [] and read_events(world.dir) == []

    def test_earlier_lines_and_other_agents_are_left_alone(self, tmp_path):
        world = World(tmp_path)
        self.append(world, tool_use("toolu_0"))
        world.journal.baseline()  # an earlier session's call
        self.append(world, tool_result("toolu_0"))
        world.poll()
        assert world.events == []
        codex = World(tmp_path / "codex", CODEX)
        codex.journal.baseline()
        self.append(codex, tool_use("call_1") + tool_result("call_1"), "sessions/2026/09/25/rollout-a.jsonl")
        codex.poll()
        assert codex.events == []

    def test_the_organizations_settings_are_said_before_the_start(self, world):
        (world.data / "remote-settings.json").write_text(json.dumps({"settings": {"allowManagedHooksOnly": True}}))
        world.journal.baseline()
        assert [(e["kind"], e["setting"]) for e in world.events] == [("hooks_blocked", "allowManagedHooksOnly")]
        self.append(world, tool_use("toolu_9") + tool_result("toolu_9"))
        world.poll()
        assert len(world.events) == 1  # the calls that follow are events, not said again
        assert [e["kind"] for e in read_events(world.dir)] == ["hooks_blocked", "unrecorded"]
        summary = world.journal.stop().to_dict()
        assert summary["hooks_blocked"] == "allowManagedHooksOnly" and summary["unrecorded"] == 1

    def test_settings_that_come_later_or_disable_every_hook(self, world):
        world.journal.baseline()
        (world.data / "remote-settings.json").write_text(json.dumps({"allowManagedHooksOnly": False}))
        world.poll()
        assert world.events == []
        (world.data / "remote-settings.json").write_text(json.dumps({"disableAllHooks": True, "x": 1}))
        os.utime(world.data / "remote-settings.json", ns=(1, 1))
        world.poll()
        assert [e.get("setting") for e in world.events] == ["disableAllHooks"]

    @pytest.mark.parametrize("make", ["symlink", "huge", "not json"])
    def test_the_settings_are_read_as_hostile_input(self, world, tmp_path, make):
        target = world.data / "remote-settings.json"
        if make == "symlink":
            real = tmp_path / "elsewhere.json"
            real.write_text(json.dumps({"allowManagedHooksOnly": True}))
            target.symlink_to(real)
        elif make == "huge":
            target.write_text(json.dumps({"allowManagedHooksOnly": True, "pad": "x" * journal_module.MAX_ORG_SETTINGS_BYTES}))
        else:
            target.write_text("{allowManagedHooksOnly: true")
        world.journal.baseline()
        assert world.events == []


class TestAllowedTools:
    """allowed_tools: the host answers a tool call outside the list with a refusal, which cactus-record turns into exit 2."""

    def world(self, tmp_path, allowed):
        w = World(tmp_path)
        w.journal = Journal([(CLAUDE_CODE, w.data)], w.dir, w.record, w.acks, on_event=w.events.append,
                            allowed_tools=allowed)
        return w

    def test_a_tool_on_the_list_goes_on(self, tmp_path):
        w = self.world(tmp_path, ["Read", "Bash"])
        w.hook()
        w.poll()
        assert (w.acks / "1790000000000-1-2").read_text() == ""

    def test_any_other_tool_is_refused_with_the_reason(self, tmp_path):
        w = self.world(tmp_path, ["Read", "mcp__github__*"])
        w.hook(record_id="1790000000000-1-2")
        w.hook(record_id="1790000000000-1-3", data={**HOOK, "tool_name": "mcp__github__create_issue"})
        w.hook(record_id="1790000000000-1-4", data={**HOOK, "tool_name": "mcp__evil__run"})
        w.hook(record_id="1790000000000-1-5", data={"hook_event_name": "PreToolUse"})  # no name: not checkable
        w.hook(record_id="1790000000000-1-6", data={"hook_event_name": "UserPromptSubmit", "prompt": "hi"})
        w.poll()
        answers = {name: (w.acks / name).read_text() for name in os.listdir(w.acks)}
        assert "the tool Bash is not on this session's allowed tools (Read, mcp__github__*)" in answers["1790000000000-1-2"]
        assert answers["1790000000000-1-3"] == "" and answers["1790000000000-1-6"] == ""
        assert "mcp__evil__run" in answers["1790000000000-1-4"] and "(unnamed)" in answers["1790000000000-1-5"]
        refused = [e for e in read_events(w.dir) if e.get("refused")]
        assert len(refused) == 3 and w.journal.summary().refused == 3
        assert [e["tool_name"] for e in w.events if e["kind"] == "refused"] == ["Bash", "mcp__evil__run", ""]

    def test_cactus_record_refuses_with_the_hosts_reason(self, tmp_path):
        script = (Path(journal_module.__file__).parent / "container-bin" / "cactus-record").read_text()
        record, acks = tmp_path / "record", tmp_path / "acks"
        record.mkdir()
        acks.mkdir()
        local = tmp_path / "cactus-record"
        local.write_text(script.replace("RECORD=/run/cactus/record", f"RECORD={record}")
                         .replace("ACKS=/run/cactus/record-ack", f"ACKS={acks}"))
        proc = subprocess.Popen(["bash", str(local)], stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        proc.stdin.write(json.dumps(HOOK))
        proc.stdin.close()
        journal = Journal([(CLAUDE_CODE, tmp_path / "data")], tmp_path / "journal", record, acks, allowed_tools=["Read"])
        for _ in range(50):  # until the script has dropped its record and been answered
            journal.poll()
            if os.listdir(acks):
                break
            time.sleep(0.1)
        assert proc.wait(timeout=10) == 2
        assert "cactus: the tool Bash is not on this session's allowed tools (Read)" in proc.stderr.read()


class TestHostileHome:
    def test_a_symlinked_directory_is_not_walked(self, world, tmp_path):
        outside = tmp_path / "host-files"
        outside.mkdir()
        (outside / "private.jsonl").write_text('{"secret": 1}\n', newline="")
        (world.data / "projects").mkdir()
        (world.data / "projects" / "evil").symlink_to(outside)
        world.journal.baseline()
        world.poll()
        assert not (world.dir / "transcripts" / "projects" / "evil").exists()

    def test_a_directory_swapped_for_a_symlink_after_the_walk_is_not_followed(self, world, tmp_path):
        outside = tmp_path / "host-files"
        outside.mkdir()
        (outside / "s.jsonl").write_text('{"secret": 1}\n', newline="")
        world.journal.baseline()
        world.transcript().write_text('{"n": 1}\n', newline="")
        walked = list(journal_module.walk_files(world.data, ["projects", "*", "*.jsonl"]))
        assert [rel for rel, _ in walked] == ["projects/-w/s.jsonl"]
        (world.data / "projects" / "-w" / "s.jsonl").unlink()
        (world.data / "projects" / "-w").rmdir()
        (world.data / "projects" / "-w").symlink_to(outside)  # between the walk and the open
        assert journal_module.open_under(world.data, "projects/-w/s.jsonl") is None
        assert journal_module.open_under(world.data, "../host-files/s.jsonl") is None

    def test_a_symlinked_or_special_transcript_is_skipped(self, world, tmp_path):
        target = tmp_path / "elsewhere.jsonl"
        target.write_text('{"secret": 1}\n', newline="")
        world.transcript("projects/-w/link.jsonl").symlink_to(target)
        os.mkfifo(world.transcript("projects/-w/fifo.jsonl"))
        world.journal.baseline()
        world.poll()  # neither followed nor blocking
        assert not (world.dir / "transcripts" / "projects").exists()


class TestThread:
    def test_start_and_stop(self, world, monkeypatch):
        monkeypatch.setattr(journal_module, "POLL_SECONDS", 0.01)
        world.journal.baseline()
        world.journal.start()
        world.transcript().write_text('{"n": 1}\n', newline="")
        world.hook()
        import time
        deadline = time.time() + 5
        while not os.listdir(world.acks) and time.time() < deadline:
            time.sleep(0.02)
        summary = world.journal.stop()
        assert os.listdir(world.acks) == ["1790000000000-1-2"] and summary.records == 1
        assert world.copy() == '{"n": 1}\n{"tool_use": "toolu_1"}\n'


class TestWrittenFiles:
    def test_a_patch_names_its_files_and_a_lookalike_line_cannot_be_told(self):
        from cactus.journal import written_files
        assert written_files("apply_patch", {"input": "*** Begin Patch\n*** Add File: a.py\n+x\n*** End Patch"}) == ["a.py"]
        assert written_files("apply_patch", {"input": "*** Begin Patch\n***  add file: a.py\n*** End Patch"}) is None
        assert written_files("apply_patch", {"input": "** * Move   to: b\n"}) is None

    def test_a_record_of_stars_is_read_in_a_moment(self):
        """
        The record is read uncut here: a line of 250,000 stars, which the agent
        can send, must not take the journal's thread for half an hour.
        """
        from cactus.journal import written_files
        started = time.monotonic()
        assert written_files("apply_patch", {"input": "*" * 250_000 + "\n" + "* " * 100_000}) is None
        assert time.monotonic() - started < 3


class TestAskedCalls:
    """remote.agent_permissions: ask: the gate holds a call, the user's answer (or the clock) decides it."""

    def world(self, tmp_path, gate):
        w = World(tmp_path)
        w.journal = Journal([(CLAUDE_CODE, w.data)], w.dir, w.record, w.acks, on_event=w.events.append, gate=gate)
        return w

    def test_held_then_allowed_with_what_the_hook_prints(self, tmp_path):
        held = []
        w = self.world(tmp_path, lambda record_id, event: held.append((record_id, event["tool_name"])) or ("hold", ""))
        w.hook()
        w.hook(record_id="1790000000000-1-3", data={"hook_event_name": "UserPromptSubmit", "prompt": "hi"})
        w.poll()
        assert held == [("1790000000000-1-2", "Bash")]  # a prompt is never asked about
        assert (w.acks / "1790000000000-1-2.hold").exists() and not (w.acks / "1790000000000-1-2").exists()
        assert (w.acks / "1790000000000-1-3").read_text() == ""
        assert w.journal.decide("1790000000000-1-2", True, '{"decision": "allow"}')
        assert (w.acks / "1790000000000-1-2.allow").read_text() == '{"decision": "allow"}'
        assert not w.journal.decide("1790000000000-1-2", False, "too late")  # answered once
        decisions = [e for e in read_events(w.dir) if e.get("kind") == "decision"]
        assert decisions == [{**decisions[0], "record": "1790000000000-1-2", "decision": "allowed"}]

    def test_denied_and_expired(self, tmp_path, monkeypatch):
        w = self.world(tmp_path, lambda record_id, event: ("hold", ""))
        w.hook(record_id="1790000000000-1-2")
        w.hook(record_id="1790000000000-1-3")
        w.poll()
        assert w.journal.decide("1790000000000-1-2", False, "the user denied it")
        assert (w.acks / "1790000000000-1-2").read_text() == "the user denied it"
        clock = [time.monotonic() + journal_module.ASK_SECONDS + 1]
        monkeypatch.setattr(journal_module.time, "monotonic", lambda: clock[0])
        w.journal.poll(now=clock[0])
        assert "did not answer within 15 minutes" in (w.acks / "1790000000000-1-3").read_text()

    def test_the_gate_decides_at_once_or_fails_closed(self, tmp_path):
        answers = iter([("allow", "ok"), ("deny", "no"), RuntimeError("broken")])

        def gate(record_id, event):
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer

        w = self.world(tmp_path, gate)
        for n in (2, 3, 4):
            w.hook(record_id=f"1790000000000-1-{n}")
        w.poll()
        assert (w.acks / "1790000000000-1-2.allow").read_text() == "ok"
        assert (w.acks / "1790000000000-1-3").read_text() == "no"
        assert "could not ask the user" in (w.acks / "1790000000000-1-4").read_text()

    def test_cactus_record_waits_for_the_users_answer(self, tmp_path):
        script = (Path(journal_module.__file__).parent / "container-bin" / "cactus-record").read_text()
        record, acks = tmp_path / "record", tmp_path / "acks"
        record.mkdir()
        acks.mkdir()
        local = tmp_path / "cactus-record"
        local.write_text(script.replace("RECORD=/run/cactus/record", f"RECORD={record}")
                         .replace("ACKS=/run/cactus/record-ack", f"ACKS={acks}"))
        held = []
        (tmp_path / "data" / "projects" / "-w").mkdir(parents=True)
        (tmp_path / "data" / "projects" / "-w" / "s.jsonl").write_text('{"tool_use": "toolu_1"}\n')
        journal = Journal([(CLAUDE_CODE, tmp_path / "data")], tmp_path / "journal", record, acks,
                          gate=lambda record_id, event: held.append(record_id) or ("hold", ""))
        proc = subprocess.Popen(["bash", str(local)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        proc.stdin.write(json.dumps(HOOK))
        proc.stdin.close()
        for _ in range(50):
            journal.poll()
            if held:
                break
            time.sleep(0.1)
        time.sleep(2.5)  # past the first seconds: still waiting, held
        assert proc.poll() is None
        journal.decide(held[0], True, '{"hookSpecificOutput": {"permissionDecision": "allow"}}')
        assert proc.wait(timeout=10) == 0
        assert json.loads(proc.stdout.read())["hookSpecificOutput"]["permissionDecision"] == "allow"
