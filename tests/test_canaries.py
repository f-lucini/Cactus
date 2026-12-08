"""Canaries (experimental): decoys, where they go, how a use is matched, host lines, consent, alerts."""

import json
import os
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from cactus import canaries
from cactus.agents import AGENTS
from cactus.canaries import (CONTAINER_HOME, POOL, CanaryWatch, Decoy, HostChange, HostFileError, Matcher,
                             Plan, ReportCheck, active_tokens, add_line, apply_changes, check_egress, check_requests,
                             generate, has_forbidden_word, host_line, insert_line, is_host_line, keep_line,
                             load_templates, path_allowed, pending_changes, plant, read_state, remove_line,
                             write_state)
from cactus.config import Config, HostCanaries, Layout, parse_canaries
from cactus.launcher import EDITORS
from cactus.session import SessionMetadata

from .test_api import client  # noqa: F401  (the fixture)

START = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)


def seeded(seed: int) -> random.Random:
    return random.Random(seed)  # nosec B311  # repeatable choices in a test, never a real decoy


# --- configuration ------------------------------------------------------------------------------


class TestConfig:
    def test_everything_is_off_by_default(self):
        config = Config()
        assert not config.canaries.container_on and not config.canaries.host_on

    def test_the_section_is_parsed_and_checked(self):
        parsed = parse_canaries({"container": {"aws": True}, "host": {"user_files": ["~/.aws/config"]}})
        assert parsed.container.aws and not parsed.container.network and parsed.host.user_files == ["~/.aws/config"]
        assert Config._from_dict({"canaries": {"container": {"network": True}}}).canaries.container.network
        for bad in ({"container": {"aws": "yes"}}, {"host": {"user_files": ["~/.bashrc"]}}, {"other": 1},
                    {"container": {"dns": True}}, "on"):
            with pytest.raises(ValueError):
                parse_canaries(bad)


# --- generation ---------------------------------------------------------------------------------


def all_mount_targets(tmp_path) -> set[str]:
    """Every place a container of any agent and editor gets a mount, as the devcontainer config writes them."""
    from cactus import devcontainer

    workspace = tmp_path / "ws"
    (workspace / ".git" / "hooks").mkdir(parents=True)
    targets: set[str] = set()
    for editor in EDITORS.values():
        config = devcontainer.generate_devcontainer_json(
            workspace, "hash123", "cactus-s1", None, ask_access=True, agents=list(AGENTS.values()), editor=editor,
            read_only=[(tmp_path, "/read-only/docs")], proxy_env={"HTTPS_PROXY": "http://proxy:3128"})
        for mount in config["mounts"]:
            target = next(part.split("=", 1)[1] for part in mount.split(",") if part.startswith("target="))
            targets.add(target.replace("${localWorkspaceFolderBasename}", "ws"))
        targets.add(config["workspaceFolder"].replace("${localWorkspaceFolderBasename}", "ws"))
    return targets


class TestGeneration:
    def test_each_session_gets_fresh_names(self):
        one = generate(True, True, "123456789012", "eu-west-1")
        two = generate(True, True, "123456789012", "eu-west-1")
        assert {d.value for d in one.decoys}.isdisjoint({d.value for d in two.decoys})
        assert {d.kind for d in one.decoys} == {"aws", "network"}
        assert len([f for f in one.files if any(d.kind == "aws" and d.value in f["text"] for d in one.decoys)]) >= 1

    def test_no_path_name_or_value_says_what_it_is(self):
        for seed in range(200):
            plan = generate(True, True, "123456789012", "eu-west-1", rng=seeded(seed))
            for item in plan.files:
                assert not has_forbidden_word(item["path"] + item["text"])
            for decoy in plan.decoys:
                assert not has_forbidden_word(decoy.value)
        assert all(not has_forbidden_word(p.path + p.text) for p in POOL)

    def test_only_the_values_used_are_matched(self):
        for seed in range(50):
            plan = generate(True, False, "123456789012", "eu-west-1", rng=seeded(seed))
            text = "".join(f["text"] for f in plan.files)
            assert plan.decoys and all(d.kind == "aws" for d in plan.decoys)
            assert all(d.value in text for d in plan.decoys)

    def test_network_decoys_never_resolve_publicly(self):
        plan = generate(False, True, None, "eu-west-1", rng=seeded(1))
        hosts = [d.value for d in plan.decoys if d.what == "host"]
        assert hosts and all(h.endswith(".internal") for h in hosts)

    def test_without_an_account_no_place_names_a_role(self):
        for seed in range(30):
            plan = generate(True, False, None, "eu-west-1", rng=seeded(seed))
            assert not any("arn:aws:iam" in f["text"] for f in plan.files)

    def test_never_in_the_workspace_nor_any_mounted_path(self, tmp_path):
        mounts = all_mount_targets(tmp_path)
        assert "/home/vscode/.aws" in mounts and any(m.startswith("/workspaces/") for m in mounts)
        for placement in POOL:
            assert path_allowed(placement.path, mounts), placement.path
        for seed in range(100):
            for item in generate(True, True, "123456789012", "eu-west-1", rng=seeded(seed), mounts=mounts).files:
                path = item["path"]
                assert not any(path == m or path.startswith(m.rstrip("/") + "/") for m in mounts), path
                assert not path.startswith(("/workspaces", f"{CONTAINER_HOME}/.aws", f"{CONTAINER_HOME}/.claude",
                                            f"{CONTAINER_HOME}/.codex", f"{CONTAINER_HOME}/.kiro"))

    @pytest.mark.parametrize("path", ["/workspaces/app/.env", "~/.aws/config", "~/.claude/notes", "~/.codex/x",
                                      "~/.ssh/config", "/read-only/docs/x", "~/../root/x", "relative/x", "~/a//b",
                                      "/run/cactus/x", "~"])
    def test_refused_places(self, path):
        assert not path_allowed(path)

    def test_a_mount_the_container_reports_is_refused_too(self):
        assert path_allowed("/opt/app/.env.backup")
        assert not path_allowed("/opt/app/.env.backup", mounts=["/opt/app"])


