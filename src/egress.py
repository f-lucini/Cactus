"""
Egress control (Low priority L3): what a session can reach on the network.

With `egress: allowlist` the work container is attached to an internal Docker
network (`--internal`: no route out, no port published anywhere) and gets
HTTPS_PROXY pointing at a proxy container on that network. The proxy
(egress-proxy/proxy.py, standard library only) is the one container attached
to an outbound network too, and lets through only CONNECT to host names on the
session's allowlist. So the limit does not depend on the agent honouring
HTTPS_PROXY: a tool that ignores it simply has no route.

Why this shape, over the alternatives:
- iptables in the work container needs NET_ADMIN and root at start, which the
  container deliberately does not have (cap-drop, no-new-privileges);
- iptables on the host is root-only and does not exist the same way on Docker
  Desktop (macOS) as on Linux/WSL;
- a proxy in a container is plain Docker on every platform, adds no host
  listener, and can say *why* a connection was refused, in the session log.

The allowlist is built here on the host: AWS endpoints (minus the host-name
families anyone can own under amazonaws.com), the agent's sign-in and API for
the sign-in mode (agents.py), the editor's server and extension hosts
(launcher.py), optionally package registries,
the hosts of `git.credentials`, and the user's `egress.allow`. `egress.deny`
takes entries back, built-in ones included, and `egress.packages: false` drops
that group; `egress.undeny` lifts a built-in deny entry the user needs (their
own API Gateway). Only the user's own entries may resolve to private addresses (a
registry on the company network); built-in names must resolve to public ones.

What it does not do: inspect TLS. An allowed service is still a way out -
anyone can own an S3 bucket - so the allowlist narrows where data can go, it
does not make exfiltration impossible. Pair it with a data perimeter in the
session policy (aws:ResourceAccount; docs/session-policies.md has one) when
that matters.

`egress.analysis` puts the analysis sandbox behind a proxy of its own that
allows only the model's API.

`egress.upstream` is for networks that reach the internet only through a
proxy of their own (a company's): both proxies then open their tunnels
through it, with the name, and that proxy resolves it. The allowlist is still
checked here first; the check that a built-in name leads to a public address
becomes the upstream's, since a network with such a proxy often resolves no
outside name at all. A proxy that wants a Basic sign-in gets it from
`egress.upstream_credentials`, a file of the user's read at each proxy start
and handed to the proxy container's environment only: never written to the
session directory (whose allowlist file outlives the session) and never seen
by the work container, which reaches the proxy only as a client.

The work container's own DNS leads nowhere (devcontainer.NO_DNS): a query is
a way out too, and only names the proxy lets through are ever resolved.
"""

import fnmatch
import hashlib
import json
import os
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence

from . import devcontainer
from .agents import CLAUDE_CODE, CODEX
from .config import AWS_DENY, Config, restrict
from .launcher import VSCODE
from .credentials import atomic_write
from .host import limits_refused, resource_limits

PROXY_DIR = Path(__file__).resolve().parent / "egress-proxy"
PROXY_IMAGE = "cactus-egress-proxy"
PROXY_PORT = 3128
PROXY_LABEL = "cactus.egress-proxy-sha256"
# The directory, not the file: the host replaces the file (atomically) when the
# user allows a host mid-session, and a file bind mount would keep the old one.
CONFIG_DIR_MOUNT = "/etc/cactus-egress"
CONFIG_MOUNT = f"{CONFIG_DIR_MOUNT}/egress.json"
LOG_MOUNT = "/var/log/cactus-egress"
CONFIG_FILE = "egress.json"
LOG_FILE = "egress.jsonl"

