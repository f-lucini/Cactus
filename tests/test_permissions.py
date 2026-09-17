"""Permission request channel: file hardening, validation, warnings, prompt."""

import json
import os

import pytest

from claude_session.permissions import (
    MAX_PENDING,
    MAX_REQUEST_BYTES,
    PROMPT,
    RequestChannel,
    RequestError,
    ask,
    check_request,
    clean_text,
    format_request,
    parse_request,
    read_log,
)

from .conftest import requires_posix


def statement(actions="s3:PutObject", resource="arn:aws:s3:::bucket/prefix/*", **extra):
    return {"Effect": "Allow", "Action": actions, "Resource": resource, **extra}


def request_data(**overrides):
    data = {
        "profile": "default",
        "reason": "Task: upload the report",
        "statements": [statement()],
        "expected_calls": ["aws s3 cp report.json s3://bucket/prefix/"],
    }
    data.update(overrides)
    return data


@pytest.fixture
def channel(tmp_path):
    requests, responses = tmp_path / "requests", tmp_path / "responses"
    requests.mkdir()
    responses.mkdir()
    return RequestChannel(requests, responses, tmp_path / "permission-requests.jsonl")


class TestChannel:
    def test_reads_well_named_regular_files_oldest_first(self, channel):
        (channel.requests_dir / "req-200.json").write_text(json.dumps({"b": 1}))
        (channel.requests_dir / "req-100.json").write_text(json.dumps({"a": 1}))
        pending = channel.pending()
        assert [(p.id, p.data, p.error) for p in pending] == [("100", {"a": 1}, None), ("200", {"b": 1}, None)]

    def test_ignores_tmp_and_badly_named_files(self, channel, capsys):
        (channel.requests_dir / "req-1.json.tmp").write_text("{}")
        (channel.requests_dir / "evil.json").write_text("{}")
        (channel.requests_dir / "req-abc.json").write_text("{}")
        (channel.requests_dir / "req-1.json").write_text("{}")
        assert [p.id for p in channel.pending()] == ["1"]
        assert [p.id for p in channel.pending()] == ["1"]
        out = capsys.readouterr().out
        assert out.count("ignoring 'evil.json'") == 1  # warned once, not on every poll
        assert "req-1.json.tmp" not in out

    @requires_posix
    def test_symlinks_are_never_followed(self, channel, tmp_path):
        secret = tmp_path / "secret.json"
        secret.write_text(json.dumps({"stolen": True}))
        (channel.requests_dir / "req-5.json").symlink_to(secret)
        [incoming] = channel.pending()
        assert incoming.data is None and "not a regular file" in incoming.error

    def test_oversize_and_invalid_json_are_reported_not_parsed(self, channel):
        (channel.requests_dir / "req-1.json").write_bytes(b"x" * (MAX_REQUEST_BYTES + 1))
        (channel.requests_dir / "req-2.json").write_text("{not json")
        (channel.requests_dir / "req-3.json").write_bytes(b"\xff\xfe")
        errors = {p.id: p.error for p in channel.pending()}
        assert "larger than" in errors["1"]
        assert "not valid JSON" in errors["2"]
        assert "not valid JSON" in errors["3"]

    def test_pending_cap(self, channel):
        for i in range(MAX_PENDING + 5):
            (channel.requests_dir / f"req-{i:03d}.json").write_text("{}")
        assert len(channel.pending()) == MAX_PENDING

    def test_respond_writes_answer_removes_request_and_ignores_replays(self, channel):
        (channel.requests_dir / "req-7.json").write_text("{}")
        channel.pending()
        channel.respond("7", "denied", "no")

        answer = json.loads((channel.responses_dir / "req-7.json").read_text())
        assert answer == {"id": "7", "status": "denied", "message": "no"}
        assert not (channel.requests_dir / "req-7.json").exists()
        if os.name == "posix":
            assert os.stat(channel.responses_dir / "req-7.json").st_mode & 0o777 == 0o600

        (channel.requests_dir / "req-7.json").write_text("{}")  # the container tries again with the same id
        assert channel.pending() == []
        assert not (channel.requests_dir / "req-7.json").exists()

    def test_log_and_read_log(self, channel):
        request = parse_request("9", request_data(), ["default"])
        channel.log("9", "approved", "ok", request, ["w1"], "session", extra={"inline_policy_chars": 400})
        channel.log("10", "rejected", "bad", extra={"raw": "{}"})
        entries = read_log(channel.log_file)
        assert [e["id"] for e in entries] == ["9", "10"]
        assert entries[0]["request"]["statements"][0]["Sid"] == "Grant9"
        assert entries[0]["answer"] == "session" and entries[0]["inline_policy_chars"] == 400
        assert entries[1]["request"] is None and entries[1]["raw"] == "{}"
        assert read_log(channel.log_file.parent / "missing.jsonl") == []