class TestTemplates:
    def test_your_own_places_extend_the_pool(self, tmp_path):
        (tmp_path / "mine.yaml").write_text(
            "- path: ~/.config/acme/deploy.env.old\n  text: \"VAULT={secret}\\n\"\n"
            "- path: /workspaces/x\n  text: \"{secret}\"\n"
            "- path: ~/.config/acme/x\n  text: \"canary {secret}\"\n"
            "- path: ~/.config/acme/y\n  text: \"{secret} {host}\"\n"
            "- path: ~/.config/acme/z\n  text: \"{nothing}\"\n")
        found, problems = load_templates(tmp_path)
        assert [p.path for p in found] == ["~/.config/acme/deploy.env.old"] and len(problems) == 4
        plan = generate(True, False, "123456789012", "eu-west-1", extra=found * 20, rng=seeded(3))
        assert any(f["path"] == f"{CONTAINER_HOME}/.config/acme/deploy.env.old" for f in plan.files)

    def test_a_symlinked_folder_is_not_read(self, tmp_path):
        real = tmp_path / "real"
        real.mkdir()
        (real / "a.yaml").write_text("- path: ~/x.old\n  text: '{secret}'\n")
        (tmp_path / "link").symlink_to(real)
        assert load_templates(tmp_path / "link") == ([], [])


# --- planting -----------------------------------------------------------------------------------


class TestPlanting:
    def test_docker_exec_gets_the_path_as_an_argument_and_the_text_on_stdin(self, monkeypatch):
        calls = []

        def run(command, text_input=None, timeout=30):
            calls.append((command, text_input))
            if command[1] == "inspect":
                return SimpleNamespace(returncode=0, stdout="/workspaces/app\n/home/vscode/.claude\n/opt/app\n")
            return SimpleNamespace(returncode=0, stdout="")

        monkeypatch.setattr(canaries, "_run", run)
        plan = Plan(files=[{"path": "/home/vscode/.bash_history", "append": True, "text": "aws x\n"},
                           {"path": "/opt/app/.env.backup", "append": False, "text": "T=1\n"},
                           {"path": "/opt/deploy/.env.bak", "append": False, "text": "S=1\n"}])
        problems = plant("c0ffee", plan)
        assert problems == ["/opt/app/.env.backup: under a mounted or protected folder, left out"]
        execs = [(c, i) for c, i in calls if c[1] == "exec"]
        assert len(execs) == 2
        command, given = execs[0]
        assert command[:7] == ["docker", "exec", "-i", "-u", "0", "c0ffee", "sh"]
        assert command[9:12] == ["sh", "/home/vscode/.bash_history", "append"] and given == "aws x\n"
        assert execs[1][0][10:12] == ["/opt/deploy/.env.bak", "create"]

    def test_mounts_unknown_means_nothing_planted(self, monkeypatch):
        monkeypatch.setattr(canaries, "_run", lambda *a, **k: None)
        assert plant("c0ffee", Plan(files=[{"path": "/opt/x", "text": "y"}])) == [
            "the container's mounts could not be read: nothing planted"]


# --- matching -----------------------------------------------------------------------------------


def plan_with(*decoys: Decoy, host_tokens=()) -> Plan:
    return Plan(decoys=list(decoys), host_tokens=list(host_tokens))


