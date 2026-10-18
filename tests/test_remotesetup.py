"""Set up (remotesetup.py): the network, the NAT gateway, the image and the record, with EC2 faked."""

import json
from types import SimpleNamespace

import pytest

from cactus import remote as remote_module
from cactus import remotesetup
from cactus.config import Config, Layout
from cactus.remote import RemoteState


class FakeEC2:
    """Records the calls; answers what Set up reads."""

    def __init__(self, nats=(), images=()):
        self.calls = []
        self.nats = list(nats)
        self.images = list(images)

    def __getattr__(self, name):
        answers = {
            "describe_instance_type_offerings": {"InstanceTypeOfferings": [{"Location": "eu-west-1b"},
                                                                           {"Location": "eu-west-1a"}]},
            "create_vpc": {"Vpc": {"VpcId": "vpc-1"}},
            "create_internet_gateway": {"InternetGateway": {"InternetGatewayId": "igw-1"}},
            "create_route_table": {"RouteTable": {"RouteTableId": f"rtb-{len(self.calls)}"}},
            "allocate_address": {"AllocationId": "eipalloc-1"},
            "create_nat_gateway": {"NatGateway": {"NatGatewayId": "nat-1"}},
            "describe_nat_gateways": {"NatGateways": self.nats},
            "describe_images": {"Images": self.images},
        }

        def call(**kw):
            self.calls.append((name, kw))
            if name == "create_subnet":
                return {"Subnet": {"SubnetId": "subnet-0aaa0001" if kw["CidrBlock"] == remotesetup.PUBLIC_CIDR
                                   else "subnet-0bbb0002"}}
            return answers.get(name, {})
        return call

    def get_waiter(self, name):
        return SimpleNamespace(wait=lambda **kw: self.calls.append(("wait", name)))

    def names(self):
        return [name for name, _ in self.calls]


def test_a_public_network_has_no_nat():
    ec2 = FakeEC2()
    made = remotesetup.make_network(ec2, "public", "t3.large", say=lambda _: None)
    assert made["zone"] == "eu-west-1a" and made["subnet"] == made["public_subnet"] == "subnet-0aaa0001"
    assert "private_route_table" not in made and "allocate_address" not in ec2.names()
    route = dict(ec2.calls)["create_route"]
    assert route["GatewayId"] == "igw-1" and route["DestinationCidrBlock"] == "0.0.0.0/0"
    assert remotesetup.nat_up(ec2, made, say=lambda _: None) is None


def test_a_private_network_gets_its_nat_only_when_asked():
    ec2 = FakeEC2()
    made = remotesetup.make_network(ec2, "private", "t3.large", say=lambda _: None)
    assert made["subnet"] == "subnet-0bbb0002" and made["private_route_table"]
    assert "create_nat_gateway" not in ec2.names()  # nothing that costs until a start, or a kept NAT, asks for it
    assert remotesetup.nat_up(ec2, made, say=lambda _: None) == "nat-1"
    assert dict(ec2.calls)["create_nat_gateway"]["TagSpecifications"][0]["Tags"][0]["Value"] == "nat"


def test_nat_down_leaves_a_kept_one():
    network = {"kind": "private", "public_subnet": "subnet-0aaa0001", "private_route_table": "rtb-2"}
    kept = FakeEC2(nats=[{"NatGatewayId": "nat-1", "Tags": [{"Key": "cactus:remote", "Value": "nat-kept"}]}])
    assert remotesetup.nat_down(kept, network, say=lambda _: None) is False and "delete_nat_gateway" not in kept.names()
    ours = FakeEC2(nats=[{"NatGatewayId": "nat-1", "Tags": [{"Key": "cactus:remote", "Value": "nat"}],
                          "NatGatewayAddresses": [{"AllocationId": "eipalloc-1"}]}])
    assert remotesetup.nat_down(ours, network, say=lambda _: None) is True
    assert ours.names()[-3:] == ["delete_nat_gateway", "wait", "release_address"]


