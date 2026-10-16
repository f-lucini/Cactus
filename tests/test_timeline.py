"""The session timeline (src/timeline.py): every source on one axis, read from the host's files only."""

import json
import os

from cactus import timeline
from cactus.report import EVIDENCE_SCHEMA
from cactus.session import SessionMetadata

SID = "cactus-00000000000000aa"


def meta(**kwargs) -> SessionMetadata:
    kwargs.setdefault("agents", ["claude-code"])
    return SessionMetadata(session_id=SID, start_time="2026-10-01T10:00:00+00:00",
                           end_time="2026-10-01T11:00:00+00:00", **kwargs)


def write_lines(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


def transcript(layout, records):
    write_lines(layout.journal_dir(SID) / "transcripts" / "projects" / "w" / "s.jsonl", records)


def evidence(layout, events, **overrides):
    data = {"schema": EVIDENCE_SCHEMA, "generated_at": "2026-10-01T12:00:00+00:00", "session": {"id": SID},
            "cloudtrail": {"events": events}, **overrides}
    path = layout.session_dir(SID) / "evidence.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


class TestTimeline:
    def test_every_source_on_one_axis_oldest_first(self, layout):
        transcript(layout, [
            {"type": "user", "timestamp": "2026-10-01T10:01:00Z", "message": {"content": "list the buckets"}},
            {"type": "assistant", "timestamp": "2026-10-01T10:02:00Z", "message": {"content": [
                {"type": "text", "text": "Listing them."},
                {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "aws s3 ls"}}]}},
            {"type": "user", "timestamp": "2026-10-01T10:02:05Z", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "bucket-a"}]}},
        ])
        evidence(layout, [
            {"time": "2026-10-01T10:02:10Z", "source": "s3.amazonaws.com", "name": "ListBuckets",
             "profile": "dev", "region": "eu-west-1"},
            {"time": "2026-10-01T10:03:00+00:00", "source": "iam.amazonaws.com", "name": "CreateRole",
             "error_code": "AccessDenied", "error_message": "not authorized"},
        ])
        write_lines(layout.permission_log(SID), [
            {"time": "2026-10-01T10:04:00+00:00", "id": "1", "status": "approved", "answer": "always",
             "message": "approved", "request": {"profile": "dev", "reason": "create a role",
                                                "statements": [{"Effect": "Allow", "Action": ["iam:CreateRole"]}]}},
        ])
        write_lines(layout.egress_dir(SID) / "log" / "egress.jsonl", [
            {"time": "2026-10-01T10:05:00+00:00", "decision": "allowed", "host": "pypi.org", "port": 443},
            {"time": "2026-10-01T10:06:00+00:00", "decision": "denied", "host": "paste.example", "port": 443,
             "reason": "not on this session's allowlist"},
        ])
        write_lines(layout.journal_dir(SID) / "events.jsonl", [
            {"time": "2026-10-01T10:07:00.123+00:00", "kind": "hook", "tool_name": "WebFetch",
             "tool_input": "{\"url\": \"x\"}", "refused": "the tool WebFetch is not on this session's allowed tools"},
        ])

        result = timeline.build(layout, meta(access_key_ids=["ASIAEXAMPLE"]))

        assert [(i["lane"], i["title"], i["status"]) for i in result["items"]] == [
            ("chat", "You", "ok"),
            ("chat", "Claude Code", "ok"),
            ("chat", "Tool call", "ok"),  # the tool's result is left out
            ("aws", "s3:ListBuckets", "ok"),
            ("aws", "iam:CreateRole", "denied"),
            ("requests", "AWS permission for dev", "approved"),
            ("refused", "paste.example", "denied"),  # the allowed connection is not a point
            ("refused", "WebFetch: not on the allowed tools", "denied"),
        ]
        # The tool calls, run or refused, name their tool for the tool filter.
        assert [i["tool"] for i in result["items"]] == ["", "", "Bash", "", "", "", "", "WebFetch"]
        times = [i["time"] for i in result["items"]]
        assert times == sorted(times) and all(t.endswith("+00:00") for t in times)
        request = result["items"][5]["detail"]
        assert "Actions: iam:CreateRole" in request and "Saved for this workspace" in request
        assert result["cloudtrail_scanned_at"] == "2026-10-01T12:00:00+00:00" and result["notes"] == []
        assert (result["start"], result["end"], result["running"]) == (
            "2026-10-01T10:00:00+00:00", "2026-10-01T11:00:00+00:00", False)

    def test_an_unscanned_session_says_where_its_aws_calls_are(self, layout):
        result = timeline.build(layout, meta(access_key_ids=["ASIAEXAMPLE"]))
        assert result["items"] == [] and result["cloudtrail_scanned_at"] is None
        assert result["aws"] is True and result["notes"] == []  # the Web UI offers the scan
        assert timeline.build(layout, meta())["aws"] is False  # no AWS access: nothing to scan

    def test_evidence_of_another_session_or_through_a_symlink_is_ignored(self, layout, tmp_path):
        evidence(layout, [{"time": "2026-10-01T10:02:10Z", "source": "s3.amazonaws.com", "name": "ListBuckets"}],
                 session={"id": "cactus-00000000000000bb"})
        assert timeline.build(layout, meta())["items"] == []
        real = tmp_path / "elsewhere.json"
        os.replace(layout.session_dir(SID) / "evidence.json", real)
        os.symlink(real, layout.session_dir(SID) / "evidence.json")
        assert timeline.build(layout, meta())["cloudtrail_scanned_at"] is None

    def test_pending_requests_and_revocations(self, layout):
        write_lines(layout.permission_log(SID), [
            {"time": "2026-10-01T10:10:00+00:00", "id": "session", "status": "revoked", "message": "revoked by the user"},
            {"time": "not a time", "id": "2", "status": "denied", "request": {"type": "network", "hosts": ["a.example"]}},
        ])
        pending = [{"id": "3", "type": "git-push", "branch": "feature", "reason": "", "received_at": "2026-10-01T10:20:00+00:00"}]
        items = timeline.build(layout, meta(), pending)["items"]
        assert [(i["title"], i["status"]) for i in items] == [
            ("All AWS credentials revoked", "revoked"), ("Push of feature", "pending")]

    def test_what_the_agent_wrote_is_clipped(self, layout):
        write_lines(layout.permission_log(SID), [
            {"time": "2026-10-01T10:04:00+00:00", "id": "1", "status": "denied", "message": "x" * 10_000,
             "request": {"type": "network", "hosts": ["h%d.example" % n for n in range(40)], "reason": "y" * 10_000}},
        ])
        [item] = timeline.build(layout, meta())["items"]
        assert item["title"].startswith("Hosts: h0.example") and "and 35 more" in item["title"]
        assert len(item["title"]) <= timeline.MAX_TITLE + 40 and len(item["detail"]) <= timeline.MAX_DETAIL + 40