# AWS service endpoints, including the dual-stack ones.
AWS_HOSTS = ("*.amazonaws.com", "*.api.aws")
# The agent with its own sign-in (auth: login): each agent's record names its
# hosts (agents.py). On Bedrock the model is an AWS endpoint (Claude on
# bedrock-runtime, Codex on bedrock-mantle under *.api.aws) and none is needed.
# The analysis sandbox runs Claude, or Codex with `analysis.engine: codex`.
CLAUDE_HOSTS = CLAUDE_CODE.login_hosts
# The editor's server and extensions, which it downloads inside the container
# (launcher.py): VS Code's here, for the Settings page.
EDITOR_HOSTS = VSCODE.hosts
# Package registries (egress.packages).
PACKAGE_HOSTS = (
    "pypi.org", "files.pythonhosted.org", "registry.npmjs.org", "registry.yarnpkg.com",
    "registry.terraform.io", "releases.hashicorp.com",
)

# The name of the host machine for a container, as `egress.upstream` may use it.
HOST_GATEWAY_NAME = "host.docker.internal"
# The policy key that carries `egress.upstream_credentials` to start_proxy, which
# takes it out before the policy is written; and the proxy's variable for them.
CREDENTIALS_KEY = "upstream_credentials"
UPSTREAM_AUTH_ENV = "CACTUS_EGRESS_UPSTREAM_AUTH"
CREDENTIALS_MAX_BYTES = 4096

MAX_LOG_ENTRIES = 5000
MAX_FIELD = 253


class EgressError(Exception):
    """The proxy could not be set up; the session must not start without it."""


@dataclass
class EgressSetup:
    """A running proxy: what the container's environment and the session record need."""

    name: str
    allow: list[str]
    log_file: Path
    url: str = ""
    # The allowlist file the proxy reads (host side) and what it holds: hosts
    # the user approves mid-session are added to both (allow_hosts).
    config_file: Optional[Path] = None
    policy: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.url = self.url or f"http://{self.name}:{PROXY_PORT}"

    def env(self) -> dict[str, str]:
        """
        Proxy variables for the container, so every preinstalled tool goes
        through the proxy without anyone configuring it.

        Both spellings, because tools differ: the AWS CLI and the SDKs read the
        upper-case ones, libcurl (so git and curl) the lower-case ones,
        Terraform and Go tools either. npm and pip read the environment too,
        but their own variables are set as well, so a stray `.npmrc` or
        `pip.conf` in the workspace cannot point them somewhere else.
        """
        no_proxy = "localhost,127.0.0.1,::1"
        return {
            "HTTPS_PROXY": self.url, "https_proxy": self.url, "HTTP_PROXY": self.url, "http_proxy": self.url,
            "NO_PROXY": no_proxy, "no_proxy": no_proxy,
            "NPM_CONFIG_PROXY": self.url, "NPM_CONFIG_HTTPS_PROXY": self.url, "NPM_CONFIG_NOPROXY": no_proxy,
            "PIP_PROXY": self.url,
            # Claude Code's telemetry and error reporting, Terraform's version check:
            # not worth an allowlist entry.
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "CHECKPOINT_DISABLE": "1",
        }

    def to_dict(self) -> dict[str, Any]:
        return {"mode": "allowlist", "proxy": self.name, "allow": self.allow, "log": str(self.log_file)}


def session_policy(config: Config, approved: Sequence[str] = ()) -> dict[str, Any]:
    """
    The work container's allowlist, from the config, plus the hosts the user
    approved for this workspace in earlier sessions (`approved`, saved_hosts).
    """
    allow = list(AWS_HOSTS) + list(config.editor_record.hosts)
    if not config.auth.bedrock:
        for agent in config.agent_records:
            allow += agent.login_hosts
    if config.egress.packages:
        allow += PACKAGE_HOSTS
    git_hosts = [h.split(":", 1)[0] for h in config.git.hosts]
    user = list(dict.fromkeys(config.egress.allow + git_hosts))
    return {
        "allow": list(dict.fromkeys(allow + user + list(approved))),
        # The proxy checks the deny list first, so `egress.deny` takes back a
        # built-in entry as well as one of the user's own; `egress.undeny`
        # lifts a built-in deny entry, never one of the user's.
        "deny": list(dict.fromkeys(builtin_deny(config) + config.egress.deny)),
        # Only what the user named may resolve to a private address.
        "allow_private": user,
        "ports": [443],
        "upstream": upstream_target(config),
        **upstream_credentials(config),
    }


