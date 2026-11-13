"""
cactus egress proxy: an allowlisting HTTPS forward proxy (CONNECT only).

It runs in a container of its own, the only one attached both to a session's
internal Docker network (created with --internal: no route out) and to an
outbound network. The work container reaches the internet only through it
(HTTPS_PROXY), and only for the host names in the session's allowlist.

What it enforces, per connection:

- CONNECT to a host name on the allowlist and not on the deny list, on an
  allowed port; anything else (plain HTTP, other methods, IP literals, names
  that are not host names) gets a 403 that says why;
- the name is resolved here and the connection goes to the address that was
  checked (no second lookup): addresses that are not globally routable
  (private, loopback, link-local, the metadata service) are refused unless the
  user listed the host themselves (a private registry);
- bounded headers, connection count and idle time.

Behind a network's own proxy (`upstream`, a company's), the tunnel is opened
through it, by name, once the allowlist allows it: that proxy resolves the
name, often the only one on such a network that can, and so the address check
above is its own. A sign-in it wants (Basic) comes in the container's
environment, USER:PASSWORD, and goes only to that proxy, in each CONNECT.

Every decision is appended to a JSON-lines log in a host directory, which the
host reads as untrusted input (the host names are chosen by the agent).

The allowlist is a file the host writes in a directory mounted read-only. When
the user approves a host mid-session (a `cactus-perm` network request), the
host rewrites it and the next connection sees the change: the file is checked
for a change at each CONNECT, and one that cannot be read leaves the last
good allowlist in force.

Standard library only, so the image is the official Python image plus this file.
"""

import asyncio
import base64
import fnmatch
import ipaddress
import json
import os
import re
import signal
import socket
import sys
import time
from datetime import datetime, timezone
from typing import Optional, Union

CONFIG_FILE = os.environ.get("CACTUS_EGRESS_CONFIG", "/etc/cactus-egress/egress.json")
LOG_FILE = os.environ.get("CACTUS_EGRESS_LOG", "/var/log/cactus-egress/egress.jsonl")
LISTEN_PORT = int(os.environ.get("CACTUS_EGRESS_PORT", "3128"))
UPSTREAM_AUTH_ENV = "CACTUS_EGRESS_UPSTREAM_AUTH"

HEADER_LIMIT = 16 * 1024
HEADER_TIMEOUT = 15
CONNECT_TIMEOUT = 15
IDLE_TIMEOUT = 15 * 60
MAX_CONNECTIONS = 256
BUFFER = 64 * 1024
# Past this size only refusals are logged; past twice this, nothing.
LOG_MAX_BYTES = 20 * 1024 * 1024

HOST_NAME = re.compile(r"^(?=.{1,253}$)[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)*$")


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def routable(address: str) -> bool:
    """True for a globally routable address (IPv4-mapped IPv6 judged as IPv4)."""
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


class Policy:
    """The session's allowlist. Patterns are `host` (exact) or `*.suffix` (any depth below it)."""

    def __init__(self, allow: list[str], deny: tuple = (), allow_private: tuple = (), ports: tuple = (443,),
                 upstream: Optional[str] = None):
        self.allow = [p.lower() for p in allow]
        self.deny = [p.lower() for p in deny]
        self.allow_private = [p.lower() for p in allow_private]
        self.ports = tuple(int(p) for p in ports)
        # (host, port) of the network's own proxy; a bad one stops the proxy at start.
        self.upstream = split_target(upstream) if upstream else None

    @classmethod
    def from_file(cls, path: str) -> "Policy":
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return cls(data.get("allow", []), tuple(data.get("deny", [])), tuple(data.get("allow_private", [])),
                   tuple(data.get("ports", [443])), data.get("upstream"))

    @staticmethod
    def _matches(host: str, patterns: list[str]) -> bool:
        return any(fnmatch.fnmatchcase(host, p) for p in patterns)

    def check(self, host: str, port: int) -> Optional[str]:
        """None when the connection may go ahead, else why not."""
        if port not in self.ports:
            return f"port {port} is not allowed (only {', '.join(map(str, self.ports))})"
        if _is_ip(host):
            return None if host in self.allow else "an IP address; only host names on the allowlist are reachable"
        if not HOST_NAME.match(host):
            return "not a valid host name"
        if self._matches(host, self.deny):
            return "on the deny list (a host name anyone can own under an allowed domain)"
        if not self._matches(host, self.allow):
            return "not on this session's allowlist"
        return None

    def may_be_private(self, host: str) -> bool:
        return self._matches(host, self.allow_private)


