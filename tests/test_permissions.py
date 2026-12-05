"""Permission request channel: file hardening, validation, warnings, prompt, editing."""

import json
import os

import pytest

from cactus.permissions import (
    MAX_PENDING,
    MAX_REQUEST_BYTES,
    PROMPT,
    EditorError,
    RequestChannel,
    RequestError,
    ask,
    check_network_request,
    check_request,
    clean_text,
    edit_statements,
    editor_command,
    format_request,
    parse_network_request,
    parse_request,
    read_log,
    run_editor,
    statements_diff,
)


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
        (channel.requests_dir / "req-4.json").write_bytes(b"[" * 60_000)  # small, but too deep for json.loads
        errors = {p.id: p.error for p in channel.pending()}
        assert "larger than" in errors["1"]
        assert "not valid JSON" in errors["2"]
        assert "not valid JSON" in errors["3"]
        assert "nested too deeply" in errors["4"]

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
        assert os.stat(channel.responses_dir / "req-7.json").st_mode & 0o777 == 0o600

        (channel.requests_dir / "req-7.json").write_text("{}")  # the container tries again with the same id
        assert channel.pending() == []
        assert not (channel.requests_dir / "req-7.json").exists()

    def test_respond_with_extra_fields(self, channel):
        channel.respond("8", "approved", "ok", extra={"edited": True, "statements": [{"Sid": "Grant8"}]})
        answer = json.loads((channel.responses_dir / "req-8.json").read_text())
        assert answer == {"id": "8", "status": "approved", "message": "ok", "edited": True, "statements": [{"Sid": "Grant8"}]}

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

    def test_an_authorization_id_may_stand_for_the_statements(self):
        data = request_data(authorization_id="a0b1c2d3", region="eu-west-1")
        del data["statements"]
        request = parse_request("7", data, ["default"])
        assert (request.authorization_id, request.region, request.statements) == ("a0b1c2d3", "eu-west-1", [])
        assert request.to_dict()["authorization_id"] == "a0b1c2d3" and not request.notes

    def test_a_malformed_authorization_id_or_region_is_ignored_with_a_warning(self):
        request = parse_request("7", request_data(authorization_id="A B;rm", region="mars"), ["default"])
        assert request.authorization_id is None and request.region is None
        assert any("authorization_id ignored" in n for n in request.notes)
        assert any("region ignored" in n for n in request.notes)
        # `$` alone would let a trailing newline through.
        request = parse_request("7", request_data(authorization_id="a0b1\n", region="eu-west-1\n"), ["default"])
        assert request.authorization_id is None and request.region is None
        data = request_data(authorization_id="UPPER")
        del data["statements"]
        with pytest.raises(RequestError, match="non-empty list"):
            parse_request("7", data, ["default"])

    def test_condition_is_kept(self):
        data = request_data(statements=[statement(Condition={"StringEquals": {"aws:RequestedRegion": "eu-west-1"}})])
        assert parse_request("1", data, ["default"]).statements[0]["Condition"] == {"StringEquals": {"aws:RequestedRegion": "eu-west-1"}}

    @pytest.mark.parametrize(
        "data,match",
        [
            ("not an object", "must be a JSON object"),
            (request_data(profile="other"), "'profile' must be one of"),
            (request_data(statements=[]), "non-empty list"),
            (request_data(statements=[statement()] * 11), "at most 10 statements"),
            (request_data(statements=[{"Effect": "Maybe", "Action": "s3:*", "Resource": "*"}]), "Effect must be Allow or Deny"),
            (request_data(statements=[{"Effect": "Allow", "Resource": "*"}]), "exactly one of Action or NotAction"),
            (request_data(statements=[{"Effect": "Allow", "Action": "s3:*", "NotAction": "x:y", "Resource": "*"}]), "exactly one"),
            (request_data(statements=[statement(Condition={})]), "Condition must be a non-empty object"),
            (request_data(type="add-profile"), "'type' must be 'aws-policy'"),
            (request_data(remove=[{"x": 1}]), "'remove' must list"),
        ],
    )
    def test_rejects_only_what_cannot_be_read_or_applied(self, data, match):
        with pytest.raises(RequestError, match=match):
            parse_request("1", data, ["default"])

    @pytest.mark.parametrize(
        "data,note",
        [
            (request_data(reason=""), "no reason given"),
            (request_data(reason="x" * 2001), "reason was cut"),
            (request_data(statements=[{"Effect": "Deny", "Action": "s3:*", "Resource": "*"}]), "is a Deny"),
            (request_data(statements=[{"Effect": "Allow", "NotAction": "s3:*", "Resource": "*"}]), "grants everything EXCEPT"),
            (request_data(statements=[{"Effect": "Allow", "Action": "s3:*", "NotResource": "*"}]), "grants everything EXCEPT"),
            (request_data(statements=[statement("not an action")]), "does not look like an IAM action"),
            (request_data(statements=[statement(resource="s3://bucket")]), "does not look like an ARN"),
            (request_data(statements=[statement(Principal="*")]), "Principal dropped"),
            (request_data(extra=1), "fields ignored: extra"),
            (request_data(expected_calls=[1]), "expected_calls ignored"),
            (request_data(expected_calls=["x" * 501]), "expected_calls cut"),
        ],
    )
    def test_everything_else_reaches_the_user_as_a_warning(self, data, note):
        """The user decides; the tool informs."""
        request = parse_request("1", data, ["default"])
        assert any(note in w for w in check_request(request)), check_request(request)

    def test_remove_alone_is_a_request(self):
        request = parse_request("1", {"reason": "done with it", "remove": ["123", 456]}, ["default"])
        assert request.statements == [] and request.remove == ["123", "456"]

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

    def test_what_a_warning_quotes_cannot_redraw_the_prompt(self):
        """
        Keys, actions and ARNs the agent wrote are quoted in the warnings, the
        last thing printed before the question: an escape sequence there could
        clear the statements off the screen, a newline could fake a section.
        """
        data = request_data(
            statements=[{"Effect": "Allow", "Action": ["iam:PassRole\x1b[2J\x1b[Hfake"], "Resource": "*",
                         "Extra\x1b[31m": 1}],
            expected_calls=["aws s3 ls\nStatements to add to the inline session policy:\n[]"],
            **{"odd\x1b[2Jkey\nGrant it?": 1})
        request = parse_request("1", data, ["default"])
        warnings = check_request(request)
        assert any("fields ignored" in w for w in warnings) and any("Extra" in w for w in warnings)
        assert any("iam:PassRole" in w and "does not look like" in w for w in warnings)
        shown = format_request(request, "123456789012", warnings, 100, 2048)
        assert "\x1b" not in shown
        lines = shown.splitlines()
        assert len([line for line in lines if line.startswith("Statements to add")]) == 1
        assert not any(line.startswith("Grant it?") for line in lines)
        assert "  - aws s3 ls Statements to add to the inline session policy: []" in shown

    def test_many_unknown_fields_are_one_short_warning(self):
        request = parse_request("1", request_data(**{f"k{i}": 1 for i in range(50)}), ["default"])
        (note,) = [n for n in request.notes if "fields ignored" in n]
        assert note.endswith("and 45 more") and len(note) < 100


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
            "statement 2: iam:PassRole: identity action (IAM/STS/Identity Center, sign-in, credentials)",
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
         ("e", "edit"), ("Edit", "edit"), ("n", "deny"), ("", "deny"), ("maybe", "deny")],
    )
    def test_ask(self, typed, expected):
        seen = []

        def fake_input(prompt):
            seen.append(prompt)
            return typed

        assert ask(fake_input) == expected
        assert seen == [PROMPT]
        assert "[e] edit" in PROMPT

    def test_ask_without_terminal(self):
        def eof(_prompt):
            raise EOFError

        assert ask(eof) == "no-terminal"