def test_an_image_is_used_only_when_it_is_ours_and_fits(tmp_path):
    record = {"image": {"id": "ami-1", "arch": "amd64"}}
    tagged = {"State": "available", "Tags": [{"Key": "cactus:remote", "Value": "image"}]}
    assert remotesetup.usable_image(FakeEC2(images=[tagged]), record, "amd64", lambda _: None) == "ami-1"
    assert remotesetup.usable_image(FakeEC2(images=[tagged]), record, "arm64", lambda _: None) is None
    assert remotesetup.usable_image(FakeEC2(images=[{**tagged, "Tags": []}]), record, "amd64", lambda _: None) is None
    assert remotesetup.usable_image(FakeEC2(images=[]), record, "amd64", lambda _: None) is None
    assert remotesetup.usable_image(FakeEC2(), {}, "amd64", lambda _: None) is None


def test_the_images_tools_images():
    assert remotesetup.image_sets(["claude-code", "codex", "editor", "kiro"]) == [["claude-code"], ["codex"], []]


def test_the_record_is_kept_by_profile_and_region(tmp_path):
    layout = Layout(base=tmp_path / ".cactus")
    remotesetup.save_record(layout, "sandbox", "eu-west-1", {"network": {"vpc": "vpc-1"}})
    remotesetup.save_record(layout, "sandbox", "us-east-1", {"image": {"id": "ami-2"}})
    assert remotesetup.load_record(layout, "sandbox", "eu-west-1") == {"network": {"vpc": "vpc-1"}}
    remotesetup.save_record(layout, "sandbox", "eu-west-1", {})
    assert remotesetup.load_record(layout, "sandbox", "eu-west-1") == {}
    assert json.loads(remotesetup.record_file(layout).read_text()) == {"sandbox/us-east-1": {"image": {"id": "ami-2"}}}


def test_the_window_starts_from_the_settings(tmp_path):
    layout = Layout(base=tmp_path / ".cactus")
    config = Config._from_dict({"agent": "codex", "tools": ["jq"], "remote": {"profile": "sandbox",
                                                                               "public_subnet": True}})
    found = remotesetup.describe(layout, config, "eu-west-1")
    # No network unless asked for: the advanced part only preselects the kind remote.public_subnet says.
    assert found["defaults"] == {"network": "config", "agents": ["codex"], "tools": ["jq"], "companion": False}
    signing_in = Config._from_dict({"remote": {"profile": "sandbox", "mobile_signin": True}})
    assert remotesetup.describe(layout, signing_in, "eu-west-1")["defaults"]["companion"]  # its page preselected
    assert found["suggested_network"] == "public"
    config = Config._from_dict({"ide": "kiro", "agent": [], "remote": {"profile": "sandbox",
                                                                       "subnet": "subnet-0123abcd"}})
    found = remotesetup.describe(layout, config, "eu-west-1")
    assert found["defaults"]["network"] == "config" and found["defaults"]["agents"] == ["editor"]


def test_a_choice_is_checked():
    with pytest.raises(remotesetup.SetupError):
        remotesetup.Choice(network="somewhere").check()
    with pytest.raises(remotesetup.SetupError):
        remotesetup.Choice(agents=["claude-code; rm -rf /"]).check()
    remotesetup.Choice(network="private", agents=["claude-code", "editor"], tools=["jq", "-terraform"]).check()


def test_the_image_holds_nothing_of_a_session():
    """The builder is cleaned before it is imaged: cactus's files, every SSH key, cloud-init's state; then it stops."""
    script = remotesetup.CLEAN_SCRIPT
    assert script.startswith("set -eu")
    for removed in ("/opt/cactus/lib/*", "/home/admin/.ssh", "/root/.ssh", "/etc/ssh/ssh_host_*", "/var/lib/cactus",
                    "/etc/cactus-deadline", "cloud-init clean --logs --machine-id --seed"):
        assert removed in script
    assert script.rstrip().endswith("systemctl poweroff --no-block")