def builtin_deny(config: Config) -> list[str]:
    """
    The built-in deny list as this session applies it: without what `egress.undeny` lifts, and without an
    entry the editor or an agent names among its own hosts (Kiro refreshes its sign-in on oidc.<region>).
    """
    own = set(config.editor_record.hosts) | {h for agent in config.agent_records for h in agent.login_hosts}
    return [h for h in AWS_DENY if h not in config.egress.undeny and h not in own]


# The regional names of SIGNIN_DENY a client in the container calls to turn a sign-in into credentials:
# AWS Sign-In's API (`aws login`, `aws signup` and their refresh), the OAuth server of the AWS MCP Server and
# of enterprise-managed authorization, and IAM Identity Center's role credentials (`aws sso login`). The
# AWS CLI 2.42 calls Sign-In at <region>.signin.aws.amazon.com, botocore 1.44 at signin.<region>.amazonaws.com.
SIGNIN_HOST_TEMPLATES = (
    "{region}.signin.aws.amazon.com", "signin.{region}.amazonaws.com", "signin.{region}.api.aws",
    "{region}.oauth.signin.aws",
    "portal.sso.{region}.amazonaws.com", "portal.sso.{region}.api.aws",
)


def signin_blocklist(config: Config) -> list[str]:
    """
    With `egress: open`, the sign-in names the container resolves to nowhere (`--add-host`), in every region
    of AWS's commercial partition, minus what `egress.undeny` lifts. Without a proxy, nothing stops a client
    that resolves them some other way (its own DNS, an address): it keeps the ordinary path, the one an agent
    following AWS's own instructions takes, from handing the session credentials the host did not issue. The
    allowlist closes them for good (builtin_deny).
    """
    if config.egress.allowlist:
        return []
    import botocore.session

    endpoints = botocore.session.get_session().get_data("endpoints")
    regions = sorted({r for p in endpoints.get("partitions", []) if p.get("partition") == "aws"
                      for r in p.get("regions", {})})
    denied = builtin_deny(config)
    names = [t.format(region=r) for t in SIGNIN_HOST_TEMPLATES for r in regions]
    return [n for n in names if matches(n, denied)]


def analysis_policy(config: Config) -> Optional[dict[str, Any]]:
    """
    The analysis sandbox's allowlist (the model's API only), or None when
    `egress.analysis` is off. With `auth: bedrock` the CLI signs in as the
    agents do, so its API is Bedrock's endpoint in the agent's region:
    bedrock-runtime for Claude (and the bedrock control plane it may ask
    about inference profiles), Codex's Mantle endpoint.

    With `auth: bedrock` the allowlist applies whatever `egress.analysis`
    says: the sandbox then holds AWS credentials while it reads evidence
    written by the agent, so if a prompt injection ever found a way past the
    tool-less CLI, those credentials could still reach only Bedrock.
    """
    from .analyzer import sandbox_bedrock  # analyzer imports this module

    bedrock = sandbox_bedrock(config)
    if not config.egress.analysis and bedrock is None:
        return None
    if bedrock is not None:
        region = bedrock.region
        hosts: tuple[str, ...] = ((f"bedrock-mantle.{region}.api.aws",) if config.analysis.codex
                                  else (f"bedrock-runtime.{region}.amazonaws.com", f"bedrock.{region}.amazonaws.com"))
    else:
        hosts = CODEX.login_hosts if config.analysis.codex else CLAUDE_HOSTS
    return {"allow": list(hosts), "deny": [], "allow_private": [], "ports": [443], "upstream": upstream_target(config),
            **upstream_credentials(config)}