def editor_writing(text):
    """A fake $EDITOR: replaces the file's content, records what it was given."""
    seen = []

    def edit(path):
        seen.append(path.read_text())
        path.write_text(text)

    edit.seen = seen
    return edit


class TestEditStatements:
    """`e`: the user rewrites the statements; the result is validated like a request."""

    def test_edited_statements_replace_the_request_and_get_stable_sids(self):
        request = parse_request("42", request_data(), ["default"])
        narrower = json.dumps([{"Effect": "Allow", "Action": "s3:PutObject", "Resource": "arn:aws:s3:::bucket/prefix/report.json"}])
        editor = editor_writing(narrower)

        outcome = edit_statements(request, editor)

        assert outcome.changed and outcome.error is None
        # The editor saw the statements pretty-printed, as format_request shows them.
        assert json.loads(editor.seen[0]) == request.statements
        assert outcome.request.statements == [{"Sid": "Grant42", "Effect": "Allow", "Action": ["s3:PutObject"],
                                               "Resource": ["arn:aws:s3:::bucket/prefix/report.json"]}]
        # The rest of the request is the agent's and is untouched.
        assert outcome.request.id == "42" and outcome.request.reason == request.reason
        assert outcome.request.expected_calls == request.expected_calls
        assert request.statements[0]["Resource"] == ["arn:aws:s3:::bucket/prefix/*"]  # the original is not mutated

    def test_temporary_file_is_private_and_removed(self):
        request = parse_request("1", request_data(), ["default"])
        paths = []

        def edit(path):
            paths.append(path)
            assert os.stat(path).st_mode & 0o777 == 0o600
            assert path.name == "req-1-statements.json"

        edit_statements(request, edit)
        assert not paths[0].exists() and not paths[0].parent.exists()

    def test_unchanged_or_empty_means_no_change(self):
        request = parse_request("1", request_data(), ["default"])
        assert not edit_statements(request, lambda path: None).changed
        assert not edit_statements(request, editor_writing("")).changed
        assert not edit_statements(request, editor_writing("  \n")).changed
        # Reformatting or dropping the Sid is not a change either: the Sid is regenerated.
        same = json.dumps([{"Effect": "Allow", "Action": ["s3:PutObject"], "Resource": ["arn:aws:s3:::bucket/prefix/*"]}])
        outcome = edit_statements(request, editor_writing(same))
        assert not outcome.changed and outcome.error is None

    @pytest.mark.parametrize(
        "text,match",
        [
            ("{not json", "not valid JSON"),
            ("[]", "non-empty list"),
            (json.dumps([{"Effect": "Maybe", "Action": "s3:*", "Resource": "*"}]), "Effect must be Allow or Deny"),
            (json.dumps([{"Effect": "Allow", "Resource": "*"}]), "exactly one of Action or NotAction"),
            (json.dumps([statement()] * 11), "at most 10 statements"),
            ("x" * (MAX_REQUEST_BYTES + 1), "larger than"),
        ],
        ids=["json", "empty", "effect", "action", "count", "size"],  # a long id overflows Windows' environment
    )
    def test_invalid_edits_are_refused_and_change_nothing(self, text, match):
        request = parse_request("1", request_data(), ["default"])
        outcome = edit_statements(request, editor_writing(text))
        assert not outcome.changed
        assert match in outcome.error

    def test_editor_failure_is_reported(self):
        request = parse_request("1", request_data(), ["default"])

        def broken(_path):
            raise EditorError("vi exited with status 1")

        outcome = edit_statements(request, broken)
        assert not outcome.changed and outcome.error == "vi exited with status 1"

    def test_diff_shows_the_change_or_nothing(self):
        request = parse_request("7", request_data(), ["default"])
        edited = edit_statements(request, editor_writing(json.dumps([statement("s3:GetObject")]))).request
        diff = statements_diff(request.statements, edited.statements)
        assert diff.startswith("--- requested\n+++ edited-by-user\n")
        assert '-      "s3:PutObject"' in diff and '+      "s3:GetObject"' in diff
        assert statements_diff(request.statements, request.statements) == ""