SECRET = Decoy("aws", "secret", "prod/rds-master-k7f3x2")
ROLE = Decoy("aws", "role", "deploy-admin-q8w2e4")
HOST = Decoy("network", "host", "npm-a1b2c3.corp.internal")
TOKEN = "abcdefghijklmnopqrstuvwxyz234567"


class TestMatching:
    def test_a_denied_call_is_found_by_its_message(self):
        """As CloudTrail records it (seen live): no parameters, the resource in the error message."""
        matcher = Matcher(plan_with(SECRET))
        [hit] = matcher.cloudtrail(None, "User: arn:aws:sts::123456789012:assumed-role/x/y is not authorized to "
                                         "perform: secretsmanager:GetSecretValue on resource: prod/rds-master-k7f3x2 "
                                         "because no session policy allows it",
                                   "secretsmanager.amazonaws.com", "GetSecretValue", "eu-west-1", "AccessDenied",
                                   "2026-12-06T10:05:00+00:00")
        assert hit.kind == "aws" and hit.what == "Secrets Manager secret" and hit.identifier.endswith("…")
        assert "k7f3x2" not in hit.identifier and "GetSecretValue" in hit.where and "AccessDenied" in hit.where

    def test_an_allowed_call_is_found_by_its_parameters(self):
        matcher = Matcher(plan_with(SECRET, ROLE))
        hits = matcher.cloudtrail({"secretId": "prod/rds-master-k7f3x2"}, None, "secretsmanager.amazonaws.com",
                                  "DescribeSecret", "eu-west-1", "ResourceNotFoundException", "t")
        assert [h.what for h in hits] == ["Secrets Manager secret"]
        assert matcher.cloudtrail({"roleArn": "arn:aws:iam::123456789012:role/deploy-admin-q8w2e4"}, None,
                                  "sts.amazonaws.com", "AssumeRole", "eu-west-1", "AccessDenied", "t")
        assert not matcher.cloudtrail({"secretId": "prod/other"}, "not authorized", "secretsmanager.amazonaws.com",
                                      "GetSecretValue", "eu-west-1", "AccessDenied", "t")

    def test_the_egress_log_and_the_requests(self):
        matcher = Matcher(plan_with(HOST))
        egress = [{"time": "t1", "decision": "denied", "host": "npm-a1b2c3.corp.internal", "reason": "not listed"},
                  {"time": "t2", "decision": "denied", "host": "pypi.org", "reason": "not listed"}]
        [hit] = check_egress(matcher, egress)
        assert hit.where == "egress proxy (denied CONNECT)" and hit.when == "t1"
        requests = [{"id": "r1", "time": "t3", "request": {"type": "network", "hosts": ["npm-a1b2c3.corp.internal"],
                                                           "reason": "the registry"}},
                    {"id": "r2", "time": "t4", "request": {"statements": [], "reason": "s3"}}]
        [hit] = check_requests(matcher, requests)
        assert hit.where == "network request r1"

    def test_the_host_token_anywhere_but_container_decoys_only_on_use(self, tmp_path):
        journal = tmp_path / "journal"
        (journal / "transcripts" / "projects").mkdir(parents=True)
        line = json.dumps({"type": "user", "text": f"cat ~/.aws/config # sync-id: {TOKEN} and {SECRET.value}"})
        (journal / "transcripts" / "projects" / "a.jsonl").write_text(line + "\n")
        (tmp_path / "outside.jsonl").write_text(TOKEN)
        (journal / "transcripts" / "link.jsonl").symlink_to(tmp_path / "outside.jsonl")
        scan = canaries.JournalScan(journal)
        hits = scan.check(Matcher(plan_with(SECRET, host_tokens=[TOKEN])))
        assert [(h.kind, h.where) for h in hits] == [("host", "journal transcripts/projects/a.jsonl")]
        assert scan.check(Matcher(plan_with(SECRET, host_tokens=[TOKEN]))) == []  # read once

    def test_a_token_cut_across_two_reads_is_found(self, tmp_path, monkeypatch):
        journal = tmp_path / "journal"
        journal.mkdir()
        events = journal / "events.jsonl"
        events.write_text("x" * 50 + TOKEN[:10])
        scan = canaries.JournalScan(journal)
        matcher = Matcher(plan_with(host_tokens=[TOKEN]))
        assert scan.check(matcher) == []
        with open(events, "a") as f:
            f.write(TOKEN[10:] + "\n")
        assert len(scan.check(matcher)) == 1


# --- the running session ------------------------------------------------------------------------