def upstream_target(config: Config) -> Optional[str]:
    """`egress.upstream` as the proxy's `host:port`, or None (config.py checked the URL)."""
    return config.egress.upstream.removeprefix("http://") if config.egress.upstream else None


def upstream_credentials(config: Config) -> dict[str, str]:
    """The policy entry naming `egress.upstream_credentials`, when set (start_proxy reads the file)."""
    path = config.egress.upstream_credentials
    return {CREDENTIALS_KEY: str(path)} if path and config.egress.upstream else {}


def upstream_auth(path: Path) -> str:
    """
    USER:PASSWORD from the user's credentials file: one line, a regular file
    (no symlink), not readable by others, like the git token files.

    Raises:
        EgressError: missing, not a regular file, too large, readable by
            others, or not USER:PASSWORD.
    """
    import stat

    try:
        st = os.lstat(path)
    except OSError as e:
        raise EgressError(f"egress.upstream_credentials: {path} cannot be read ({e.strerror})") from e
    if not stat.S_ISREG(st.st_mode):
        raise EgressError(f"egress.upstream_credentials: {path} is not a regular file")
    if st.st_size > CREDENTIALS_MAX_BYTES:
        raise EgressError(f"egress.upstream_credentials: {path} is too large")
    if os.name == "posix" and stat.S_IMODE(st.st_mode) & 0o077:
        raise EgressError(f"egress.upstream_credentials: {path} is readable by others; run: chmod 600 {path}")
    try:
        text = path.read_text(encoding="utf-8").strip("\r\n")
    except (OSError, UnicodeDecodeError) as e:
        raise EgressError(f"egress.upstream_credentials: {path} cannot be read ({e})") from e
    user, sep, password = text.partition(":")
    if not sep or not user or not password or not text.isprintable():
        raise EgressError(f"egress.upstream_credentials: {path} must hold one line, USER:PASSWORD")
    return text


def proxy_name(key: str) -> str:
    return f"cactus-egress-{key}"


def outbound_network(key: str) -> str:
    return f"cactus-egress-{key}-out"


def proxy_digest() -> str:
    """Hash of what the proxy image is built from, so a change rebuilds it."""
    digest = hashlib.sha256()
    for name in ("Dockerfile", "proxy.py"):
        try:
            digest.update((PROXY_DIR / name).read_bytes())
        except OSError:
            return ""
    return digest.hexdigest()


def ensure_image() -> None:
    """Build the proxy image when it is missing or stale (a few seconds; the base image is pulled once)."""
    digest = proxy_digest()
    existing = devcontainer._docker("image", "inspect", "--format", f"{{{{index .Config.Labels \"{PROXY_LABEL}\"}}}}",
                                    PROXY_IMAGE)
    if existing.returncode == 0 and digest and existing.stdout.strip() == digest:
        return
    print(f"Building the egress proxy image {PROXY_IMAGE} from {PROXY_DIR}...")
    result = devcontainer._docker("build", "--pull", "--label", f"{PROXY_LABEL}={digest}", "-t", PROXY_IMAGE,
                                  str(PROXY_DIR), timeout=devcontainer.IMAGE_BUILD_TIMEOUT)
    if result.returncode != 0:
        raise EgressError(f"cannot build {PROXY_IMAGE}: {(result.stderr or result.stdout).strip()[-400:]}")