class PolicyFile:
    """The allowlist file, read again when it changes; a broken file keeps the last good policy."""

    def __init__(self, path: str):
        self.path = path
        self.key: Optional[tuple] = None
        self.policy = Policy.from_file(path)  # at start, an unreadable file stops the proxy
        self.current()

    def current(self) -> Policy:
        try:
            st = os.stat(self.path)
            key = (st.st_ino, st.st_mtime_ns, st.st_size)
            if key != self.key:
                self.policy, self.key = Policy.from_file(self.path), key
        except (OSError, ValueError):
            pass
        return self.policy


def split_target(target: str) -> tuple[str, int]:
    """`host:port` or `[v6]:port` -> (host, port). Raises ValueError."""
    if target.startswith("["):
        host, _, rest = target[1:].partition("]")
        if not rest.startswith(":"):
            raise ValueError("no port")
        port = rest[1:]
    else:
        host, sep, port = target.rpartition(":")
        if not sep:
            raise ValueError("no port")
    if not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError("bad port")
    return host.lower().rstrip("."), int(port)


class Log:
    """The JSON-lines decision log, size-capped."""

    def __init__(self, path: Optional[str]):
        self.path = path

    def write(self, **record) -> None:
        if not self.path:
            return
        try:
            size = os.path.getsize(self.path) if os.path.exists(self.path) else 0
            if size > 2 * LOG_MAX_BYTES or (size > LOG_MAX_BYTES and record.get("decision") == "allowed"):
                return
            record = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), **record}
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=True) + "\n")
        except OSError:
            pass  # a full disk must not take the proxy down


def basic_auth(credentials: Optional[str]) -> Optional[str]:
    """USER:PASSWORD -> the Proxy-Authorization value, or None without credentials."""
    if not credentials:
        return None
    return "Basic " + base64.b64encode(credentials.encode("utf-8")).decode("ascii")


class Proxy:
    def __init__(self, policy: Union[Policy, PolicyFile], log: Log, upstream_auth: Optional[str] = None):
        self.source = policy
        self.log = log
        self.active = 0
        # The Proxy-Authorization header for the upstream proxy, never sent anywhere else.
        self.upstream_auth = basic_auth(upstream_auth)

    @property
    def policy(self) -> Policy:
        return self.source.current() if isinstance(self.source, PolicyFile) else self.source

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = (writer.get_extra_info("peername") or ("?",))[0]
        if self.active >= MAX_CONNECTIONS:
            await self._refuse(writer, 503, "too many connections")
            return
        self.active += 1
        try:
            await self._handle(reader, writer, peer)
        finally:
            self.active -= 1
            _close(writer)

    async def _handle(self, reader, writer, peer) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEADER_TIMEOUT)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            return
        request_line = head.split(b"\r\n", 1)[0].decode("latin-1")
        parts = request_line.split(" ")
        if len(parts) != 3 or parts[0].upper() != "CONNECT":
            method = parts[0][:16] if parts else ""
            self.log.write(decision="denied", client=peer, method=method, host="", port=0,
                           reason="only HTTPS through CONNECT is allowed")
            await self._refuse(writer, 403, "only HTTPS (CONNECT) goes through this proxy")
            return
        try:
            host, port = split_target(parts[1])
        except ValueError:
            await self._refuse(writer, 400, "the CONNECT target is not host:port")
            return

        policy = self.policy  # one allowlist for the whole decision
        reason = policy.check(host, port)
        addresses: list[str] = []
        if reason is None and policy.upstream is None:
            addresses, reason = await self._resolve(host, port, policy)
        if reason is not None:
            self.log.write(decision="denied", client=peer, host=host[:253], port=port, reason=reason)
            await self._refuse(writer, 403, f"{host} is not reachable from this session: {reason}")
            return

        upstream, error, address = None, None, None
        if policy.upstream is not None:
            address = "via %s:%d" % policy.upstream
            upstream, error = await self._through(policy.upstream, host, port)
        # Every checked address in turn (an IPv6 one first is common, and often
        # unreachable from a Docker network); never a name resolved again.
        for address in addresses:
            try:
                upstream = await asyncio.wait_for(asyncio.open_connection(address, port), CONNECT_TIMEOUT)
                break
            except (asyncio.TimeoutError, OSError) as e:
                error = e
        if upstream is None:
            self.log.write(decision="failed", client=peer, host=host, port=port, reason=f"connect: {error}"[:200])
            await self._refuse(writer, 502, f"cannot connect to {host}")
            return
        up_reader, up_writer = upstream

        started = time.monotonic()
        counts = {"sent": 0, "received": 0}
        try:
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            await relay(reader, writer, up_reader, up_writer, counts)
        except (ConnectionError, OSError):
            pass
        finally:
            _close(up_writer)
            self.log.write(decision="allowed", client=peer, host=host, port=port, address=address,
                           seconds=round(time.monotonic() - started, 1), **counts)

    async def _through(self, proxy: tuple[str, int], host: str, port: int) -> tuple[Optional[tuple], Optional[str]]:
        """A tunnel to host:port through the network's own proxy, or why there is none."""
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(*proxy, limit=HEADER_LIMIT),
                                                    CONNECT_TIMEOUT)
        except (asyncio.TimeoutError, OSError) as e:
            return None, f"upstream proxy: {e}"
        target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        auth = f"Proxy-Authorization: {self.upstream_auth}\r\n" if self.upstream_auth else ""
        try:
            writer.write(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{auth}\r\n".encode("ascii"))
            await writer.drain()
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), CONNECT_TIMEOUT)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError):
            _close(writer)
            return None, "upstream proxy: no answer to CONNECT"
        status = head.split(b"\r\n", 1)[0].decode("latin-1")
        if status.split(" ")[1:2] != ["200"]:
            _close(writer)
            return None, f"upstream proxy: {status[:100]}"
        return (reader, writer), None

    async def _resolve(self, host: str, port: int, policy: Policy) -> tuple[list[str], Optional[str]]:
        """The acceptable addresses of `host`, or why there are none."""
        if _is_ip(host):
            return [host], None
        try:
            infos = await asyncio.wait_for(
                asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM), CONNECT_TIMEOUT)
        except (asyncio.TimeoutError, OSError):
            return [], "the name does not resolve"
        addresses = [a for a in dict.fromkeys(info[4][0] for info in infos)
                     if routable(a) or policy.may_be_private(host)]
        return (addresses, None) if addresses else ([], "resolves only to private or local addresses")

    @staticmethod
    async def _refuse(writer: asyncio.StreamWriter, code: int, message: str) -> None:
        body = f"cactus egress: {message}\n".encode("utf-8", "replace")
        reason = {400: "Bad Request", 403: "Forbidden", 502: "Bad Gateway", 503: "Service Unavailable"}[code]
        try:
            writer.write(f"HTTP/1.1 {code} {reason}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\n"
                         f"Connection: close\r\n\r\n".encode() + body)
            await writer.drain()
        except (ConnectionError, OSError):
            pass