def test_the_builder_keeps_cloud_init_and_its_instances_skip_the_installs():
    builder = remote_module.bootstrap_script(90, public_key="ssh-ed25519 AAAA builder", for_image=True)
    session = remote_module.bootstrap_script(60, public_key="ssh-ed25519 AAAA session")
    assert "cloud-init.disabled" not in builder and "touch /etc/cloud/cloud-init.disabled" in session
    assert f"if [ ! -f {remotesetup.IMAGE_MARKER} ]; then\napt-get update" in session
    # Whatever the image, the ways in are closed again and only the session's key is let in.
    assert "AuthorizedKeysCommand none" in session and "ssh-ed25519 AAAA session" in session


class TestThePlanSaysWhatIsSet:
    def lines(self, tmp_path, monkeypatch, remote, record=None, channel=None, **extra):
        layout = Layout(base=tmp_path / ".cactus")
        if record:
            remotesetup.save_record(layout, "sandbox", "eu-west-1", record)
        config = Config._from_dict({"agent": "claude-code", "remote": {"profile": "sandbox", "region": "eu-west-1",
                                                                       **remote},
                                    **({"channel": channel} if channel else {}), **extra})
        monkeypatch.setattr(remote_module, "check_subnet", lambda ec2, subnet, allowed: ("vpc-1", True))
        monkeypatch.setattr(remote_module, "aws_session", lambda *a: SimpleNamespace(client=lambda name: None))
        remote_module.remote_agent(config)
        return "\n".join(remote_module.plan_lines(config, layout, "Claude Code", "edits", False, False))

    def test_a_public_subnet_of_yours(self, tmp_path, monkeypatch):
        text = self.lines(tmp_path, monkeypatch, {"subnet": "subnet-0123abcd", "public_subnet": True, "spot": False,
                                                  "end_with_credentials": True})
        assert "your subnet subnet-0123abcd, a public address (a public subnet)" in text
        assert "private address only" not in text and "on demand" in text
        assert "the session ends with them" in text
        assert "a KMS key of this session's own" in text and "Debian's latest" in text

    def test_cactus_network_and_image(self, tmp_path, monkeypatch):
        record = {"network": {"kind": "private", "vpc": "vpc-1", "subnet": "subnet-0aaa0001"}, "disk_key": "arn:k",
                  "image": {"id": "ami-1", "built_at": "2030-01-01", "sets": [["codex"]], "tools": [],
                            "dockerfile": "old"}}
        text = self.lines(tmp_path, monkeypatch, {"subnet": "subnet-0aaa0001"}, record)
        assert "cactus's private network (subnet-0aaa0001)" in text and "deleted once the work is back" in text
        assert "cactus's ami-1" in text and "built at the start" in text  # Claude Code's tools image is not in it
        assert "your own KMS key, kept" in text

    def test_no_subnet_at_all_is_said_before_anything(self, tmp_path, monkeypatch):
        with pytest.raises(remote_module.RemoteError, match="Set up"):
            self.lines(tmp_path, monkeypatch, {})

    def test_the_channel_as_set(self, tmp_path, monkeypatch):
        text = self.lines(tmp_path, monkeypatch, {"subnet": "subnet-0123abcd"},
                          channel={"type": "telegram", "agent_replies": False, "totp": True})
        assert "agent's replies off" in text and "need an authenticator code" in text

    def test_the_role_way_says_the_models_credentials_end(self, tmp_path, monkeypatch):
        """REMOTE-9: Bedrock's agent_profile goes the user's way, temporary, whatever remote.credentials is."""
        text = self.lines(tmp_path, monkeypatch, {"subnet": "subnet-0123abcd", "credentials": "role"},
                          auth={"mode": "bedrock", "agent_profile": "bedrock-agent"})
        assert "the instances' role" in text and "(no end)" in text
        assert "your temporary credentials of bedrock-agent, until that profile's session ends" in text
        assert "Who else could read it while it runs (the sessions of the cactus role, your temporary " \
               "credentials of bedrock-agent" in text