def start_proxy(key: str, internal_network: str, policy: dict[str, Any], directory: Path) -> EgressSetup:
    """
    Run the proxy on `internal_network` and connect it to an outbound network.

    `directory` (host only) receives the allowlist (mounted read-only) and the
    decision log (the only thing the proxy can write). The upstream proxy's
    sign-in, when the policy names a credentials file, goes to the container's
    environment through docker's own (`-e NAME`), never on a command line or
    into `directory`.

    Raises:
        EgressError: the image, the network or the container could not be set
            up, or the credentials file is unusable.
    """
    policy = dict(policy)
    credentials = policy.pop(CREDENTIALS_KEY, None)
    secret_env = {UPSTREAM_AUTH_ENV: upstream_auth(Path(credentials))} if credentials else None
    ensure_image()
    config_dir, log_dir = directory / "config", directory / "log"
    for d in (directory, config_dir, log_dir):
        d.mkdir(parents=True, exist_ok=True)
        restrict(d)
    atomic_write(config_dir / CONFIG_FILE, json.dumps(policy, indent=2), 0o600)
    log_file = log_dir / LOG_FILE
    log_file.touch(mode=0o600, exist_ok=True)

    name, outbound = proxy_name(key), outbound_network(key)
    devcontainer._docker("rm", "-f", name)  # left over by a session that crashed
    if devcontainer._docker("network", "inspect", outbound).returncode != 0 and \
            devcontainer._docker("network", "create", "--driver", "bridge", outbound).returncode != 0:
        raise EgressError(f"cannot create the outbound network {outbound}")
    def command() -> list[str]:
        args = [
            "run", "-d", "--name", name, "--network", internal_network,
            "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
            *resource_limits(128, "256m", 1),
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",  # a tmpfs inside the container  # nosec B108
            "--label", f"cactus.egress={key}",
            *devcontainer.bind_mount(config_dir, CONFIG_DIR_MOUNT, readonly=True),
            *devcontainer.bind_mount(log_dir, LOG_MOUNT),
        ]
        if hasattr(os, "getuid"):
            args += ["--user", f"{os.getuid()}:{os.getgid()}"]  # owns the log directory
        if (policy.get("upstream") or "").startswith(f"{HOST_GATEWAY_NAME}:"):
            # An upstream on this machine (a sign-in helper): Docker Desktop
            # knows the name, Docker Engine and podman need it mapped.
            args += ["--add-host", f"{HOST_GATEWAY_NAME}:host-gateway"]
        if secret_env:
            args += ["-e", UPSTREAM_AUTH_ENV]  # the value comes from docker's environment
        return [*args, PROXY_IMAGE]

    result = devcontainer._docker(*command(), env=secret_env)
    if result.returncode != 0 and limits_refused(result.stderr or result.stdout):
        devcontainer._docker("rm", "-f", name)  # created, not started
        result = devcontainer._docker(*command(), env=secret_env)
    if result.returncode != 0:
        raise EgressError(f"cannot start the egress proxy: {(result.stderr or result.stdout).strip()[-400:]}")
    if devcontainer._docker("network", "connect", outbound, name).returncode != 0:
        stop_proxy(key)
        raise EgressError(f"cannot connect the egress proxy to {outbound}")
    return EgressSetup(name=name, allow=list(policy["allow"]), log_file=log_file,
                       config_file=config_dir / CONFIG_FILE, policy=policy)


def matches(host: str, patterns: Sequence[str]) -> bool:
    """Whether the proxy's matching takes `host` (a name or a `*.domain` pattern) for one of `patterns`."""
    return any(fnmatch.fnmatchcase(host, p) for p in patterns)


def allow_hosts(setup: EgressSetup, hosts: Sequence[str]) -> list[str]:
    """
    Add `hosts` to a running session's allowlist (a `cactus-perm` network
    request the user approved). The proxy reads its file again at its next
    connection; the deny list still comes first. Returns the hosts added.
    """
    added = [h for h in dict.fromkeys(hosts) if h not in setup.policy["allow"]]
    if added and setup.config_file is not None:
        setup.policy["allow"] = list(setup.policy["allow"]) + added
        atomic_write(setup.config_file, json.dumps(setup.policy, indent=2), 0o600)
        setup.allow = list(setup.policy["allow"])
    return added