class TestParseRequest:
    def test_valid_request_gets_stable_sids(self):
        request = parse_request("123", request_data(statements=[statement(), statement("s3:GetObject", Sid="Mine")]), ["default", "prod"])
        assert request.profile == "default"
        assert [s["Sid"] for s in request.statements] == ["Grant123", "Grant123S1"]
        assert request.statements[0] == {"Sid": "Grant123", "Effect": "Allow", "Action": ["s3:PutObject"], "Resource": ["arn:aws:s3:::bucket/prefix/*"]}
        assert request.expected_calls == ["aws s3 cp report.json s3://bucket/prefix/"]

    def test_profile_defaults_to_the_only_session_profile(self):
        data = request_data()
        del data["profile"]
        assert parse_request("1", data, ["dev"]).profile == "dev"
        with pytest.raises(RequestError, match="'profile' must be one of the session profiles: dev, prod"):
            parse_request("1", data, ["dev", "prod"])

    def test_condition_is_kept(self):
        data = request_data(statements=[statement(Condition={"StringEquals": {"aws:RequestedRegion": "eu-west-1"}})])
        assert parse_request("1", data, ["default"]).statements[0]["Condition"] == {"StringEquals": {"aws:RequestedRegion": "eu-west-1"}}

    @pytest.mark.parametrize(
        "data,match",
        [
            ("not an object", "must be a JSON object"),
            (request_data(profile="other"), "'profile' must be one of"),
            (request_data(reason=""), "'reason' must be a non-empty"),
            (request_data(reason="x" * 2001), "longer than"),
            (request_data(statements=[]), "non-empty list"),
            (request_data(statements=[statement()] * 11), "at most 10 statements"),
            (request_data(statements=[{"Effect": "Deny", "Action": "s3:*", "Resource": "*"}]), "Effect must be Allow"),
            (request_data(statements=[{"Effect": "Allow", "NotAction": "s3:*", "Resource": "*"}]), "NotAction not allowed"),
            (request_data(statements=[{"Effect": "Allow", "Action": "s3:*", "NotResource": "*"}]), "NotResource not allowed"),
            (request_data(statements=[statement("not an action")]), "not an IAM action"),
            (request_data(statements=[statement(resource="s3://bucket")]), "not an ARN"),
            (request_data(statements=[statement(Condition={})]), "Condition must be a non-empty object"),
            (request_data(type="add-profile"), "only requests of type 'aws-policy'"),
            (request_data(extra=1), "unknown fields: extra"),
            (request_data(expected_calls=[1]), "'expected_calls' must be a list of strings"),
            (request_data(expected_calls=["x" * 501]), "at most 20 expected calls"),
        ],
    )
    def test_rejects(self, data, match):
        with pytest.raises(RequestError, match=match):
            parse_request("1", data, ["default"])

    def test_rejects_deep_nesting(self):
        deep = {"a": 1}
        for _ in range(12):
            deep = {"n": deep}
        with pytest.raises(RequestError, match="nested too deeply"):
            parse_request("1", request_data(statements=[statement(Condition=deep)]), ["default"])

    def test_agent_text_is_stripped_of_control_characters(self):
        """The reason goes to the terminal: no ANSI escapes, no carriage returns."""
        data = request_data(reason="Task\x1b[31m red\r\nline two\x07", expected_calls=["aws\x00 s3 ls"])
        request = parse_request("1", data, ["default"])
        assert request.reason == "Task [31m red \nline two"
        assert request.expected_calls == ["aws  s3 ls"]
        assert clean_text("\x1b]0;title\x07x") == "]0;title x"


class TestCheckRequest:
    def test_no_warnings_for_a_narrow_request(self):
        assert check_request(parse_request("1", request_data(), ["default"])) == []

    def test_warnings(self):
        data = request_data(
            statements=[
                statement("s3:*", "*"),
                statement("iam:PassRole", "arn:aws:iam::123456789012:role/x", Condition={"StringEquals": {"a": "b"}}),
                statement(["ec2:TerminateInstances", "s3:Get*"], "*", Condition={"StringEquals": {"a": "b"}}),
                statement("lambda:UpdateFunctionCode", "arn:aws:lambda:eu-west-1:123456789012:function:f"),
            ],
            expected_calls=[],
        )
        warnings = check_request(parse_request("1", data, ["default"]))
        assert warnings == [
            "statement 1: wildcard action without a condition",
            "statement 1: Resource * without a condition",
            "statement 2: iam:PassRole: identity action (IAM/STS/Identity Center)",
            "statement 3: partial wildcard in an action",
            "statement 3: ec2:TerminateInstances: destructive or disruptive action",
            "statement 4: lambda:UpdateFunctionCode: code execution",
            "no expected_calls listed: the scope cannot be compared with what the agent intends to run",
        ]


class TestTerminal:
    def test_format_shows_the_complete_request(self):
        request = parse_request("42", request_data(reason="line one\nline two"), ["default"])
        text = format_request(request, "123456789012", ["w1"], 500, 2048)
        assert "PERMISSION REQUEST 42  (profile default, account 123456789012)" in text
        assert "  line one\n  line two" in text
        assert "  - aws s3 cp report.json s3://bucket/prefix/" in text
        assert '"Action": [\n      "s3:PutObject"\n    ]' in text  # the statements, in full
        assert "500/2048 characters" in text
        assert "  ! w1" in text

    @pytest.mark.parametrize(
        "typed,expected",
        [("y", "session"), ("Y", "session"), ("yes", "session"), ("a", "always"), ("Always", "always"),
         ("n", "deny"), ("", "deny"), ("maybe", "deny")],
    )
    def test_ask(self, typed, expected):
        seen = []

        def fake_input(prompt):
            seen.append(prompt)
            return typed

        assert ask(fake_input) == expected
        assert seen == [PROMPT]

    def test_ask_without_terminal(self):
        def eof(_prompt):
            raise EOFError

        assert ask(eof) == "no-terminal"