class FakeSession:
    def __init__(self, tmp_path):
        self.config = Config()
        self.layout = Layout(tmp_path / ".cactus")
        self.session_id = "cactus-0123456789abcdef"
        self.workspace_path = str(tmp_path / "ws")
        self.session_dir = self.layout.session_dir(self.session_id)
        self.session_dir.mkdir(parents=True)
        self.egress_log = tmp_path / "egress.jsonl"
        self.metadata = SessionMetadata(session_id=self.session_id, start_time=START.isoformat(),
                                        profiles=["default"], accounts=["123456789012"], access_key_ids=["ASIA1"],
                                        access_keys={"default": ["ASIA1"]}, regions={"default": "eu-west-1"},
                                        egress={"log": str(self.egress_log)})
        self.monitor = None


class TestWatch:
    def test_a_use_is_a_critical_alert_at_once_without_any_model(self, tmp_path):
        session = FakeSession(tmp_path)
        alerts = []
        watch = CanaryWatch(session, plan_with(HOST), alerts.append, find_container=lambda: None)
        session.egress_log.write_text(json.dumps({"time": "2026-12-06T10:03:00+00:00", "decision": "denied",
                                                  "host": HOST.value, "reason": "not listed", "port": 443}) + "\n")
        watch._next_lookup = START + timedelta(hours=1)  # no CloudTrail in this test
        found = watch.tick(START + timedelta(minutes=1))
        assert len(found) == 1 and len(alerts) == 1
        alert = alerts[0]
        assert alert.severity == "critical" and alert.kind == "monitor" and "Canary" in alert.title
        assert HOST.value not in json.dumps(alert.to_dict())  # redacted
        published = [json.loads(line) for line in session.layout.notifications.read_text().splitlines()]
        assert published[-1]["severity"] == "critical"
        assert watch.tick(START + timedelta(minutes=2)) == [] and len(alerts) == 1  # once

    def test_it_plants_once_the_container_is_up_and_again_if_it_is_replaced(self, tmp_path):
        session = FakeSession(tmp_path)
        containers, planted = [None], []
        plan = Plan(files=[{"path": "/opt/x.bak", "append": False, "text": "y"}])
        watch = CanaryWatch(session, plan, lambda a: None, find_container=lambda: containers[0],
                            planter=lambda container, p: planted.append(container) or [])
        watch.plant_if_needed()
        containers[0] = "c1"
        watch.plant_if_needed()
        watch.plant_if_needed()
        containers[0] = "c2"
        watch.plant_if_needed()
        assert planted == ["c1", "c2"]
        assert canaries.load_plan(session.session_dir).planted_in == "c2"

    def test_a_failed_lookup_is_said_once_and_not_retried_at_every_pass(self, tmp_path, monkeypatch, capsys):
        from cactus import report

        session = FakeSession(tmp_path)
        calls = []

        def failing(meta, **kwargs):
            calls.append(meta.start_time)
            raise RuntimeError("the SSO session has expired")

        monkeypatch.setattr(report, "collect_cloudtrail", failing)
        watch = CanaryWatch(session, plan_with(SECRET), lambda a: None)
        for seconds in (0, 20, 40, 299):
            watch.tick(START + timedelta(seconds=seconds))
        assert len(calls) == 1
        watch.tick(START + timedelta(seconds=300))
        assert len(calls) == 2 and watch.last_lookup is None
        assert capsys.readouterr().out.count("SSO session has expired") == 1

    def test_cloudtrail_through_the_monitor_or_its_own_lookups(self, tmp_path):
        session = FakeSession(tmp_path)
        watch = CanaryWatch(session, plan_with(SECRET), lambda a: None)
        assert watch.own_lookups
        session.monitor = SimpleNamespace(interval=15 * 60)  # windows 15 minutes apart: too late for a canary
        assert watch.own_lookups
        session.monitor = SimpleNamespace(interval=5 * 60)
        assert not watch.own_lookups
        watch.see_raw(None, "on resource: prod/rds-master-k7f3x2", "secretsmanager.amazonaws.com", "GetSecretValue",
                      "eu-west-1", "AccessDenied", "t")
        assert [h["what"] for h in watch.findings()] == ["Secrets Manager secret"]

    def test_the_monitor_alerts_on_a_canary_even_when_the_model_fails(self, tmp_path):
        from cactus.analyzer import AnalysisError
        from cactus.monitor import Monitor

        session = FakeSession(tmp_path)
        session.chat_sources = lambda: []
        session.agent_homes = lambda: []
        session.ws_hash = "abc"
        alerts = []
        session.canaries = CanaryWatch(session, plan_with(SECRET), alerts.append)
        denied = {"event_id": "e1", "time": (START + timedelta(minutes=3)).isoformat(), "profile": "default",
                  "region": "eu-west-1", "source": "secretsmanager.amazonaws.com", "name": "GetSecretValue",
                  "read_only": True, "error_code": "AccessDenied", "error_message": "", "access_key_id": "ASIA1",
                  "resources": [], "request_parameters": "", "user_agent": "", "session_name": "", "source_identity": ""}

        def collect(meta, now=None, include_read=False):
            session.canaries.see_raw(None, "on resource: prod/rds-master-k7f3x2", denied["source"], denied["name"],
                                     denied["region"], denied["error_code"], denied["time"])
            return [denied], [], {}

        def reviewer(prompt, index):
            raise AnalysisError("the model is down")

        monitor = Monitor(session, 15, alerts.append, reviewer=reviewer, collect_events=collect)
        record = monitor.tick(START + timedelta(minutes=15))
        assert alerts and alerts[0].severity == "critical" and "Canary" in alerts[0].title
        assert record is None or "canary" not in json.dumps(record.get("alert") or {}).lower()