def test_a_session_key_is_made_when_none_is_kept(monkeypatch):
    from cactus import diskkey

    made = []
    monkeypatch.setattr(diskkey, "ensure", lambda *a, **kw: None)
    monkeypatch.setattr(diskkey, "session_key",
                        lambda session, remote_id, say, allow_spot=True: made.append((remote_id, allow_spot)) or "arn:s")
    assert diskkey.disk_key(None, "cactus", remote_id="r1", spot=False) == ("arn:s", True) and made == [("r1", False)]
    monkeypatch.setattr(diskkey, "ensure", lambda *a, **kw: "arn:kept")
    assert diskkey.disk_key(None, "cactus", remote_id="r2") == ("arn:kept", False)
    assert diskkey.disk_key(None, "account") == (None, False)


def test_the_nat_goes_with_the_last_session_that_needs_it(tmp_path, monkeypatch):
    layout = Layout(base=tmp_path / ".cactus")
    remotesetup.save_record(layout, "sandbox", "eu-west-1", {"network": {"kind": "private", "vpc": "vpc-1"}})
    downs = []
    monkeypatch.setattr(remotesetup, "nat_down", lambda ec2, network, say: downs.append(network["vpc"]))
    first = RemoteState(id="r20300101-000000-aaaaaa", workspace="/w", ws_hash="h", profile="sandbox",
                        region="eu-west-1", status="launched", nat=True)
    second = RemoteState(id="r20300101-000001-bbbbbb", workspace="/w", ws_hash="h", profile="sandbox",
                         region="eu-west-1", status="fetched", nat=True, session_key="arn:s")
    first.save(layout)
    second.save(layout)
    session = SimpleNamespace(client=lambda name: SimpleNamespace(
        schedule_key_deletion=lambda **kw: downs.append(("key", kw["KeyId"]))))
    remote_module.release_session_resources(layout, second, session, say=lambda _: None)
    assert downs == [] and second.nat is False and second.session_key == "arn:s"  # the first still runs there
    remote_module.release_session_resources(layout, second, session, say=lambda _: None, retire_key=True)
    assert downs == [("key", "arn:s")]
    first.status = "fetched"
    first.save(layout)
    remote_module.release_session_resources(layout, first, session, say=lambda _: None)
    assert downs[-1] == "vpc-1"


def test_the_builder_is_terminated_whatever_happens(tmp_path, monkeypatch):
    layout = Layout(base=tmp_path / ".cactus")
    config = Config._from_dict({"remote": {"profile": "sandbox", "subnet": "subnet-0123abcd"}})
    ec2 = FakeEC2(images=[{"RootDeviceName": "/dev/xvda"}])
    ec2.run_instances = lambda **kw: ec2.calls.append(("run_instances", kw)) or {"Instances": [{"InstanceId": "i-0b"}]}
    session = SimpleNamespace(region_name="eu-west-1", client=lambda name: ec2 if name == "ec2" else SimpleNamespace(
        get_parameter=lambda Name: {"Parameter": {"Value": "ami-debian"}}))
    monkeypatch.setattr(remotesetup, "network_resources", lambda *a: remote_module.Resources(
        subnet="subnet-0123abcd", vpc="vpc-1", security_group="sg-1", endpoint="eice-0123456789abcdef0"))
    monkeypatch.setattr(remote_module, "instance_architecture", lambda ec2, kind: "amd64")
    monkeypatch.setattr(remote_module, "session_key", lambda directory: "ssh-ed25519 AAAA builder")
    monkeypatch.setattr(remote_module, "wait_for", lambda *a, **kw: None)
    monkeypatch.setattr(remote_module, "upload", lambda *a, **kw: None)
    monkeypatch.setattr(remote_module, "package_tarball", lambda: b"")

    class Broken:
        def __init__(self, *a, **kw):
            pass

        def prepare(self):
            pass

        def ssh(self, command, **kw):
            raise remote_module.RemoteError("on the instance: docker failed")
    monkeypatch.setattr(remote_module, "Connection", Broken)
    with pytest.raises(remote_module.RemoteError, match="docker failed"):
        remotesetup.build_image(session, layout, config, None, ["claude-code"], [], say=lambda _: None)
    assert ec2.names()[-1] == "terminate_instances"
    launched = dict(ec2.calls)["run_instances"]
    assert "KmsKeyId" not in launched["BlockDeviceMappings"][0]["Ebs"]  # the account's EBS key: it holds no secret
    assert "cloud-init.disabled" not in launched["UserData"]