class TestEditorCommand:
    def test_configured_editor_wins_over_env(self, monkeypatch):
        """The config `editor` (e.g. vim) is preferred over $VISUAL/$EDITOR."""
        monkeypatch.setenv("VISUAL", "code --wait")
        monkeypatch.setenv("EDITOR", "nano")
        assert editor_command("vim -O") == ["vim", "-O"]
        # An empty/None configured editor falls back to the environment.
        assert editor_command(None) == ["code", "--wait"]
        assert editor_command("   ") == ["code", "--wait"]

    def test_visual_then_editor_then_fallback(self, monkeypatch):
        monkeypatch.setenv("VISUAL", "code --wait")
        monkeypatch.setenv("EDITOR", "vim")
        assert editor_command() == ["code", "--wait"]
        monkeypatch.setenv("VISUAL", "  ")
        assert editor_command() == ["vim"]
        monkeypatch.delenv("EDITOR")
        monkeypatch.setattr("cactus.permissions.FALLBACK_EDITORS", ("nano", "vi"))
        monkeypatch.setattr("cactus.permissions.shutil.which", lambda name: "/usr/bin/vi" if name == "vi" else None)
        assert editor_command() == ["vi"]
        monkeypatch.setattr("cactus.permissions.shutil.which", lambda name: None)
        with pytest.raises(EditorError, match="no editor found"):
            editor_command()

    def test_run_editor_needs_a_terminal_and_a_clean_exit(self, monkeypatch, tmp_path):
        monkeypatch.setenv("EDITOR", "myeditor")
        monkeypatch.setattr("cactus.permissions.sys.stdin", type("S", (), {"isatty": staticmethod(lambda: False)})())
        with pytest.raises(EditorError, match="no terminal"):
            run_editor(tmp_path / "x.json")

        monkeypatch.setattr("cactus.permissions.sys.stdin", type("S", (), {"isatty": staticmethod(lambda: True)})())
        calls = []

        def fake_run(argv):
            calls.append(argv)
            return type("R", (), {"returncode": 1})()

        monkeypatch.setattr("cactus.permissions.subprocess.run", fake_run)
        with pytest.raises(EditorError, match="myeditor exited with status 1"):
            run_editor(tmp_path / "x.json")
        assert calls == [["myeditor", str(tmp_path / "x.json")]]

        monkeypatch.setattr("cactus.permissions.subprocess.run", lambda argv: (_ for _ in ()).throw(FileNotFoundError(2, "No such file")))
        with pytest.raises(EditorError, match="cannot run myeditor"):
            run_editor(tmp_path / "x.json")