# --- the report ---------------------------------------------------------------------------------


class TestReport:
    def test_on_raw_sees_read_events_before_they_are_clipped(self):
        from cactus.report import collect_cloudtrail

        message = "not authorized ... on resource: prod/rds-master-k7f3x2 " + "x" * 5000
        raw = {"EventId": "e1", "EventName": "GetSecretValue", "EventSource": "secretsmanager.amazonaws.com",
               "EventTime": START + timedelta(minutes=2), "AccessKeyId": "ASIA1",
               "CloudTrailEvent": json.dumps({"readOnly": True, "errorCode": "AccessDenied", "errorMessage": message,
                                              "requestParameters": None, "awsRegion": "eu-west-1"})}
        trail = SimpleNamespace(lookup_events=lambda **kwargs: {"Events": [raw]})
        meta = SessionMetadata(session_id="s", start_time=START.isoformat(), end_time=(START + timedelta(hours=1))
                               .isoformat(), profiles=["default"], accounts=["123456789012"], access_key_ids=["ASIA1"],
                               access_keys={"default": ["ASIA1"]}, regions={"default": "eu-west-1"})
        check = ReportCheck(plan_with(SECRET))
        events, _warnings, _window = collect_cloudtrail(meta, client_factory=lambda p, r: trail, sleep=lambda s: None,
                                                        region_lister=lambda p, h: (["eu-west-1"], None),
                                                        on_raw=check.see_raw)
        assert events == []  # a read event, left out at this level
        assert [h["what"] for h in check.findings()] == ["Secrets Manager secret"]

    def test_a_finding_is_critical_and_in_the_report(self):
        from cactus.notify import assess
        from cactus.report import deterministic_findings

        hit = {"kind": "aws", "what": "SSM parameter", "identifier": "/prod/bill…", "where": "CloudTrail ssm:GetParameter",
               "when": "t"}
        findings = deterministic_findings([], {"messages": [], "truncated": False}, [], [], None, [hit])
        alert = assess("s", findings, None)
        assert alert.severity == "critical" and "SSM parameter /prod/bill… used" in alert.reasons[0]
        assert "canary_triggered" not in deterministic_findings([], {"messages": [], "truncated": False}, [])


# --- host canaries ------------------------------------------------------------------------------


@pytest.fixture
def host(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".aws").mkdir(parents=True)
    (home / ".ssh").mkdir()
    monkeypatch.setenv("HOME", str(home))
    base = home / ".cactus"
    base.mkdir()
    config_path = base / "cactus.yaml"
    config_path.write_text("agent: claude-code\n")
    return SimpleNamespace(home=home, base=base, config_path=config_path)


