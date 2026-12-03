"""Egress control: the allowlist, the proxy itself (real sockets, no Docker) and the session wiring."""

import asyncio
import importlib.util
import json
import os
import subprocess

import pytest

from cactus import egress
from cactus.config import AuthConfig, Config, EgressConfig, GitConfig, GitCredential
from cactus.devcontainer import ensure_network, generate_devcontainer_json

spec = importlib.util.spec_from_file_location("cactus_egress_proxy", egress.PROXY_DIR / "proxy.py")
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)


class TestConfig:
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
        ({"upstream": "proxy.corp.example:8080"}, "egress.upstream"),
        ({"upstream": "https://proxy.corp.example:8080"}, "egress.upstream"),
        ({"upstream": "http://jane:secret@proxy.corp.example:8080"}, "no user name or password"),  # refused on purpose  # pragma: allowlist secret
        ({"upstream": "http://proxy.corp.example"}, "egress.upstream"),
        ({"upstream": "http://proxy.corp.example:99999"}, "egress.upstream"),
        ({"upstream_credentials": "~/.cactus/proxy"}, "needs egress.upstream"),
        ({"upstream": "http://proxy.corp.example:8080", "upstream_credentials": ""}, "USER:PASSWORD"),
    ])
    def test_bad_values_are_refused(self, value, message):
        with pytest.raises(ValueError, match=message):
            Config._from_dict({"egress": value})

    def test_upstream(self):
        e = Config._from_dict({"egress": {"mode": "allowlist", "upstream": "http://Proxy.Corp.example:8080/"}}).egress
        assert e.upstream == "http://proxy.corp.example:8080"
        assert Config._from_dict({"egress": {"upstream": "http://[fd00::1]:3128"}}).egress.upstream == "http://[fd00::1]:3128"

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
        assert policy["allow_private"] == [] and policy["ports"] == [443] and policy["upstream"] is None

    def test_both_proxies_go_through_the_networks_own_proxy(self):
        config = Config(egress=EgressConfig(analysis=True, upstream="http://proxy.corp.example:8080"))
        assert egress.session_policy(config)["upstream"] == "proxy.corp.example:8080"
        assert egress.analysis_policy(config)["upstream"] == "proxy.corp.example:8080"
        assert "upstream_credentials" not in egress.session_policy(config)

    def test_both_proxies_get_the_upstream_sign_in(self, tmp_path):
        config = Config._from_dict({"egress": {"analysis": True, "upstream": "http://proxy.corp.example:8080",
                                               "upstream_credentials": str(tmp_path / "proxy")}})
        assert config.egress.upstream_credentials == tmp_path / "proxy"
        assert egress.session_policy(config)["upstream_credentials"] == str(tmp_path / "proxy")
        assert egress.analysis_policy(config)["upstream_credentials"] == str(tmp_path / "proxy")

    @pytest.mark.parametrize("text, mode, message", [
        ("jane:s3cret pass\n", 0o600, None),
        ("jane:s3cret", 0o644, "readable by others"),
        ("jane", 0o600, "USER:PASSWORD"),
        (":s3cret", 0o600, "USER:PASSWORD"),
        ("jane:\ts3cret", 0o600, "USER:PASSWORD"),
        ("jane:a\nb:c", 0o600, "USER:PASSWORD"),
    ])
    def test_the_credentials_file(self, tmp_path, text, mode, message):
        path = tmp_path / "proxy"
        path.write_text(text)
        path.chmod(mode)
        if message is None:
            assert egress.upstream_auth(path) == "jane:s3cret pass"
        else:
            with pytest.raises(egress.EgressError, match=message):
                egress.upstream_auth(path)

    def test_a_symlinked_or_missing_credentials_file_is_refused(self, tmp_path):
        real = tmp_path / "real"
        real.write_text("jane:s3cret")
        real.chmod(0o600)
        (tmp_path / "link").symlink_to(real)
        with pytest.raises(egress.EgressError, match="not a regular file"):
            egress.upstream_auth(tmp_path / "link")
        with pytest.raises(egress.EgressError, match="cannot be read"):
            egress.upstream_auth(tmp_path / "missing")

    def test_bedrock_needs_no_anthropic_host_and_packages_can_go(self):
        config = Config._from_dict({"auth": {"mode": "bedrock", "agent_profile": "claude"}, "analysis": {"profile": "ai"},
                                     "egress": {"packages": False}})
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

    def test_a_sandbox_with_aws_credentials_is_always_confined(self):
        # auth: bedrock puts the agent profile's credentials in the sandbox: Bedrock only, even with egress.analysis off.
        config = Config(auth=AuthConfig(mode="bedrock", agent_profile="agent-bedrock", region="eu-west-1"))
        assert egress.analysis_policy(config)["allow"] == [
            "bedrock-runtime.eu-west-1.amazonaws.com", "bedrock.eu-west-1.amazonaws.com"]