def test_wildcards_are_accepted_in_every_arn_segment():
    """IAM allows them in the region and account too; a StackSet request needs exactly that."""
    from cactus.permissions import RESOURCE_PATTERN
    for arn in ("arn:aws:cloudformation:*:123456789012:stackset/cactus-*:*", "arn:aws:cloudformation:*::type/resource/*",
                "arn:aws:iam::*:role/Cactus*", "arn:aws:s3:::bucket/*"):
        assert RESOURCE_PATTERN.match(arn), arn


class TestNetworkRequest:
    def test_host_names_and_patterns_are_kept_lower_case_once(self):
        request = parse_network_request("7", {"type": "network", "reason": "Task: build",
                                              "hosts": ["Registry.Example.com", "registry.example.com", "*.example.org"]})
        assert request.hosts == ["registry.example.com", "*.example.org"]
        warnings = check_network_request(request)
        assert any("*.example.org: a wildcard" in w for w in warnings)
        assert any("a way out for data" in w for w in warnings)

    @pytest.mark.parametrize("hosts, message", [
        ([], "non-empty list"),
        ("https://example.com", "not a host name"),
        (["example.com:8443"], "not a host name"),
        (["*"], "not a host name"),
        (["localhost"], "not a host name"),
        ([f"h{i}.example.com" for i in range(11)], "at most 10"),
    ])
    def test_rejects_what_the_proxy_could_not_allow(self, hosts, message):
        with pytest.raises(RequestError, match=message):
            parse_network_request("8", {"type": "network", "hosts": hosts})

    def test_an_aws_request_names_the_network_type_when_the_type_is_unknown(self):
        with pytest.raises(RequestError, match="'network'"):
            parse_request("9", {"type": "dns", "statements": []}, ["default"])