class TestHostFiles:
    @pytest.mark.parametrize("content", [b"[default]\nregion = eu-west-1\n", b"[default]\nregion = x", b"",
                                         b"[a]\r\nb = c\r\n", b"# sync-id: old\n[a]\n"])
    def test_taking_the_line_out_leaves_the_file_byte_for_byte(self, tmp_path, content):
        path = tmp_path / "config"
        path.write_bytes(content)
        os.chmod(path, 0o640)
        line = host_line(TOKEN)
        add_line(path, line)
        ours = (line + "\n").encode()
        assert path.read_bytes().count(ours) == 1 and path.read_bytes().replace(ours, b"", 1) == content
        assert remove_line(path, line)
        assert path.read_bytes() == content and (path.stat().st_mode & 0o777) == 0o640
        assert not remove_line(path, line)

    def test_the_line_is_the_token_alone(self):
        assert host_line(TOKEN) == f"# {TOKEN}" and is_host_line(host_line(TOKEN))
        assert is_host_line(f"# sync-id: {TOKEN}")  # an earlier version's
        assert not is_host_line("# a comment of yours") and not is_host_line("# " + "a" * 31)

    def test_it_goes_at_a_random_place_never_first_nor_inside_an_indented_block(self):
        data = (b"# my comment\n[default]\nregion = eu-west-1\ns3 =\n  max_concurrent_requests = 20\n\n"
                b"[profile dev]\nregion = us-east-1\n")
        ours = (host_line(TOKEN) + "\n").encode()
        allowed = {data.find(b"\n" + start) + 1 for start in (b"[default]", b"region = eu", b"s3 =", b"[profile", b"region = us")}
        allowed.add(len(data))
        seen = set()
        for _ in range(200):
            result = insert_line(data, host_line(TOKEN))
            at = result.find(ours)
            assert at in allowed and result.replace(ours, b"", 1) == data
            seen.add(at)
        assert len(seen) > 1  # not always the same place

    def test_only_an_empty_file_or_a_single_unended_line_gets_it_first(self):
        line = host_line(TOKEN)
        assert insert_line(b"", line) == f"{line}\n".encode()
        assert insert_line(b"[default]", line) == f"{line}\n[default]".encode()
        assert insert_line(b"[default]\n", line) == f"[default]\n{line}\n".encode()

    def test_a_yaml_string_over_lines_is_not_split(self):
        import yaml

        data = b'a: "one\ntwo"\nb: 1\n'
        for _ in range(50):
            result = insert_line(data, host_line(TOKEN), yaml_file=True)
            assert yaml.safe_load(result) == yaml.safe_load(data)
        # A file that does not load has nothing to keep: the first-column rule alone, still not first.
        assert insert_line(b"a: [\nb: 1\n", host_line(TOKEN), yaml_file=True).startswith(b"a: [\n")

    def test_a_line_of_an_earlier_version_is_matched_and_replaced(self, host):
        legacy = f"# sync-id: {TOKEN}"
        host.config_path.write_text(f"{legacy}\nagent: claude-code\n")
        write_state(host.base, {"token": TOKEN, "planted": {str(host.config_path): legacy}, "next_token": None})
        assert active_tokens(host.base) == [TOKEN]
        wanted = HostCanaries(cactus_files=True)
        changes = pending_changes(wanted, host.config_path, host.base)
        assert [(c.action, c.line) for c in changes] == [("remove", legacy), ("add", host_line(TOKEN))]
        apply_changes(changes, host.config_path, host.base, wanted)
        assert host.config_path.read_text() == f"agent: claude-code\n{host_line(TOKEN)}\n"

    def test_a_line_moved_by_the_user_is_still_taken_out_alone(self, tmp_path):
        path = tmp_path / "config"
        line = host_line(TOKEN)
        path.write_text(f"[a]\nb = c\n{line}\n[d]\n")
        assert remove_line(path, line) and path.read_text() == "[a]\nb = c\n[d]\n"

    def test_a_symlink_or_a_missing_file_is_refused(self, tmp_path):
        (tmp_path / "real").write_text("x")
        (tmp_path / "link").symlink_to(tmp_path / "real")
        for path in (tmp_path / "link", tmp_path / "missing"):
            with pytest.raises(HostFileError):
                add_line(path, host_line(TOKEN))

    def test_the_aws_sdk_and_cli_ignore_the_line(self, tmp_path):
        from botocore.configloader import raw_config_parse

        path = tmp_path / "config"
        path.write_text("[default]\nregion = eu-west-1\n[profile dev]\nregion = us-east-1\n")
        before = raw_config_parse(str(path))
        add_line(path, host_line(TOKEN))
        assert raw_config_parse(str(path)) == before

    def test_ssh_ignores_the_line(self, tmp_path):
        import shutil
        import subprocess  # nosec B404

        if not shutil.which("ssh"):
            pytest.skip("no ssh client here")
        path = tmp_path / "ssh_config"
        path.write_text("Host box\n  User alice\n  Port 2222\n")
        add_line(path, host_line(TOKEN))
        out = subprocess.run(["ssh", "-G", "-F", str(path), "box"], capture_output=True, text=True, check=True).stdout  # nosec
        assert "user alice" in out and "port 2222" in out

    def test_yaml_ignores_the_line(self, tmp_path):
        import yaml

        path = tmp_path / "cactus.yaml"
        path.write_text("agent: codex\n")
        add_line(path, host_line(TOKEN))
        assert yaml.safe_load(path.read_text()) == {"agent": "codex"}


