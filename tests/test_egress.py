"""Egress control: the allowlist, the proxy itself (real sockets, no Docker) and the session wiring."""

import asyncio
import importlib.util
import json

import pytest

from cactus import egress
from cactus.config import Config, EgressConfig, GitConfig, GitCredential
from cactus.devcontainer import ensure_network, generate_devcontainer_json

spec = importlib.util.spec_from_file_location("cactus_egress_proxy", egress.PROXY_DIR / "proxy.py")
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)


class TestConfig:
    def test_open_by_default(self):
        assert Config._from_dict({}).egress == EgressConfig()
        assert not Config._from_dict({}).egress.allowlist

    def test_short_and_full_forms(self):
        assert Config._from_dict({"egress": "allowlist"}).egress.allowlist
        e = Config._from_dict({"egress": {"mode": "allowlist", "allow": ["Example.com", "*.corp.example"],
                                          "packages": False, "analysis": True}}).egress
        assert (e.allow, e.packages, e.analysis) == (["example.com", "*.corp.example"], False, True)

    @pytest.mark.parametrize("value, message", [
        ({"mode": "closed"}, "egress.mode"),
        ({"allow": ["https://example.com"]}, "not a host name"),
        ({"allow": ["*"]}, "not a host name"),
        ({"allow": ["example.com:8443"]}, "not a host name"),
        ({"ports": [80]}, "unknown keys"),
    ])
    def test_bad_values_are_refused(self, value, message):
        with pytest.raises(ValueError, match=message):
            Config._from_dict({"egress": value})

    def test_the_cli_mode_keeps_the_file_hosts(self, tmp_path):
        path = tmp_path / "c.yaml"
        path.write_text("egress:\n  allow: [example.com]\n")
        config = Config.load(path, cli_overrides={"egress": "allowlist"})
        assert config.egress.allowlist and config.egress.allow == ["example.com"]


class TestAllowlist:
    def test_session_policy_groups(self):
        policy = egress.session_policy(Config())
        assert "*.amazonaws.com" in policy["allow"] and "api.anthropic.com" in policy["allow"]
        assert "pypi.org" in policy["allow"] and "*.compute.amazonaws.com" in policy["deny"]
        assert policy["allow_private"] == [] and policy["ports"] == [443]

    def test_bedrock_needs_no_anthropic_host_and_packages_can_go(self):
        config = Config._from_dict({"auth": {"mode": "bedrock", "profile": "ai"}, "egress": {"packages": False}})
        policy = egress.session_policy(config)
        assert "api.anthropic.com" not in policy["allow"] and "pypi.org" not in policy["allow"]

    def test_user_hosts_and_git_hosts_may_be_private(self, tmp_path):
        config = Config(egress=EgressConfig(allow=["registry.corp.example"]),
                        git=GitConfig(credentials=[GitCredential("git.corp.example:8443", tmp_path / "t")]))
        policy = egress.session_policy(config)
        assert policy["allow_private"] == ["registry.corp.example", "git.corp.example"]
        assert "git.corp.example" in policy["allow"]

    def test_analysis_policy_is_the_model_only(self):
        assert egress.analysis_policy(Config()) is None
        assert egress.analysis_policy(Config(egress=EgressConfig(analysis=True)))["allow"] == list(egress.CLAUDE_HOSTS)


class TestPolicyCheck:
    policy = proxy.Policy(["*.amazonaws.com", "pypi.org"], deny=tuple(egress.AWS_DENY), ports=(443,))

    @pytest.mark.parametrize("host", ["sts.amazonaws.com", "s3.eu-west-1.amazonaws.com", "pypi.org"])
    def test_allowed(self, host):
        assert self.policy.check(host, 443) is None

    @pytest.mark.parametrize("host, port, reason", [
        ("example.com", 443, "allowlist"),
        ("evilamazonaws.com", 443, "allowlist"),
        ("amazonaws.com.evil.io", 443, "allowlist"),
        ("ec2-1-2-3-4.compute-1.amazonaws.com", 443, "deny list"),
        ("abc.execute-api.eu-west-1.amazonaws.com", 443, "deny list"),
        ("sts.amazonaws.com", 22, "port"),
        ("1.2.3.4", 443, "IP address"),
        ("bad host", 443, "valid host"),
    ])
    def test_refused(self, host, port, reason):
        assert reason in self.policy.check(host, port)

    @pytest.mark.parametrize("address, public", [
        ("8.8.8.8", True), ("10.0.0.1", False), ("169.254.169.254", False), ("127.0.0.1", False),
        ("::ffff:10.0.0.1", False), ("100.64.0.1", False), ("2606:4700::1", True),
    ])
    def test_routable(self, address, public):
        assert proxy.routable(address) is public

    @pytest.mark.parametrize("target, parsed", [("a.b:443", ("a.b", 443)), ("[::1]:8443", ("::1", 8443)),
                                                ("Host.Example.:443", ("host.example", 443))])
    def test_split_target(self, target, parsed):
        assert proxy.split_target(target) == parsed

    @pytest.mark.parametrize("target", ["a.b", "a.b:0", "a.b:http", "[::1]"])
    def test_split_target_refuses(self, target):
        with pytest.raises(ValueError):
            proxy.split_target(target)