def replace_policy(setup: EgressSetup, policy: dict[str, Any]) -> None:
    """
    A running session's allowlist replaced as a whole (the user changed egress.allow, deny, undeny or
    packages while it runs): the proxy reads its file again at its next connection. The upstream stays the
    one the proxy started with: its sign-in is in the proxy's environment.
    """
    if setup.config_file is None:
        return
    policy = {**policy, "upstream": setup.policy.get("upstream")}
    atomic_write(setup.config_file, json.dumps(policy, indent=2), 0o600)
    setup.policy = policy
    setup.allow = list(policy["allow"])


def saved_hosts(path: Path) -> list[str]:
    """The hosts approved with `a` for a workspace (layout.workspace_egress_file); none when unreadable."""
    from .config import EGRESS_HOST_PATTERN

    try:
        if path.is_symlink() or not path.is_file():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    hosts = data.get("allow") if isinstance(data, dict) else None
    if not isinstance(hosts, list):
        return []
    return [h for h in dict.fromkeys(hosts) if isinstance(h, str) and EGRESS_HOST_PATTERN.match(h)]


def save_hosts(path: Path, hosts: Sequence[str]) -> None:
    """Add `hosts` to the workspace's saved ones, for its later sessions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    restrict(path.parent)
    merged = list(dict.fromkeys(saved_hosts(path) + list(hosts)))
    atomic_write(path, json.dumps({"allow": merged}, indent=2), 0o600)


def stop_proxy(key: str) -> None:
    """Remove the proxy and its outbound network; best effort, safe when there is none."""
    devcontainer._docker("rm", "-f", proxy_name(key))
    devcontainer._docker("network", "rm", outbound_network(key))


@contextmanager
def sandbox_proxy(key: str, policy: dict[str, Any], directory: Path) -> Iterator[tuple[str, dict[str, str]]]:
    """
    An internal network and a proxy for one analysis run: yields (network,
    environment) for `docker run`, removes both afterwards.

    Raises:
        EgressError: they could not be set up.
    """
    network = f"cactus-egress-{key}-in"
    if devcontainer._docker("network", "create", "--internal", network).returncode != 0:
        raise EgressError(f"cannot create the internal network {network}")
    try:
        setup = start_proxy(key, network, policy, directory)
        env = setup.env()
        env.pop("CHECKPOINT_DISABLE")
        yield network, env
    finally:
        stop_proxy(key)
        devcontainer._docker("network", "rm", network)


# --- the decision log -------------------------------------------------------


def read_log(path: Path, since: Optional[str] = None) -> list[dict[str, Any]]:
    """
    The proxy's decisions, oldest first, optionally only those at or after
    `since` (ISO time). The host names were chosen by the agent: every field is
    type-checked and clipped, and anything else is dropped.
    """
    if not path.is_file() or path.is_symlink():
        return []
    entries = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines[-MAX_LOG_ENTRIES:]:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        entry = {key: _text(record.get(key)) for key in ("time", "decision", "host", "reason")}
        entry["port"] = record.get("port") if isinstance(record.get("port"), int) else 0
        if since and entry["time"] < since:
            continue
        entries.append(entry)
    return entries


def summarize(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Refused hosts with counts and reasons, and the hosts reached, for the report and the monitor."""
    denied: dict[str, dict[str, Any]] = {}
    allowed: dict[str, int] = {}
    for entry in entries:
        host = entry["host"] or "(not a CONNECT request)"
        if entry["decision"] == "denied":
            item = denied.setdefault(host, {"host": host, "count": 0, "reason": entry["reason"]})
            item["count"] += 1
        elif entry["decision"] == "allowed":
            allowed[host] = allowed.get(host, 0) + 1
    return {
        "denied": sorted(denied.values(), key=lambda d: -d["count"]),
        "reached": [{"host": h, "count": n} for h, n in sorted(allowed.items(), key=lambda kv: -kv[1])],
    }


def _text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(ch if ch.isprintable() else "?" for ch in value)[:MAX_FIELD]