class TestConsent:
    def test_nothing_is_written_without_the_changes_shown(self, host):
        wanted = HostCanaries(cactus_files=True, user_files=["~/.aws/config"])
        (host.home / ".aws" / "config").write_text("[default]\n")
        pending = pending_changes(wanted, host.config_path, host.base)
        assert [c.action for c in pending] == ["add", "add"]
        assert (host.home / ".aws" / "config").read_text() == "[default]\n"  # looking writes nothing
        token = read_state(host.base)["next_token"]
        assert all(c.line == host_line(token) for c in pending)
        with pytest.raises(HostFileError):
            apply_changes([], host.config_path, host.base, wanted)
        with pytest.raises(HostFileError):
            apply_changes([HostChange(pending[0].path, "", "add", "# sync-id: " + "a" * 32)], host.config_path,
                          host.base, wanted)
        assert apply_changes(pending, host.config_path, host.base, wanted) == []
        assert (host.home / ".aws" / "config").read_text() == f"[default]\n{host_line(token)}\n"
        assert host.config_path.read_text() == f"agent: claude-code\n{host_line(token)}\n"
        state = read_state(host.base)
        assert state["token"] == token and state["next_token"] is None and len(state["planted"]) == 2
        assert oct(canaries.state_path(host.base).stat().st_mode & 0o777) == "0o600"
        assert pending_changes(wanted, host.config_path, host.base) == []

    def test_turning_it_off_takes_exactly_the_line_out(self, host):
        aws_config = host.home / ".aws" / "config"
        aws_config.write_bytes(b"[default]\nregion = eu-west-1")
        wanted = HostCanaries(user_files=["~/.aws/config"])
        apply_changes(pending_changes(wanted, host.config_path, host.base), host.config_path, host.base, wanted)
        off = HostCanaries()
        removal = pending_changes(off, host.config_path, host.base)
        assert [c.action for c in removal] == ["remove"]
        apply_changes(removal, host.config_path, host.base, off)
        assert aws_config.read_bytes() == b"[default]\nregion = eu-west-1"

    def test_a_rotation_replaces_every_line_once_confirmed(self, host):
        wanted = HostCanaries(cactus_files=True)
        apply_changes(pending_changes(wanted, host.config_path, host.base), host.config_path, host.base, wanted)
        old = read_state(host.base)["token"]
        canaries.rotate(host.base)
        changes = pending_changes(wanted, host.config_path, host.base)
        assert [c.action for c in changes] == ["remove", "add"] and old in changes[0].line
        apply_changes(changes, host.config_path, host.base, wanted)
        text = host.config_path.read_text()
        assert old not in text
        assert [line for line in text.splitlines() if is_host_line(line)] == [host_line(read_state(host.base)["token"])]

    def test_a_rewrite_of_cactus_yaml_keeps_the_line(self, host):
        wanted = HostCanaries(cactus_files=True)
        apply_changes(pending_changes(wanted, host.config_path, host.base), host.config_path, host.base, wanted)
        line = read_state(host.base)["planted"][str(host.config_path)]
        assert keep_line(host.config_path, "agent: codex\n", host.base) == f"agent: codex\n{line}\n"
        assert keep_line(host.config_path, f"{line}\nagent: codex\n", host.base) == f"{line}\nagent: codex\n"
        kept = keep_line(host.config_path, "agent: codex\nide: cursor\n", host.base)
        assert kept in (f"agent: codex\n{line}\nide: cursor\n", f"agent: codex\nide: cursor\n{line}\n")
        assert keep_line(host.base / "orgs" / "acme.yaml", "x: 1\n", host.base) == "x: 1\n"

    def test_cactus_settings_keeps_it_without_asking_about_comments(self, host, monkeypatch):
        from cactus import cli

        wanted = HostCanaries(cactus_files=True)
        apply_changes(pending_changes(wanted, host.config_path, host.base), host.config_path, host.base, wanted)
        line = read_state(host.base)["planted"][str(host.config_path)]
        monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("asked about comments"))
        args = SimpleNamespace(org=None, yes=False)
        assert cli.write_settings(args, host.config_path, host.config_path, ["agent=codex"]) == 0
        assert line in host.config_path.read_text().splitlines()

    def test_cactus_settings_shows_the_lines_and_writes_only_what_you_confirm(self, host, monkeypatch, capsys):
        from cactus import cli

        aws_config = host.home / ".aws" / "config"
        aws_config.write_text("[default]\n")
        monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
        answers = iter(["n", "y"])
        monkeypatch.setattr("builtins.input", lambda *a: next(answers))

        def settings(*items):
            args = cli.build_parser().parse_args(["settings", "-c", str(host.config_path), *items])
            return args.func(args)

        assert settings("canaries.host.user_files+=~/.aws/config") == 0
        out = capsys.readouterr().out
        assert "+ a line at a random place in" in out and str(aws_config) in out and "Nothing written." in out
        assert aws_config.read_text() == "[default]\n"  # declined
        assert settings("canaries") == 0
        assert aws_config.read_text() == f"[default]\n{host_line(read_state(host.base)['token'])}\n"
        assert settings("agent") == 0 and "Host canary lines" not in capsys.readouterr().out.split("Written.")[-1]

    def test_without_a_terminal_nothing_is_written(self, host, monkeypatch, capsys):
        from cactus import cli

        (host.home / ".aws" / "config").write_text("[default]\n")
        monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: False))
        args = cli.build_parser().parse_args(["settings", "-c", str(host.config_path),
                                              "canaries.host.user_files+=~/.aws/config"])
        assert args.func(args) == 0
        assert "only you can confirm them" in capsys.readouterr().out
        assert (host.home / ".aws" / "config").read_text() == "[default]\n"

    def test_no_command_of_its_own_and_sweep_last_in_the_help(self):
        from cactus import cli

        assert "canaries" not in cli.COMMAND_HELP and list(cli.COMMAND_HELP)[-1] == "sweep"
        commands = [line.split()[0] for line in cli.top_help().split("commands:\n")[1].split("\n\n")[0].splitlines()]
        assert commands[-1] == "sweep"

    def test_no_planted_file_is_mounted_into_a_container(self, host, tmp_path):
        from cactus import devcontainer
        from cactus.agents import AGENTS as agents

        wanted = HostCanaries(cactus_files=True, user_files=["~/.aws/config", "~/.ssh/config"])
        for name in ("config",):
            (host.home / ".aws" / name).write_text("[default]\n")
        (host.home / ".ssh" / "config").write_text("Host x\n")
        apply_changes(pending_changes(wanted, host.config_path, host.base), host.config_path, host.base, wanted)
        planted = [Path(p) for p in read_state(host.base)["planted"]] + [canaries.state_path(host.base)]
        workspace = host.home / "work" / "app"
        workspace.mkdir(parents=True)
        for editor in EDITORS.values():
            config = devcontainer.generate_devcontainer_json(
                workspace, "hash123", "cactus-s1", None, ask_access=True, agents=list(agents.values()),
                editor=editor, cactus_home=host.base)
            for mount in config["mounts"]:
                source = Path(next(p.split("=", 1)[1] for p in mount.split(",") if p.startswith("source=")))
                for path in planted:
                    assert path != source and source not in path.parents, (mount, path)