async def relay(client_reader, client_writer, up_reader, up_writer, counts: dict) -> None:
    """Copy both ways until either side closes or nothing moves for IDLE_TIMEOUT."""
    last = [time.monotonic()]

    async def pipe(reader, writer, key):
        while True:
            data = await reader.read(BUFFER)
            if not data:
                return
            counts[key] += len(data)
            last[0] = time.monotonic()
            writer.write(data)
            await writer.drain()

    async def watchdog():
        while time.monotonic() - last[0] < IDLE_TIMEOUT:
            await asyncio.sleep(min(60, IDLE_TIMEOUT))

    tasks = [asyncio.ensure_future(pipe(client_reader, up_writer, "sent")),
             asyncio.ensure_future(pipe(up_reader, client_writer, "received")),
             asyncio.ensure_future(watchdog())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _close(writer: asyncio.StreamWriter) -> None:
    try:
        writer.close()
    except (ConnectionError, OSError, RuntimeError):
        pass


async def start(policy: Union[Policy, PolicyFile], log: Log, host: str = "0.0.0.0", port: int = LISTEN_PORT,  # inside its container, on the session's internal network  # nosec B104
                upstream_auth: Optional[str] = None) -> asyncio.AbstractServer:
    proxy = Proxy(policy, log, upstream_auth)
    return await asyncio.start_server(proxy.handle, host=host, port=port, limit=HEADER_LIMIT)


async def main() -> None:
    server = await start(PolicyFile(CONFIG_FILE), Log(LOG_FILE), upstream_auth=os.environ.pop(UPSTREAM_AUTH_ENV, None))
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, server.close)
    print(f"cactus egress proxy listening on {LISTEN_PORT}", flush=True)
    async with server:
        try:
            await server.serve_forever()
        except asyncio.CancelledError:
            pass


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (OSError, ValueError) as e:
        print(f"cactus egress proxy: {e}", file=sys.stderr)
        sys.exit(1)