class TestProxy:
    """The proxy on 127.0.0.1 in front of a local echo server."""

    def run(self, policy, request: bytes, log_path, then: bytes = b""):
        async def scenario():
            async def echo(reader, writer):
                data = await reader.read(100)
                writer.write(b"echo:" + data)
                await writer.drain()
                writer.close()

            upstream = await asyncio.start_server(echo, "127.0.0.1", 0)
            port = upstream.sockets[0].getsockname()[1]
            policy.ports = (port,)
            server = await proxy.start(policy, proxy.Log(str(log_path)), "127.0.0.1", 0)
            reader, writer = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
            writer.write(request.replace(b"PORT", str(port).encode()))
            await writer.drain()
            head = await reader.readuntil(b"\r\n\r\n")
            body = b""
            if then and head.startswith(b"HTTP/1.1 200"):
                writer.write(then)
                await writer.drain()
            body = await asyncio.wait_for(reader.read(1000), 5)
            writer.close()
            server.close()
            upstream.close()
            return head, body

        return asyncio.run(scenario())

    def log(self, path):
        return [json.loads(line) for line in path.read_text().splitlines()]

    def test_tunnel_to_an_allowed_host(self, tmp_path):
        policy = proxy.Policy(["localhost"], allow_private=("localhost",))
        head, body = self.run(policy, b"CONNECT localhost:PORT HTTP/1.1\r\nHost: x\r\n\r\n", tmp_path / "l", b"hi")
        assert head.startswith(b"HTTP/1.1 200") and body == b"echo:hi"
        [entry] = self.log(tmp_path / "l")
        assert entry["decision"] == "allowed" and entry["host"] == "localhost" and entry["sent"] == 2

    def test_a_host_not_on_the_list_gets_403_and_is_logged(self, tmp_path):
        head, body = self.run(proxy.Policy(["pypi.org"]), b"CONNECT example.com:PORT HTTP/1.1\r\n\r\n", tmp_path / "l")
        assert head.startswith(b"HTTP/1.1 403") and b"not on this session's allowlist" in body
        assert self.log(tmp_path / "l")[0] | {"decision": "denied", "host": "example.com"} == self.log(tmp_path / "l")[0]

    def test_an_allowed_name_that_resolves_to_a_private_address_is_refused(self, tmp_path):
        head, body = self.run(proxy.Policy(["localhost"]), b"CONNECT localhost:PORT HTTP/1.1\r\n\r\n", tmp_path / "l")
        assert head.startswith(b"HTTP/1.1 403") and b"private or local" in body

    def test_plain_http_is_refused(self, tmp_path):
        head, body = self.run(proxy.Policy(["localhost"]), b"GET http://localhost/ HTTP/1.1\r\n\r\n", tmp_path / "l")
        assert head.startswith(b"HTTP/1.1 403") and b"only HTTPS" in body


class TestDockerAndSession:
    def test_ensure_network_recreates_one_of_the_other_kind(self, fake_docker):
        assert ensure_network("cactus-x")
        assert ensure_network("cactus-x", internal=True)
        assert "cactus-x" in fake_docker.internal
        assert ["network", "rm", "cactus-x"] in fake_docker.calls

    def test_start_proxy(self, fake_docker, tmp_path):
        fake_docker.networks.add("cactus-abc")
        setup = egress.start_proxy("abc", "cactus-abc", egress.session_policy(Config()), tmp_path / "egress")
        run = next(c for c in fake_docker.calls if c[0] == "run")
        assert {"--read-only", "--cap-drop", "ALL", "no-new-privileges:true"} <= set(run)
        assert run[run.index("--network") + 1] == "cactus-abc"
        assert ["network", "connect", "cactus-egress-abc-out", "cactus-egress-abc"] in fake_docker.calls
        assert setup.env()["HTTPS_PROXY"] == "http://cactus-egress-abc:3128"
        assert json.loads((tmp_path / "egress" / "config" / "egress.json").read_text())["ports"] == [443]
        egress.stop_proxy("abc")
        assert ["rm", "-f", "cactus-egress-abc"] in fake_docker.calls

    def test_devcontainer_env(self, tmp_path):
        env = egress.EgressSetup("cactus-egress-x", [], tmp_path).env()
        config = generate_devcontainer_json(tmp_path, "x", "cactus-0", "cactus-x", proxy_env=env)
        assert config["containerEnv"]["https_proxy"] == "http://cactus-egress-x:3128"
        assert config["containerEnv"]["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
        assert "HTTPS_PROXY" not in generate_devcontainer_json(tmp_path, "x", "cactus-0")["containerEnv"]


class TestLog:
    def test_read_and_summarize_treat_the_log_as_untrusted(self, tmp_path):
        path = tmp_path / "egress.jsonl"
        path.write_text("\n".join([
            json.dumps({"time": "2026-01-01T00:00:00+00:00", "decision": "denied", "host": "evil.io\x1b[2J", "port": 443,
                        "reason": "not on this session's allowlist"}),
            "not json",
            json.dumps({"time": "2026-01-01T00:01:00+00:00", "decision": "denied", "host": "evil.io\x1b[2J", "port": 443}),
            json.dumps({"time": "2026-01-01T00:02:00+00:00", "decision": "allowed", "host": "pypi.org", "port": "x"}),
        ]) + "\n")
        entries = egress.read_log(path)
        assert len(entries) == 3 and entries[0]["host"] == "evil.io?[2J" and entries[2]["port"] == 0
        summary = egress.summarize(entries)
        assert summary["denied"] == [{"host": "evil.io?[2J", "count": 2, "reason": "not on this session's allowlist"}]
        assert summary["reached"] == [{"host": "pypi.org", "count": 1}]
        assert len(egress.read_log(path, since="2026-01-01T00:01:00+00:00")) == 2