def test_a_network_made_goes_into_the_settings(tmp_path, monkeypatch):
    layout = Layout(base=tmp_path / ".cactus")
    path = tmp_path / "cactus.yaml"
    path.write_text("profiles: [dev]\nremote:\n  profile: sandbox\n  max_hours: 2\n")
    ec2 = FakeEC2()
    session = SimpleNamespace(region_name="eu-west-1", client=lambda name: ec2 if name == "ec2" else SimpleNamespace(
        get_caller_identity=lambda: {"Account": "123456789012"}))
    monkeypatch.setattr(remote_module, "aws_session", lambda profile, region: session)
    made = []
    monkeypatch.setattr(remotesetup, "network_resources", lambda session, config, network, say: made.append(network))
    config = Config._from_dict({"remote": {"profile": "sandbox"}})
    remotesetup.prepare(layout, config, remotesetup.Choice(network="public"), say=lambda _: None, config_path=path)
    import yaml
    written = yaml.safe_load(path.read_text())
    assert written["remote"] == {"profile": "sandbox", "max_hours": 2, "subnet": "subnet-0aaa0001",
                                 "public_subnet": True}
    assert written["profiles"] == ["dev"] and made[0]["kind"] == "public"
    # Later starts find it as cactus's, by the subnet the settings name.
    record = remotesetup.load_record(layout, "sandbox", "eu-west-1")
    assert remotesetup.cactus_network(Config._from_dict({"remote": {"subnet": "subnet-0aaa0001"}}).remote, record)
    assert remotesetup.cactus_network(Config._from_dict({"remote": {"subnet": "subnet-0ccc0001"}}).remote,
                                      record) is None


def test_by_default_no_network_is_made(tmp_path, monkeypatch):
    layout = Layout(base=tmp_path / ".cactus")
    ec2 = FakeEC2()
    session = SimpleNamespace(region_name="eu-west-1", client=lambda name: ec2 if name == "ec2" else SimpleNamespace(
        get_caller_identity=lambda: {"Account": "123456789012"}))
    monkeypatch.setattr(remote_module, "aws_session", lambda profile, region: session)
    said = []
    remotesetup.prepare(layout, Config._from_dict({"remote": {"profile": "sandbox"}}), remotesetup.Choice(),
                        say=said.append, config_path=tmp_path / "never.yaml")
    assert "create_vpc" not in ec2.names() and not (tmp_path / "never.yaml").exists()
    assert any("No subnet yet" in line for line in said)
    with pytest.raises(remotesetup.SetupError, match="image"):
        remotesetup.prepare(layout, Config._from_dict({"remote": {"profile": "sandbox"}}),
                            remotesetup.Choice(image=True, agents=["codex"]), say=lambda _: None)