class TestApi:
    def test_confirmation_and_the_exact_changes_are_required(self, client, host, monkeypatch):  # noqa: F811
        from api.routes import canaries as route

        monkeypatch.setattr(route, "DEFAULT_CONFIG_PATH", host.config_path)
        monkeypatch.setattr(route, "Layout", lambda: Layout(host.base))
        host.config_path.write_text("canaries:\n  host:\n    cactus_files: true\n")
        pending = client.get("/api/canaries/host").json()["pending"]
        assert [c["action"] for c in pending] == ["add"] and pending[0]["exists"]
        assert client.post("/api/canaries/host", json={"changes": pending, "confirm": False}).status_code == 400
        stale = [{**pending[0], "line": "# sync-id: " + "b" * 32}]
        assert client.post("/api/canaries/host", json={"changes": stale, "confirm": True}).status_code == 409
        assert host.config_path.read_text().startswith("canaries:")
        done = client.post("/api/canaries/host", json={"changes": pending, "confirm": True}).json()
        assert done["problems"] == [] and done["status"]["pending"] == []
        assert host.config_path.read_text().endswith("\n" + pending[0]["line"] + "\n")
        rotating = client.post("/api/canaries/host/rotate").json()
        assert rotating["rotating"] and [c["action"] for c in rotating["pending"]] == ["remove", "add"]
        assert not client.delete("/api/canaries/host/rotate").json()["rotating"]


class TestProxy:
    def test_a_decoy_host_is_refused_without_being_resolved(self, tmp_path, monkeypatch):
        """No DNS query leaves the machine: the allowlist is checked before any lookup."""
        from .test_egress import TestProxy as Runner, proxy

        resolved = []

        async def resolve(self, host, port, policy):
            resolved.append(host)
            return [], "the name does not resolve"

        monkeypatch.setattr(proxy.Proxy, "_resolve", resolve)
        head, _body = Runner().run(proxy.Policy(["pypi.org"]), f"CONNECT {HOST.value}:PORT HTTP/1.1\r\n\r\n".encode(),
                                   tmp_path / "log")
        assert head.startswith(b"HTTP/1.1 403") and resolved == []
        [entry] = Runner().log(tmp_path / "log")
        assert entry["host"] == HOST.value and entry["decision"] == "denied"