class TestPolicyCheck:
    policy = proxy.Policy(["*.amazonaws.com", "pypi.org"], deny=tuple(egress.AWS_DENY), ports=(443,))

    @pytest.mark.parametrize("host", ["sts.amazonaws.com", "s3.eu-west-1.amazonaws.com", "pypi.org",
                                      "elasticloadbalancing.eu-west-1.amazonaws.com", "es.eu-west-1.amazonaws.com"])
    def test_allowed(self, host):
        assert self.policy.check(host, 443) is None

    @pytest.mark.parametrize("host, port, reason", [
        ("example.com", 443, "allowlist"),
        ("evilamazonaws.com", 443, "allowlist"),
        ("amazonaws.com.evil.io", 443, "allowlist"),
        ("ec2-1-2-3-4.compute-1.amazonaws.com", 443, "deny list"),
        ("abc.execute-api.eu-west-1.amazonaws.com", 443, "deny list"),
        ("my-alb-123.eu-west-1.elb.amazonaws.com", 443, "deny list"),
        ("my-nlb-0123456789abcdef.elb.eu-west-1.amazonaws.com", 443, "deny list"),  # network and gateway ones
        ("search-logs-abc123.eu-west-1.es.amazonaws.com", 443, "deny list"),  # an OpenSearch domain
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


class TestKnownBypasses:
    """
    The ways an agent in the container could try to reach an address of its own.
    The proxy decides on the CONNECT target alone, resolves it itself, and
    connects to the address it checked.
    """

    policy = proxy.Policy(["*.amazonaws.com", "pypi.org"], deny=tuple(egress.AWS_DENY), ports=(443,))

    @pytest.mark.parametrize("target", [
        "1.2.3.4:443", "[::1]:443", "0177.0.0.1:443", "2130706433:443",   # an address, in every spelling
        "ec2-1-2-3-4.COMPUTE-1.amazonaws.com:443",   # a name anyone can own under an allowed domain
        "sts.amazonaws.com.attacker.net:443",        # the allowed name as a prefix of another domain
        "sts.amazonaws.com\r\nX: y:443",             # a second request line smuggled into the target
        "sts.amazonaws.com:22",                      # another port on an allowed name
    ])
    def test_a_target_that_is_not_an_allowed_name_and_port_is_refused(self, target):
        host, port = proxy.split_target(target)
        assert self.policy.check(host, port) is not None

    def test_case_and_a_trailing_dot_are_normalised_before_the_check(self):
        assert proxy.split_target("STS.AMAZONAWS.COM.:443") == ("sts.amazonaws.com", 443)
        assert self.policy.check(*proxy.split_target("STS.AMAZONAWS.COM.:443")) is None
        assert "deny list" in self.policy.check(*proxy.split_target("EC2-1-2.COMPUTE-1.AMAZONAWS.COM.:443"))

    def test_the_host_header_and_the_tls_inside_the_tunnel_decide_nothing(self, tmp_path):
        """Only the CONNECT target is checked; a Host header claiming otherwise changes nothing."""
        head, body = TestProxy().run(proxy.Policy(["pypi.org"]),
                                     b"CONNECT example.com:PORT HTTP/1.1\r\nHost: pypi.org\r\n\r\n", tmp_path / "l")
        assert head.startswith(b"HTTP/1.1 403") and b"not on this session's allowlist" in body

    def test_a_name_that_resolves_to_an_address_of_the_host_or_the_metadata_service_is_refused(self):
        """The container's own /etc/hosts is not consulted: the proxy resolves, then checks the address."""
        for address in ("127.0.0.1", "169.254.169.254", "10.0.0.5", "::ffff:127.0.0.1", "192.168.1.1"):
            assert proxy.routable(address) is False
        assert self.policy.may_be_private("sts.amazonaws.com") is False  # only what the user listed may be private

    def test_an_allowed_name_may_be_private_only_when_the_user_listed_it(self, tmp_path):
        """A registry on the company network: `egress.allow` entries, and only those."""
        config = Config._from_dict({"egress": {"mode": "allowlist", "allow": ["registry.internal"]}})
        policy = egress.session_policy(config)
        assert policy["allow_private"] == ["registry.internal"]
        assert "sts.amazonaws.com" not in policy["allow_private"]

    def test_a_built_in_host_can_be_taken_back_with_deny(self):
        config = Config._from_dict({"egress": {"mode": "allowlist", "deny": ["marketplace.visualstudio.com"]}})
        policy = proxy.Policy(**{k: tuple(v) for k, v in egress.session_policy(config).items() if k not in ("ports", "upstream")})
        assert "deny list" in policy.check("marketplace.visualstudio.com", 443)
        assert policy.check("sts.amazonaws.com", 443) is None


    def test_undeny_lifts_a_built_in_deny_entry_only(self):
        config = Config._from_dict({"egress": {"mode": "allowlist", "undeny": ["*.execute-api.*.amazonaws.com"],
                                               "deny": ["bad.example.com"]}})
        policy = egress.session_policy(config)
        assert "*.execute-api.*.amazonaws.com" not in policy["deny"]
        assert "*.elb.amazonaws.com" in policy["deny"] and "bad.example.com" in policy["deny"]
        checked = proxy.Policy(**{k: tuple(v) for k, v in policy.items() if k not in ("ports", "upstream")})
        assert checked.check("abc123.execute-api.eu-west-1.amazonaws.com", 443) is None
        with pytest.raises(ValueError, match="entries of the built-in deny list"):
            Config._from_dict({"egress": {"mode": "allowlist", "undeny": ["bad.example.com"]}})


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
        [entry] = self.log(tmp_path / "l")
        assert (entry["decision"], entry["host"], entry["reason"]) == ("denied", "example.com",
                                                                        "not on this session's allowlist")

    def test_an_allowed_name_that_resolves_to_a_private_address_is_refused(self, tmp_path):
        head, body = self.run(proxy.Policy(["localhost"]), b"CONNECT localhost:PORT HTTP/1.1\r\n\r\n", tmp_path / "l")
        assert head.startswith(b"HTTP/1.1 403") and b"private or local" in body

    def test_the_allowlist_file_is_read_again_when_it_changes(self, tmp_path):
        path = tmp_path / "egress.json"
        path.write_text(json.dumps({"allow": ["pypi.org"]}))
        source = proxy.PolicyFile(str(path))
        assert source.current().check("example.com", 443) == "not on this session's allowlist"
        os.replace(_write(tmp_path / "new", {"allow": ["pypi.org", "example.com"]}), path)  # as atomic_write does
        assert source.current().check("example.com", 443) is None
        path.write_text("{not json")  # a broken file keeps the last good allowlist
        assert source.current().check("example.com", 443) is None

    def test_a_host_allowed_mid_session_is_written_for_the_proxy(self, tmp_path):
        setup = egress.EgressSetup(name="p", allow=["pypi.org"], log_file=tmp_path / "log",
                                   config_file=tmp_path / "egress.json", policy={"allow": ["pypi.org"], "deny": []})
        assert egress.allow_hosts(setup, ["example.com", "pypi.org"]) == ["example.com"]
        assert json.loads(setup.config_file.read_text())["allow"] == ["pypi.org", "example.com"]
        assert setup.allow == ["pypi.org", "example.com"]
        saved = tmp_path / "ws" / "egress-allow.json"
        egress.save_hosts(saved, ["example.com"])
        egress.save_hosts(saved, ["example.com", "*.example.org"])
        assert egress.saved_hosts(saved) == ["example.com", "*.example.org"]

    def test_plain_http_is_refused(self, tmp_path):
        head, body = self.run(proxy.Policy(["localhost"]), b"GET http://localhost/ HTTP/1.1\r\n\r\n", tmp_path / "l")
        assert head.startswith(b"HTTP/1.1 403") and b"only HTTPS" in body

    def through_upstream(self, allow, request: bytes, log_path, answer: bytes = b"HTTP/1.1 200 OK\r\n\r\n",
                         auth=None):
        """The proxy in front of a fake company proxy, which answers `answer` and then echoes; (head, body, its requests)."""
        seen = []

        async def scenario():
            async def company_proxy(reader, writer):
                seen.append(await reader.readuntil(b"\r\n\r\n"))
                writer.write(answer)
                await writer.drain()
                if answer.startswith(b"HTTP/1.1 200"):
                    writer.write(b"echo:" + await reader.read(100))
                    await writer.drain()
                writer.close()

            upstream = await asyncio.start_server(company_proxy, "127.0.0.1", 0)
            policy = proxy.Policy(allow, upstream=f"127.0.0.1:{upstream.sockets[0].getsockname()[1]}")
            server = await proxy.start(policy, proxy.Log(str(log_path)), "127.0.0.1", 0, upstream_auth=auth)
            reader, writer = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
            writer.write(request)
            await writer.drain()
            head = await reader.readuntil(b"\r\n\r\n")
            if head.startswith(b"HTTP/1.1 200"):
                writer.write(b"hi")
                await writer.drain()
            body = await asyncio.wait_for(reader.read(1000), 5)
            writer.close()
            server.close()
            upstream.close()
            return head, body

        return (*asyncio.run(scenario()), seen)

    def test_through_the_networks_own_proxy_by_name(self, tmp_path):
        # The name resolves nowhere here: the company's proxy resolves it, as on a network with no outside DNS.
        head, body, seen = self.through_upstream(["registry.corp.invalid"],
                                                 b"CONNECT registry.corp.invalid:443 HTTP/1.1\r\n\r\n", tmp_path / "l")
        assert head.startswith(b"HTTP/1.1 200") and body == b"echo:hi"
        assert seen == [b"CONNECT registry.corp.invalid:443 HTTP/1.1\r\nHost: registry.corp.invalid:443\r\n\r\n"]
        [entry] = self.log(tmp_path / "l")
        assert entry["decision"] == "allowed" and entry["address"].startswith("via 127.0.0.1:")

    def test_the_sign_in_goes_to_the_networks_proxy_only(self, tmp_path):
        head, body, seen = self.through_upstream(["pypi.org"], b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\n",
                                                 tmp_path / "l", auth="jane:s3cret")
        assert head == b"HTTP/1.1 200 Connection established\r\n\r\n" and body == b"echo:hi"
        assert seen == [b"CONNECT pypi.org:443 HTTP/1.1\r\nHost: pypi.org:443\r\n"
                        b"Proxy-Authorization: Basic amFuZTpzM2NyZXQ=\r\n\r\n"]
        assert "s3cret" not in (tmp_path / "l").read_text() and "amFuZT" not in (tmp_path / "l").read_text()

    def test_the_allowlist_still_comes_first(self, tmp_path):
        head, body, seen = self.through_upstream(["pypi.org"], b"CONNECT example.com:443 HTTP/1.1\r\n\r\n", tmp_path / "l")
        assert head.startswith(b"HTTP/1.1 403") and seen == []  # never asked

    def test_a_refusal_of_the_networks_proxy_is_a_502_with_its_answer(self, tmp_path):
        head, body, _ = self.through_upstream(["pypi.org"], b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\n", tmp_path / "l",
                                              answer=b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n")
        assert head.startswith(b"HTTP/1.1 502")
        [entry] = self.log(tmp_path / "l")
        assert entry["decision"] == "failed" and "407 Proxy Authentication Required" in entry["reason"]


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
        assert "--add-host" not in run

    def test_an_upstream_on_this_machine_is_reachable_by_name(self, fake_docker, tmp_path):
        fake_docker.networks.add("cactus-abc")
        config = Config(egress=EgressConfig(upstream="http://host.docker.internal:3128"))
        egress.start_proxy("abc", "cactus-abc", egress.session_policy(config), tmp_path / "egress")
        run = next(c for c in fake_docker.calls if c[0] == "run")
        assert run[run.index("--add-host") + 1] == "host.docker.internal:host-gateway"

    def test_the_upstream_sign_in_reaches_the_proxy_through_dockers_environment_only(self, fake_docker, tmp_path,
                                                                                    monkeypatch):
        fake_docker.networks.add("cactus-abc")
        secret = tmp_path / "proxy-credentials"
        secret.write_text("jane:s3cret\n")
        secret.chmod(0o600)
        config = Config._from_dict({"egress": {"upstream": "http://proxy.corp.example:8080",
                                               "upstream_credentials": str(secret)}})
        envs = []
        real = egress.devcontainer._docker
        monkeypatch.setattr(egress.devcontainer, "_docker", lambda *a, **k: envs.append(k.get("env")) or real(*a, **k))
        setup = egress.start_proxy("abc", "cactus-abc", egress.session_policy(config), tmp_path / "egress")
        run = next(c for c in fake_docker.calls if c[0] == "run")
        assert run[run.index("-e") + 1] == egress.UPSTREAM_AUTH_ENV and "s3cret" not in " ".join(run)
        assert {egress.UPSTREAM_AUTH_ENV: "jane:s3cret"} in envs
        written = (tmp_path / "egress" / "config" / "egress.json").read_text()
        assert "s3cret" not in written and "upstream_credentials" not in written
        assert "upstream_credentials" not in setup.policy
        egress.allow_hosts(setup, ["example.com"])
        assert "upstream_credentials" not in (tmp_path / "egress" / "config" / "egress.json").read_text()

    def test_an_unusable_credentials_file_stops_the_start(self, fake_docker, tmp_path):
        fake_docker.networks.add("cactus-abc")
        config = Config._from_dict({"egress": {"upstream": "http://proxy.corp.example:8080",
                                               "upstream_credentials": str(tmp_path / "missing")}})
        with pytest.raises(egress.EgressError, match="upstream_credentials"):
            egress.start_proxy("abc", "cactus-abc", egress.session_policy(config), tmp_path / "egress")
        assert not any(c[0] == "run" for c in fake_docker.calls)

    def test_an_engine_without_cgroup_limits_runs_the_proxy_without_them(self, fake_docker, tmp_path, monkeypatch,
                                                                          capsys):
        """A Podman machine without systemd: crun refuses --memory; the proxy starts again, unlimited, with a warning."""
        from cactus import host

        monkeypatch.setitem(host._limits, "enabled", True)
        fake_docker.networks.add("cactus-abc")
        real = egress.devcontainer._docker

        def refuse_limits(*args, **kwargs):
            if args[0] == "run" and "--memory" in args:
                fake_docker.calls.append(list(args))
                return subprocess.CompletedProcess(args, 125, "", "Error response from daemon: crun: open `memory.max` "
                                                                  "for writing: No such file or directory")
            return real(*args, **kwargs)

        monkeypatch.setattr(egress.devcontainer, "_docker", refuse_limits)
        egress.start_proxy("abc", "cactus-abc", egress.session_policy(Config()), tmp_path / "egress")
        runs = [c for c in fake_docker.calls if c[0] == "run"]
        assert len(runs) == 2 and "--memory" in runs[0]
        assert not {"--memory", "--pids-limit", "--cpus"} & set(runs[1])
        assert "cannot limit the memory" in capsys.readouterr().out
        assert host.resource_limits(1, "1m", 1) == []  # for the rest of the process, without asking again
        # Any other failure is not taken for that.
        monkeypatch.setitem(host._limits, "enabled", True)
        assert not host.limits_refused("docker: Error response from daemon: no such image")

    def test_devcontainer_env(self, tmp_path):
        env = egress.EgressSetup("cactus-egress-x", [], tmp_path).env()
        config = generate_devcontainer_json(tmp_path, "x", "cactus-0", "cactus-x", proxy_env=env)
        assert config["containerEnv"]["https_proxy"] == "http://cactus-egress-x:3128"
        assert config["containerEnv"]["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
        open_session = generate_devcontainer_json(tmp_path, "x", "cactus-0")
        assert "HTTPS_PROXY" not in open_session["containerEnv"]
        # No DNS out of the internal network, whatever the engine's version (CVE-2024-29018).
        assert "--dns=192.0.2.1" in config["runArgs"]
        assert not any(a.startswith("--dns") for a in open_session["runArgs"])

    def test_every_preinstalled_tool_is_pointed_at_the_proxy(self, tmp_path):
        """Nobody should have to configure a tool: the CLI, git, curl, pip and npm all read one of these."""
        env = egress.EgressSetup("cactus-egress-x", [], tmp_path).env()
        url = "http://cactus-egress-x:3128"
        for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy",   # AWS CLI and SDKs, terraform, libcurl
                    "NPM_CONFIG_PROXY", "NPM_CONFIG_HTTPS_PROXY", "PIP_PROXY"):  # and their own settings
            assert env[key] == url, key
        assert env["NO_PROXY"] == env["no_proxy"] == env["NPM_CONFIG_NOPROXY"] == "localhost,127.0.0.1,::1"

    def test_the_agent_is_told_the_tools_are_already_configured(self):
        from cactus.context import container_lines

        text = "\n".join(container_lines({}, ["pypi.org"]))
        assert "already uses that proxy" in text and "pip.conf" in text
        assert "already uses that proxy" not in "\n".join(container_lines({}, None))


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


class TestAgentAndEditorHosts:
    def test_the_allowlist_follows_the_agent_and_the_editor(self):
        policy = egress.session_policy(Config(agents=["codex"], ide="kiro"))
        assert "chatgpt.com" in policy["allow"] and "api.anthropic.com" not in policy["allow"]
        assert "prod.download.desktop.kiro.dev" in policy["allow"] and "open-vsx.org" in policy["allow"]
        assert "marketplace.visualstudio.com" not in policy["allow"]
        cursor = egress.session_policy(Config(ide="cursor"))["allow"]
        assert "marketplace.cursorapi.com" in cursor and "api.anthropic.com" in cursor

    def test_bedrock_needs_no_sign_in_hosts(self):
        from cactus.config import AuthConfig
        policy = egress.session_policy(Config(agents=["codex"], auth=AuthConfig(mode="bedrock", agent_profile="m")))
        assert "chatgpt.com" not in policy["allow"] and "*.api.aws" in policy["allow"]  # the Mantle endpoint


class TestAwsSignIn:
    """Where a sign-in in the container would become credentials the host did not issue."""

    # The endpoints botocore resolves for them (signin, sso-oidc, sso), and the OAuth server of the AWS MCP Server.
    SIGN_IN = ("signin.eu-west-1.amazonaws.com", "signin.eu-west-1.api.aws", "signin-fips.us-east-1.amazonaws.com",
               "us-west-2.oauth.signin.aws", "portal.sso.eu-west-1.amazonaws.com", "portal.sso.eu-west-1.api.aws",
               "oidc.eu-west-1.amazonaws.com", "signin.aws.amazon.com", "eu-west-1.signin.aws.amazon.com",
               "d-1234567890.awsapps.com", "portal.aws.amazon.com")

    def test_the_proxy_refuses_them_although_the_aws_families_are_allowed(self):
        policy = egress.session_policy(Config(egress=EgressConfig(mode="allowlist")))
        checked = proxy.Policy(policy["allow"], deny=tuple(policy["deny"]), ports=(443,))
        for host in self.SIGN_IN:
            assert "deny list" in checked.check(host, 443), host  # a network request for them is returned too
        # The APIs the session works with stay reachable, the AWS MCP Server's included.
        for host in ("sts.eu-west-1.amazonaws.com", "aws-mcp.us-east-1.api.aws", "bedrock-mantle.eu-west-1.api.aws"):
            assert checked.check(host, 443) is None, host

    def test_kiros_own_sign_in_is_never_denied(self):
        policy = egress.session_policy(Config(egress=EgressConfig(mode="allowlist"), ide="kiro"))
        assert "oidc.*.amazonaws.com" not in policy["deny"] and "portal.sso.*.amazonaws.com" in policy["deny"]

    def test_an_open_network_blocks_the_regional_names_by_default(self):
        names = egress.signin_blocklist(Config())
        for host in ("eu-west-1.signin.aws.amazon.com", "signin.eu-west-1.amazonaws.com", "signin.eu-south-1.api.aws",
                     "us-east-1.oauth.signin.aws", "portal.sso.eu-west-1.amazonaws.com",
                     "portal.sso.ap-southeast-2.api.aws"):
            assert host in names
        assert len(names) == len(set(names)) and len(names) >= 6 * 30
        assert egress.signin_blocklist(Config(egress=EgressConfig(mode="allowlist"))) == []  # the proxy's job then

    def test_undeny_lifts_them_in_both_modes(self):
        config = Config(egress=EgressConfig(undeny=["portal.sso.*.amazonaws.com"]))
        names = egress.signin_blocklist(config)
        assert "portal.sso.eu-west-1.amazonaws.com" not in names and "signin.eu-west-1.amazonaws.com" in names
        assert "portal.sso.*.amazonaws.com" not in egress.session_policy(config)["deny"]
        assert Config._from_dict({"egress": {"undeny": ["*.signin.aws"]}}).egress.undeny == ["*.signin.aws"]

    def test_the_container_resolves_them_to_nowhere(self, tmp_path):
        config = generate_devcontainer_json(tmp_path, "abc", "s1", blocked_hosts=["signin.eu-west-1.amazonaws.com"])
        assert "--add-host=signin.eu-west-1.amazonaws.com:0.0.0.0" in config["runArgs"]
        assert not [a for a in generate_devcontainer_json(tmp_path, "abc", "s1")["runArgs"] if "add-host" in a]


def _write(path, data):
    path.write_text(json.dumps(data))
    return path