class TestCompanionPage:
    """remotesetup.companion_page: hosted in remote.profile's account, this release's page, its address kept."""

    URL = "https://d111111abcdef8.cloudfront.net/"

    def setup(self, tmp_path, monkeypatch, hosted, served, digest="", version="v1"):
        from types import SimpleNamespace

        from cactus import companion, deploy

        layout = Layout(base=tmp_path / ".cactus")
        config = Config._from_dict({"remote": {"profile": "sandbox", "mobile_signin": True}})
        done = []
        state = {"hosted": hosted, "served": list(served), "version": version}
        monkeypatch.setattr(deploy, "companion_url", lambda session: (state.get("url") or self.URL)
                            if state["hosted"] else None)
        monkeypatch.setattr(deploy, "deploy_companion", lambda session, sleep=None: done.append("made") or (
            state.update(hosted=True, version="v-made") or self.URL))
        monkeypatch.setattr(deploy, "send_companion_page", lambda session: done.append("sent") or state.update(
            version="v-sent"))
        monkeypatch.setattr(deploy, "companion_page_version", lambda session: state["version"])
        monkeypatch.setattr(remotesetup, "_served_digest", lambda url: digest)

        def check(url):
            outcome = state["served"].pop(0) if state["served"] else "ok"
            if outcome == "old":
                raise companion.PageMismatch("not this release's")
            if outcome == "down":
                raise companion.CompanionError("could not be read")
        monkeypatch.setattr(companion, "check_page", check)
        session = SimpleNamespace(region_name="eu-west-1", client=lambda name: SimpleNamespace(
            get_caller_identity=lambda: {"Account": "123456789012"}))
        self.state = state
        return layout, config, session, done

    def record(self, layout, sha256="old-digest", version="v1", url=None):
        layout.channel.mkdir(parents=True, exist_ok=True)
        (layout.channel / remotesetup.PAGE_FILE).write_text(json.dumps({
            "url": url or self.URL, "account": "123456789012", "region": "eu-west-1", "sha256": sha256,
            "version": version}))

    def test_made_when_asked_and_its_address_kept(self, tmp_path, monkeypatch):
        import hashlib

        from cactus.companion import page

        layout, config, session, done = self.setup(tmp_path, monkeypatch, hosted=False, served=["down", "ok"])
        with pytest.raises(remotesetup.SetupError, match="Set up"):
            remotesetup.companion_page(layout, config, session=session)  # never made unasked
        assert done == [] and remotesetup.hosted_page(layout) is None
        url = remotesetup.companion_page(layout, config, say=lambda _: None, make=True, session=session,
                                         sleep=lambda _: None)
        assert url == self.URL and done == ["made"]  # a new address that did not answer at once is waited for
        assert remotesetup.hosted_page(layout) == {"url": self.URL, "account": "123456789012", "region": "eu-west-1",
                                                   "sha256": hashlib.sha256(page()).hexdigest(), "version": "v-made"}
        assert oct((layout.channel / remotesetup.PAGE_FILE).stat().st_mode & 0o777) == "0o600"
        assert remotesetup.companion_page(layout, config, say=lambda _: None, session=session) == self.URL

    def test_an_older_page_is_sent_again_once(self, tmp_path, monkeypatch):
        layout, config, session, done = self.setup(tmp_path, monkeypatch, hosted=True, served=["old", "ok"],
                                                   digest="old-digest")
        self.record(layout)  # what cactus sent before: an older release's page
        assert remotesetup.companion_page(layout, config, say=lambda _: None, session=session) == self.URL
        assert done == ["sent"] and remotesetup.hosted_page(layout)["version"] == "v-sent"
        layout, config, session, done = self.setup(tmp_path, monkeypatch, hosted=True, served=["old", "old"],
                                                   digest="old-digest")
        self.record(layout)
        with pytest.raises(remotesetup.SetupError, match="not this release's"):  # changed again at once: refused
            remotesetup.companion_page(layout, config, say=lambda _: None, session=session)

    def test_a_page_cactus_did_not_send_opens_nothing_until_a_new_key(self, tmp_path, monkeypatch):
        """COMP-2: the page holds the pairing: one changed outside cactus is not quietly put back."""
        layout, config, session, done = self.setup(tmp_path, monkeypatch, hosted=True, served=["old", "ok"],
                                                   digest="someone-elses")
        self.record(layout)
        with pytest.raises(remotesetup.SetupError, match="changed outside cactus.*new key"):
            remotesetup.companion_page(layout, config, say=lambda _: None, session=session)
        self.state["served"] = ["old"]
        with pytest.raises(remotesetup.SetupError, match="changed outside cactus"):  # nor by Set up
            remotesetup.companion_page(layout, config, say=lambda _: None, session=session, make=True)
        assert done == []
        said = []
        layout, config, session, done = self.setup(tmp_path, monkeypatch, hosted=True, served=["old", "ok"],
                                                   digest="someone-elses")
        url, record = remotesetup.prepare_page(layout, config, say=said.append, session=session, restore=True)
        assert url == self.URL and done == ["sent"] and any("changed outside cactus" in line for line in said)
        # S4: nothing recorded until the new key is there (the caller records it then)
        assert remotesetup.hosted_page(layout)["sha256"] == "old-digest"
        remotesetup.record_page(layout, record)
        assert remotesetup.hosted_page(layout)["version"] == "v-sent"

    def test_the_same_page_written_again_since_is_refused(self, tmp_path, monkeypatch):
        """COMP-2: another version in the bucket: what was served in between is unknown."""
        from cactus.companion import page

        import hashlib
        layout, config, session, done = self.setup(tmp_path, monkeypatch, hosted=True, served=["ok"], version="v2")
        self.record(layout, sha256=hashlib.sha256(page()).hexdigest(), version="v1")
        with pytest.raises(remotesetup.SetupError, match="sent again since this computer last did.*another "
                                                         "computer.*new key"):  # R6: said plainly
            remotesetup.companion_page(layout, config, say=lambda _: None, session=session)
        self.record(layout, sha256="", version="")  # recorded by an older cactus: said so
        with pytest.raises(remotesetup.SetupError, match="older cactus"):
            remotesetup.companion_page(layout, config, say=lambda _: None, session=session)

    def test_the_recorded_page_written_again_is_not_quietly_replaced(self, tmp_path, monkeypatch):
        """The older page this computer sent, but another version of it since: not updated over it."""
        layout, config, session, done = self.setup(tmp_path, monkeypatch, hosted=True, served=["old", "ok"],
                                                   digest="old-digest", version="v2")
        self.record(layout, version="v1")
        with pytest.raises(remotesetup.SetupError, match="sent again since"):
            remotesetup.companion_page(layout, config, say=lambda _: None, session=session)
        assert done == []

    def test_the_pairing_takes_a_computer_with_no_record(self, tmp_path, monkeypatch):
        """R6: the Web UI's pairing, without a new key, on a computer that never recorded the page."""
        layout, config, session, done = self.setup(tmp_path, monkeypatch, hosted=True, served=["ok"])
        with pytest.raises(remotesetup.SetupError, match="not paired on this computer"):
            remotesetup.prepare_page(layout, config, say=lambda _: None, session=session)
        url, record = remotesetup.prepare_page(layout, config, say=lambda _: None, session=session, pairing=True)
        assert url == self.URL and remotesetup.hosted_page(layout) is None and record["version"] == "v1"

    def test_another_address_than_the_paired_one_is_refused(self, tmp_path, monkeypatch):
        """COMP-1: the stack's address must be the one recorded, and CloudFront's."""
        layout, config, session, done = self.setup(tmp_path, monkeypatch, hosted=True, served=["ok"])
        self.record(layout, url="https://d222222abcdef8.cloudfront.net/")
        with pytest.raises(remotesetup.SetupError, match="not at https://d222222abcdef8"):
            remotesetup.companion_page(layout, config, say=lambda _: None, session=session)
        self.state["url"] = "https://evil.example/"
        with pytest.raises(remotesetup.SetupError, match="not CloudFront's"):
            remotesetup.prepare_page(layout, config, say=lambda _: None, session=session, restore=True)

    def test_only_a_cloudfront_address_is_read_back(self, tmp_path):
        layout = Layout(base=tmp_path / ".cactus")
        layout.channel.mkdir(parents=True)
        (layout.channel / remotesetup.PAGE_FILE).write_text('{"url": "https://evil.example/", "account": "1"}')
        assert remotesetup.hosted_page(layout) is None
