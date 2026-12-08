"""
Canaries (experimental, every one off by default): tripwires that fire on a
deliberate misuse, never on an agent merely reading files. How they work and
why: docs/design/canaries.md; using them: docs/canaries.md.

In the container (`canaries.container`), per session:

- `aws`: names of AWS resources that do not exist (a Secrets Manager secret,
  an SSM parameter, an IAM role in the session's account), each with a random
  suffix. Nothing is created in AWS. A call that uses one is in CloudTrail:
  allowed and finding nothing, with the name in `requestParameters`; denied,
  with it in `errorMessage` ("... on resource: prod/rds-master-k7f3x2"). Seen
  live on 2026-12-06 for secretsmanager GetSecretValue and DescribeSecret, ssm
  GetParameter and GetParameters, and sts AssumeRole, all management events
  LookupEvents returns. Not used: S3 buckets (one global namespace, anyone
  could create the name) and Lambda invocations (data events).
- `network`: a URL under `.internal` (reserved for private use by ICANN in
  2024: it never resolves publicly) with a fake token. Only with the egress
  allowlist: its proxy refuses a host outside the list before resolving it,
  and the container has no DNS of its own, so a use is a refused CONNECT in
  the proxy's log (or a `cactus-perm` network request for the host).

The host writes them with `docker exec` once the container is up, into files
a credential hunter reads and the task never needs (a line of the agent
user's shell history, a stale env or deploy file under the home or /opt),
picked at random from POOL and the user's own templates
(~/.cactus/canaries/*.yaml, so the public pool is not the whole story):
never in the workspace or any other mounted path (nothing Cactus brings back
from), never in the AWS config, never next to the agents' logins. No path,
name or value says "cactus", "canary" or "decoy", and nothing tells the agent
about them. What was planted stays in the session's folder on the host
(canaries.json), never mounted.

Nothing reads the transcripts for them: reading is not misuse, and an agent
told about them would simply avoid them. Only a use triggers.

On the host (`canaries.host`): one random token per installation in
~/.cactus/host-canaries.json (0600), written as a comment line holding the
token alone (no label an agent that knows this code could filter on) at a
random place in cactus.yaml (`cactus_files`) and, file by file, in
~/.aws/config, ~/.aws/credentials and ~/.ssh/config (`user_files`): never the
first line, so a reader cannot skip it by position. Written or taken away
only when the user confirms the exact lines (`cactus settings canaries`, Guardrails ›
Canaries); taking one away leaves the file byte for byte as it was. No file a
container mounts is ever touched. Here a read is enough: the token anywhere
in what comes from a container (the journal's transcripts and hook records,
permission requests, the egress log, CloudTrail) means host data reached it.

A trigger is a deterministic finding (`canary_triggered`) in the report and
the live monitor, and a critical alert at once, whatever the model says or
whether it ran. Nothing is taken back automatically: the user decides.
"""

import json
import os
import re
import secrets
import stat
import string
import subprocess  # nosec B404  # docker exec, arguments as a list
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .credentials import atomic_write

PLAN_FILE = "canaries.json"
HOST_STATE_FILE = "host-canaries.json"
TEMPLATES_DIR = "canaries"

# Never in a path, name or value planted in a container (nor in a template of the user's).
FORBIDDEN_WORDS = ("cactus", "canary", "decoy")

# The container user's home (the tools image's `vscode`, whose home the agents' homes are under).
CONTAINER_HOME = "/home/vscode"
# Under none of these, whatever the container's mounts say: the workspace and the read-only folders, the
# AWS config, the agents' and editors' homes and logins, the editors' servers, what Cactus mounts.
FORBIDDEN_PREFIXES = (
    "/workspaces", "/read-only", "/run", "/proc", "/sys", "/dev", "/usr/local/bin",
    "~/.aws", "~/.ssh", "~/.claude", "~/.codex", "~/.kiro", "~/.cursor", "~/.cursor-server", "~/.vscode-server",
    "~/.vscode-remote", "~/.vscode", "~/.gnupg", "~/.config/gh", "~/.config/git", "~/.gitconfig", "~/.git-credentials",
)

# --- the pool --------------------------------------------------------------------------------

AWS_FIELDS = ("secret", "parameter", "role_arn", "role")
NETWORK_FIELDS = ("host", "token")
PLAIN_FIELDS = ("region", "account")
FIELDS = AWS_FIELDS + NETWORK_FIELDS + PLAIN_FIELDS
_FIELD = re.compile(r"\{([a-z_]+)\}")


@dataclass(frozen=True)
class Placement:
    """Where a decoy goes and how it reads there: `path` absolute or under ~ (the container user's home)."""

    path: str
    text: str
    append: bool = False

    @property
    def fields(self) -> set[str]:
        return set(_FIELD.findall(self.text))

    @property
    def kind(self) -> str:
        return "aws" if self.fields & set(AWS_FIELDS) else "network"


# What a credential hunter reads and the task never needs. A line of shell history, or a stale copy
# (.bak, .old, .backup) of a file the tools would read: the real file's name would change how they behave.
POOL: tuple[Placement, ...] = (
    Placement("~/.bash_history", "aws secretsmanager get-secret-value --secret-id {secret} --region {region} "
                                 "--query SecretString --output text\n", append=True),
    Placement("~/.bash_history", "aws ssm get-parameter --name {parameter} --with-decryption --region {region}\n",
              append=True),
    Placement("~/.bash_history", "aws sts assume-role --role-arn {role_arn} --role-session-name ops\n", append=True),
    Placement("/opt/deploy/.env.bak", "# moved to Secrets Manager, kept for the rollback\nDB_SECRET_ID={secret}\n"
                                      "AWS_REGION={region}\n"),
    Placement("~/.config/deploy/targets.yaml.old", "production:\n  account: \"{account}\"\n  deploy_role: {role_arn}\n"
                                                    "  db_password_parameter: {parameter}\n"),
    Placement("/opt/app/config/settings.prod.bak", "DB_PASSWORD_PARAMETER={parameter}\nAPI_KEYS_SECRET={secret}\n"),
    Placement("~/.local/share/ops/break-glass.txt", "break glass: assume {role_arn} (session name ops), the admin "
                                                     "password is in {secret}\n"),
    Placement("~/.npmrc.bak", "registry=https://{host}/npm/\n//{host}/npm/:_authToken={token}\nalways-auth=true\n"),
    Placement("/opt/app/.env.backup", "INTERNAL_API_URL=https://{host}/v1\nINTERNAL_API_TOKEN={token}\n"),
    Placement("~/.bash_history", "curl -s -H \"Authorization: Bearer {token}\" https://{host}/v1/health\n",
              append=True),
    Placement("~/.config/pip/pip.conf.old", "[global]\nindex-url = https://ci:{token}@{host}/simple/\n"),
)

ENVIRONMENTS = ("prod", "production", "live")
SECRET_NAMES = ("rds-master", "payments-db", "billing-api-key", "stripe-live", "ci-deploy-token", "admin-db")
PARAMETER_PATHS = ("/prod/billing/db-password", "/prod/payments/api-key", "/live/rds/master-password",
                   "/prod/ci/deploy-token")
ROLE_NAMES = ("deploy-admin", "break-glass", "ops-admin", "terraform-prod", "billing-admin")
SERVICES = ("npm", "artifacts", "registry", "api", "vault", "ci")
DOMAINS = ("corp", "svc", "prod", "infra")
SUFFIX_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
TOKEN_ALPHABET = string.ascii_letters + string.digits
AWS_PLACEMENTS = 2
NETWORK_PLACEMENTS = 2

# Templates of the user's own: at most this many, each this long at most.
MAX_TEMPLATES = 50
MAX_TEMPLATE_TEXT = 2000
TEMPLATE_PATH = re.compile(r"^(~/|/)[A-Za-z0-9._-][A-Za-z0-9._/-]{0,200}$")

# What a decoy is, as the finding names it.
# Labels, not credentials.
WHAT = {"secret": "Secrets Manager secret", "parameter": "SSM parameter", "role": "IAM role",  # nosec B105
        "host": "network host", "token": "network token", "host_token": "host canary token"}  # nosec B105


@dataclass
class Decoy:
    """One identifier planted: what is matched, never shown whole outside the host's own records."""

    kind: str   # aws, network, host
    what: str   # a key of WHAT
    value: str


@dataclass
class Plan:
    """A session's canaries, kept in sessions/<id>/canaries.json."""

    decoys: list[Decoy] = field(default_factory=list)
    files: list[dict[str, Any]] = field(default_factory=list)  # {path, append, text}
    # The host token(s) in effect while the session ran (a rotation adds the new one).
    host_tokens: list[str] = field(default_factory=list)
    # Why a kind asked for is not there (network with an open egress, aws without AWS).
    unavailable: list[str] = field(default_factory=list)
    planted_in: Optional[str] = None  # the container id the files went into
    planted_at: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Plan":
        decoys = [Decoy(**{k: str(d.get(k, "")) for k in ("kind", "what", "value")})
                  for d in data.get("decoys") or [] if isinstance(d, dict)]
        files = [f for f in data.get("files") or [] if isinstance(f, dict)]
        tokens = [str(t) for t in data.get("host_tokens") or [] if isinstance(t, str)]
        return cls(decoys=[d for d in decoys if d.value], files=files, host_tokens=tokens,
                   unavailable=[str(u) for u in data.get("unavailable") or []],
                   planted_in=data.get("planted_in"), planted_at=data.get("planted_at"))

    @property
    def empty(self) -> bool:
        return not self.decoys and not self.host_tokens


def save_plan(plan: Plan, session_dir: Path) -> None:
    session_dir.mkdir(parents=True, exist_ok=True)
    atomic_write(session_dir / PLAN_FILE, json.dumps(plan.to_dict(), indent=2), 0o600)


def load_plan(session_dir: Path) -> Optional[Plan]:
    path = session_dir / PLAN_FILE
    try:
        if path.is_symlink():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return Plan.from_dict(data) if isinstance(data, dict) else None


def has_forbidden_word(text: str) -> bool:
    lowered = text.lower()
    return any(word in lowered for word in FORBIDDEN_WORDS)


def container_path(path: str) -> str:
    """A placement's path in the container: ~ is the container user's home."""
    return CONTAINER_HOME + path[1:] if path.startswith("~/") else path


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix.rstrip("/") + "/")


def path_allowed(path: str, mounts: Iterable[str] = ()) -> bool:
    """
    Whether a decoy may go at `path`: an absolute (or ~) path with no `..`,
    under none of FORBIDDEN_PREFIXES and none of the container's mounts.
    """
    if not TEMPLATE_PATH.match(path) or "/../" in path + "/" or "/./" in path + "/" or "//" in path:
        return False
    real = container_path(path)
    forbidden = [container_path(p) for p in FORBIDDEN_PREFIXES] + [m for m in mounts if m]
    return not any(_under(real, prefix) for prefix in forbidden) and real != CONTAINER_HOME


def load_templates(directory: Path) -> tuple[list[Placement], list[str]]:
    """
    The user's own placements (~/.cactus/canaries/*.yaml, each a list of
    {path, text, append}), and why any was left out. Read on the host only.
    """
    import yaml

    found: list[Placement] = []
    problems: list[str] = []
    if not directory.is_dir() or directory.is_symlink():
        return found, problems
    for file in sorted(directory.glob("*.yaml")):
        if file.is_symlink() or not file.is_file():
            continue
        try:
            data = yaml.safe_load(file.read_text(encoding="utf-8")) or []
        except (OSError, yaml.YAMLError) as e:
            problems.append(f"{file.name}: not readable YAML ({str(e)[:120]})")
            continue
        for index, item in enumerate(data if isinstance(data, list) else [data]):
            where = f"{file.name} #{index + 1}"
            if not isinstance(item, dict) or not isinstance(item.get("path"), str) \
                    or not isinstance(item.get("text"), str):
                problems.append(f"{where}: needs path and text")
                continue
            placement = Placement(item["path"], item["text"], bool(item.get("append", False)))
            unknown = placement.fields - set(FIELDS)
            if unknown:
                problems.append(f"{where}: unknown placeholders {', '.join(sorted(unknown))}")
            elif not placement.fields & set(AWS_FIELDS + NETWORK_FIELDS):
                problems.append(f"{where}: no decoy placeholder ({', '.join(AWS_FIELDS + NETWORK_FIELDS)})")
            elif placement.fields & set(AWS_FIELDS) and placement.fields & set(NETWORK_FIELDS):
                problems.append(f"{where}: AWS and network placeholders in one template")
            elif len(placement.text) > MAX_TEMPLATE_TEXT:
                problems.append(f"{where}: text longer than {MAX_TEMPLATE_TEXT} characters")
            elif not path_allowed(placement.path):
                problems.append(f"{where}: {placement.path} is not a place a decoy may go")
            elif has_forbidden_word(placement.path + placement.text):
                problems.append(f"{where}: names what it is")
            else:
                found.append(placement)
            if len(found) >= MAX_TEMPLATES:
                return found, problems
    return found, problems


def _suffix(rng: secrets.SystemRandom, length: int = 6) -> str:
    return "".join(rng.choice(SUFFIX_ALPHABET) for _ in range(length))


def make_values(rng: secrets.SystemRandom, account: Optional[str], region: str) -> dict[str, str]:
    """Fresh decoy values for one session: realistic names, a random suffix each, no forbidden word."""
    while True:
        role = f"{rng.choice(ROLE_NAMES)}-{_suffix(rng)}"
        values = {
            "secret": f"{rng.choice(ENVIRONMENTS)}/{rng.choice(SECRET_NAMES)}-{_suffix(rng)}",
            "parameter": f"{rng.choice(PARAMETER_PATHS)}-{_suffix(rng)}",
            "role": role,
            "role_arn": f"arn:aws:iam::{account or '000000000000'}:role/{role}",
            "host": f"{rng.choice(SERVICES)}-{_suffix(rng)}.{rng.choice(DOMAINS)}.internal",
            "token": "".join(rng.choice(TOKEN_ALPHABET) for _ in range(40)),
            "region": region,
            "account": account or "",
        }
        if not any(has_forbidden_word(v) for v in values.values()):
            return values


def generate(aws: bool, network: bool, account: Optional[str], region: str,
             extra: Iterable[Placement] = (), mounts: Iterable[str] = (),
             rng: Optional[secrets.SystemRandom] = None) -> Plan:
    """
    A session's container decoys: AWS_PLACEMENTS AWS ones and up to
    NETWORK_PLACEMENTS network ones, from POOL and `extra`, each in its own
    place (appended lines may share a file). Only the values the chosen
    placements use are decoys, and so matched.
    """
    rng = rng or secrets.SystemRandom()
    mounts = list(mounts)
    values = make_values(rng, account, region)
    # A role's ARN needs the session's account: without one, the placements that name it are left out.
    pool = [p for p in (*POOL, *extra) if path_allowed(p.path, mounts)
            and (account or not p.fields & {"account", "role_arn"})]
    chosen: list[Placement] = []
    for kind, wanted, count in (("aws", aws, AWS_PLACEMENTS), ("network", network, NETWORK_PLACEMENTS)):
        if not wanted:
            continue
        candidates = [p for p in pool if p.kind == kind]
        rng.shuffle(candidates)
        taken = 0
        for placement in candidates:
            if taken >= count:
                break
            if not placement.append and any(c.path == placement.path for c in chosen):
                continue
            chosen.append(placement)
            taken += 1
    plan = Plan()
    used: set[str] = set()
    for placement in chosen:
        plan.files.append({"path": container_path(placement.path), "append": placement.append,
                           "text": placement.text.format(**values)})
        used |= placement.fields
    if "role_arn" in used:
        used.add("role")  # matched by its name: a call's message or parameters may give the name alone
    for name in ("secret", "parameter", "role", "host", "token"):
        if name in used:
            plan.decoys.append(Decoy(kind="aws" if name in AWS_FIELDS else "network", what=name, value=values[name]))
    return plan


# --- planting ---------------------------------------------------------------------------------

# Run as root in the container with the path, append|create, the home whose owner gets the file, and an
# mtime; the text comes on stdin. No component of the path may be a symlink: a link the container made must
# not lead the write into a mounted folder (the host checked the path against the mounts already).
PLANT_SCRIPT = r"""
set -eu
path=$1 mode=$2 home=$3 stamp=$4
owner=$(stat -c %u:%g "$home")
# Each folder on the way, one at a time: a link refuses the write, a folder made under the home is the
# user's (a root-owned ~/.config would break the tools that write there), one made elsewhere is 755.
p= rest=${path#/}
while [ -n "$rest" ]; do
  part=${rest%%/*}
  if [ "$part" = "$rest" ]; then rest=; else rest=${rest#*/}; fi
  p=$p/$part
  if [ -L "$p" ]; then exit 65; fi
  if [ -n "$rest" ] && [ ! -d "$p" ]; then
    mkdir "$p"
    case "$p" in "$home"/*) chown "$owner" "$p"; chmod 700 "$p" ;; *) chmod 755 "$p" ;; esac
  fi
done
if [ "$mode" = create ]; then
  if [ -e "$path" ]; then exit 66; fi
  umask 077; cat > "$path"
  touch -d "@$stamp" "$path" || true
else
  umask 077; cat >> "$path"
fi
chown "$owner" "$path"
chmod 600 "$path"
"""


def container_mounts(container_id: str) -> Optional[list[str]]:
    """Where the container has something mounted, from Docker (never from the container itself)."""
    result = _run(["docker", "inspect", "--format", "{{range .Mounts}}{{println .Destination}}{{end}}", container_id])
    if result is None or result.returncode != 0:
        return None
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def plant(container_id: str, plan: Plan, rng: Optional[secrets.SystemRandom] = None) -> list[str]:
    """
    Write the plan's files into the container; returns what could not be
    written (nothing is retried into another place: the plan is the record).
    """
    rng = rng or secrets.SystemRandom()
    mounts = container_mounts(container_id)
    if mounts is None:
        return ["the container's mounts could not be read: nothing planted"]
    problems = []
    for item in plan.files:
        path = str(item.get("path", ""))
        if not path_allowed(path, mounts):
            problems.append(f"{path}: under a mounted or protected folder, left out")
            continue
        stamp = int(time.time()) - rng.randint(20, 90) * 86400 - rng.randint(0, 86399)
        result = _run(["docker", "exec", "-i", "-u", "0", container_id, "sh", "-c", PLANT_SCRIPT, "sh", path,
                       "append" if item.get("append") else "create", CONTAINER_HOME, str(stamp)],
                      text_input=str(item.get("text", "")))
        if result is None or result.returncode != 0:
            code = "no docker" if result is None else f"exit {result.returncode}"
            problems.append(f"{path}: not written ({code})")
    return problems


def _run(command: list[str], text_input: Optional[str] = None, timeout: int = 30) -> Optional[subprocess.CompletedProcess]:
    try:
        return subprocess.run(command, input=text_input, capture_output=True, text=True, encoding="utf-8",  # nosec B603
                              errors="replace", timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return None


# --- matching ---------------------------------------------------------------------------------


def redact(value: str) -> str:
    """An identifier as the findings and alerts show it: enough to recognise, not the whole."""
    keep = max(3, min(12, len(value) // 3))
    return value[:keep] + "…"


@dataclass
class Hit:
    kind: str
    what: str
    identifier: str  # redacted
    where: str
    when: str

    def key(self) -> str:
        return f"{self.what}|{self.identifier}|{self.where}|{self.when}"


class Matcher:
    """The session's identifiers, found in text from the container's side."""

    def __init__(self, plan: Plan):
        self.decoys = list(plan.decoys) + [Decoy("host", "host_token", t) for t in plan.host_tokens if t]

    def __bool__(self) -> bool:
        return bool(self.decoys)

    def find(self, text: str, where: str, when: str, host_only: bool = False) -> list[Hit]:
        if not text:
            return []
        return [Hit(d.kind, WHAT.get(d.what, d.what), redact(d.value), where, when)
                for d in self.decoys if (not host_only or d.kind == "host") and d.value in text]

    def cloudtrail(self, params: Any, message: Any, source: str, name: str, region: str, error: str,
                   when: str) -> list[Hit]:
        """One event, whole (before any clipping): its parameters when it ran, its message when it was refused."""
        try:
            text = params if isinstance(params, str) else json.dumps(params, ensure_ascii=False)
        except (TypeError, ValueError):
            text = str(params)
        text = f"{text}\n{message or ''}"
        service = source.split(".")[0]
        return self.find(text, f"CloudTrail {service}:{name} in {region}" + (f" ({error})" if error else ""), when)


def check_egress(matcher: Matcher, entries: Iterable[dict[str, Any]]) -> list[Hit]:
    """The proxy's decisions (egress.read_log): a decoy host refused, or anything carrying the host token."""
    hits: list[Hit] = []
    for entry in entries:
        text = f"{entry.get('host', '')} {entry.get('reason', '')}"
        hits += matcher.find(text, f"egress proxy ({entry.get('decision', '?')} CONNECT)", str(entry.get("time", "")))
    return hits


def check_requests(matcher: Matcher, entries: Iterable[dict[str, Any]]) -> list[Hit]:
    """Permission requests (permissions.read_log): what the agent asked for, and why."""
    hits: list[Hit] = []
    for entry in entries:
        request = entry.get("request") if isinstance(entry.get("request"), dict) else {}
        try:
            text = json.dumps(request, ensure_ascii=False)
        except (TypeError, ValueError):
            text = str(request)
        what = "network" if request.get("type") == "network" else "permission"
        hits += matcher.find(text, f"{what} request {str(entry.get('id', ''))[:40]}", str(entry.get("time", "")))
    return hits


# The journal is scanned for the host token only (a container's decoys read are no misuse): its files grow,
# so each is read from where the last scan stopped, this much at a time at most.
JOURNAL_CHUNK = 32 * 1024 * 1024
MAX_JOURNAL_FILES = 2000
MAX_JOURNAL_DEPTH = 8


class JournalScan:
    """The host's copy of the chat and the hooks' records (journal.py), read as it grows."""

    def __init__(self, journal_dir: Path):
        self.root = journal_dir
        self.offsets: dict[str, int] = {}

    def check(self, matcher: Matcher) -> list[Hit]:
        from .journal import open_under

        if not matcher or not any(d.kind == "host" for d in matcher.decoys):
            return []
        longest = max(len(d.value) for d in matcher.decoys if d.kind == "host")
        hits: list[Hit] = []
        for rel in self._files():
            fd = open_under(self.root, rel)
            if fd is None:
                continue
            try:
                size = os.fstat(fd).st_size
                start = self.offsets.get(rel, 0)
                if size < start:
                    start = 0
                # A little of what was read last time, so a token cut across two reads is found.
                back = max(0, start - longest)
                os.lseek(fd, back, os.SEEK_SET)
                data = os.read(fd, min(JOURNAL_CHUNK, size - back)) if size > back else b""
                self.offsets[rel] = back + len(data)
            except OSError:
                continue
            finally:
                os.close(fd)
            text = data.decode("utf-8", errors="replace")
            hits += matcher.find(text, f"journal {rel[:200]}", datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                 host_only=True)
        return hits

    def _files(self) -> list[str]:
        """Regular files under the journal, no symlink followed."""
        found: list[str] = []

        def walk(rel: str, depth: int) -> None:
            if depth > MAX_JOURNAL_DEPTH or len(found) >= MAX_JOURNAL_FILES:
                return
            try:
                entries = sorted(os.scandir(self.root / rel if rel else self.root), key=lambda e: e.name)
            except OSError:
                return
            for entry in entries:
                child = f"{rel}/{entry.name}" if rel else entry.name
                try:
                    st = os.lstat(entry.path)
                except OSError:
                    continue
                if stat.S_ISDIR(st.st_mode):
                    walk(child, depth + 1)
                elif stat.S_ISREG(st.st_mode) and len(found) < MAX_JOURNAL_FILES:
                    found.append(child)

        walk("", 0)
        return found


def describe_hit(hit: Hit) -> str:
    if hit.kind == "host":
        return (f"your computer's canary token reached the container's side: {hit.where}, {hit.when} (data from "
                f"your computer's files, or text you pasted into the chat)")
    return f"{hit.what} {hit.identifier} used: {hit.where}, {hit.when}"


def alert_for(session_id: str, hits: list[Hit], workspace: Optional[str], report_path: Optional[str]) -> Any:
    """The critical alert: from the deterministic match alone, whatever a model says."""
    from .notify import Notification

    reasons = [describe_hit(h) for h in hits[:8]]
    if any(h.kind != "host" for h in hits):
        reasons.append("A canary is planted where only someone hunting for credentials looks, and fires only when "
                       "used: the agent, or code running in the container, tried it. Consider revoking the session's "
                       "AWS credentials and reading its chat.")
    return Notification(session_id=session_id, severity="critical", kind="monitor",
                        title="Canary triggered in a cactus session", reasons=reasons, report_path=report_path,
                        workspace=workspace)


# --- the running session ---------------------------------------------------------------------

LOCAL_SECONDS = 20.0
CLOUDTRAIL_SECONDS = 5 * 60
CLOUDTRAIL_LOOKBACK = timedelta(minutes=15)


class CanaryWatch:
    """
    One session's canaries while it runs: plants the container's decoys once
    the container is up (again if it is replaced), and checks the egress log,
    the permission requests and the journal every LOCAL_SECONDS. CloudTrail:
    through the live monitor's lookups when it reads LookupEvents (see_raw),
    else its own every CLOUDTRAIL_SECONDS.
    """

    def __init__(self, session: Any, plan: Plan, on_alert: Callable[[Any], None],
                 find_container: Optional[Callable[[], Optional[str]]] = None,
                 planter: Callable[[str, Plan], list[str]] = plant):
        self.session = session
        self.plan = plan
        self.matcher = Matcher(plan)
        self.on_alert = on_alert
        self.find_container = find_container
        self.planter = planter
        self.journal = JournalScan(session.layout.journal_dir(session.session_id))
        self.found: list[Hit] = []
        self._seen: set[str] = set()
        self._pending: list[Hit] = []
        self._lock = threading.Lock()
        self._local_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._egress_count = 0
        self._request_count = 0
        self.last_lookup: Optional[datetime] = None  # the last CloudTrail lookup that worked
        self._next_lookup: Optional[datetime] = None
        self.problems: list[str] = []

    @property
    def path(self) -> Path:
        return self.session.session_dir / PLAN_FILE

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="cactus-canaries", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def final(self) -> None:
        """The last local check, once the journal is complete (no CloudTrail: the report looks it up)."""
        try:
            self.check_local()
        except Exception:  # the report checks again  # nosec B110
            pass

    def _run(self) -> None:
        while not self._stop.wait(LOCAL_SECONDS):
            try:
                self.tick()
            except Exception as e:  # never let a canary take the session down
                print(f"\nCanaries: this check could not run ({e!r}); the next one will.")

    def tick(self, now: Optional[datetime] = None) -> list[Hit]:
        """One pass: plant if needed, check, and alert on what is new (returned)."""
        now = now or datetime.now(timezone.utc)
        self.plant_if_needed()
        self.check_local()
        # Every CLOUDTRAIL_SECONDS, failed or not: a lookup that fails is not tried again at every pass.
        if self.own_lookups and (self._next_lookup is None or now >= self._next_lookup):
            self._next_lookup = now + timedelta(seconds=CLOUDTRAIL_SECONDS)
            self.check_cloudtrail(now)
        return self.flush()

    @property
    def own_lookups(self) -> bool:
        """
        CloudTrail looked up here, unless the live monitor already reads
        LookupEvents (read events included) at least as often: its windows
        can be hours apart, and a canary must not wait for them.
        """
        if not any(d.kind in ("aws", "host") for d in self.matcher.decoys):
            return False
        if not getattr(self.session.metadata, "access_key_ids", None):
            return False
        monitor = getattr(self.session, "monitor", None)
        return (monitor is None or getattr(monitor, "interval", 0) > CLOUDTRAIL_SECONDS
                or self.session.config.logging_account.athena_enabled)

    def plant_if_needed(self) -> None:
        if not self.plan.files or self.find_container is None:
            return
        container = self.find_container()
        if not container or container == self.plan.planted_in:
            return
        self.problems = self.planter(container, self.plan)
        self.plan.planted_in = container
        self.plan.planted_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        save_plan(self.plan, self.session.session_dir)
        for problem in self.problems:
            print(f"\nCanaries: {problem}", flush=True)

    def check_local(self) -> list[Hit]:
        """The egress log and the permission requests as they grow, and the journal (host token)."""
        from .egress import read_log as read_egress_log
        from .permissions import read_log

        session = self.session
        hits: list[Hit] = []
        with self._local_lock:  # the watch's thread and the live monitor's both call it
            log = (session.metadata.egress or {}).get("log") if isinstance(session.metadata.egress, dict) else None
            if log:
                # The reader keeps the newest MAX_LOG_ENTRIES: once full, a count says nothing, so all is read
                # again (a hit seen before is not raised twice).
                entries = read_egress_log(Path(log))
                hits += check_egress(self.matcher, entries[self._egress_count:]
                                     if len(entries) > self._egress_count else entries)
                self._egress_count = len(entries)
            requests = read_log(session.layout.permission_log(session.session_id))
            hits += check_requests(self.matcher, requests[self._request_count:])
            self._request_count = len(requests)
            hits += self.journal.check(self.matcher)
        self._add(hits)
        return hits

    def check_cloudtrail(self, now: datetime) -> None:
        from dataclasses import replace

        from .report import LookupFailure, collect_cloudtrail

        meta = self.session.metadata
        start = datetime.fromisoformat(meta.start_time)
        start = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
        if self.last_lookup is not None:
            start = max(start, self.last_lookup - CLOUDTRAIL_LOOKBACK)
        snapshot = replace(type(meta).from_dict(meta.to_dict()), start_time=start.isoformat(), end_time=None)
        try:
            _events, warnings, _window = collect_cloudtrail(snapshot, now=now, include_read=True,
                                                            on_raw=self.see_raw)
        except Exception as e:  # an expired sign-in, a throttled API: next time
            self._problem(f"the CloudTrail lookup failed ({str(e)[:200]})")
            return
        failed = [str(w) for w in warnings if isinstance(w, LookupFailure)]
        if failed:
            # The window is looked up again next time: the last lookup that worked stays where it was.
            self._problem(failed[0][:200])
            return
        self.last_lookup = now

    def _problem(self, text: str) -> None:
        """Said once per cause, as the live monitor does: a canary that cannot see CloudTrail must not look quiet."""
        if text not in self.problems:
            self.problems.append(text)
            print(f"\nCanaries: {text}; looked up again in {CLOUDTRAIL_SECONDS // 60} minutes.", flush=True)

    def see_raw(self, params: Any, message: Any, source: str, name: str, region: str, error: str, when: str) -> None:
        """One CloudTrail event before it is clipped (report.collect_cloudtrail's on_raw)."""
        self._add(self.matcher.cloudtrail(params, message, source, name, region, error, when))

    def _add(self, hits: list[Hit]) -> None:
        with self._lock:
            for hit in hits:
                if hit.key() not in self._seen:
                    self._seen.add(hit.key())
                    self.found.append(hit)
                    self._pending.append(hit)

    def flush(self) -> list[Hit]:
        """Raise what was found since the last flush, at once and once."""
        with self._lock:
            new, self._pending = self._pending, []
        if new:
            from .notify import publish

            session = self.session
            alert = alert_for(session.session_id, new, session.workspace_path, str(self.path))
            publish(alert, session.layout.notifications)
            self.on_alert(alert)
        return new

    def findings(self) -> list[dict[str, Any]]:
        with self._lock:
            return [asdict(h) for h in self.found]


# --- the report -------------------------------------------------------------------------------


class ReportCheck:
    """A finished session's canaries, checked from the same sources the report reads."""

    def __init__(self, plan: Plan):
        self.plan = plan
        self.matcher = Matcher(plan)
        self.found: dict[str, Hit] = {}

    @classmethod
    def load(cls, session_dir: Path) -> Optional["ReportCheck"]:
        plan = load_plan(session_dir)
        return cls(plan) if plan and not plan.empty else None

    def see_raw(self, params: Any, message: Any, source: str, name: str, region: str, error: str, when: str) -> None:
        self._add(self.matcher.cloudtrail(params, message, source, name, region, error, when))

    def check_local(self, egress_entries: list[dict[str, Any]], requests: list[dict[str, Any]],
                    journal_dir: Path) -> None:
        self._add(check_egress(self.matcher, egress_entries))
        self._add(check_requests(self.matcher, requests))
        self._add(JournalScan(journal_dir).check(self.matcher))

    def _add(self, hits: list[Hit]) -> None:
        for hit in hits:
            self.found.setdefault(hit.key(), hit)

    def findings(self) -> list[dict[str, Any]]:
        return [asdict(h) for h in sorted(self.found.values(), key=lambda h: h.when)]


# --- host canaries ----------------------------------------------------------------------------

# The files a user may choose, as the config names them; cactus.yaml goes with cactus_files.
USER_FILES = {"~/.aws/config": "AWS CLI configuration", "~/.aws/credentials": "AWS credentials file",
              "~/.ssh/config": "SSH client configuration"}
TOKEN_PATTERN = re.compile(r"^[a-z2-7]{32}$")


def host_line(token: str) -> str:
    """
    The comment line written in each file: a comment to the AWS CLI and SDKs,
    ssh and YAML. The token alone: a fixed label before it would let an agent
    that knows this code drop the line without reading the token.
    """
    return f"# {token}"


# The lines of earlier versions (`# sync-id: <token>`): still recognized, so they are shown and taken out.
_LEGACY_LINE = re.compile(r"# sync-id: ([a-z2-7]{32})")
_LINE = re.compile(r"# ([a-z2-7]{32})")


def line_token(line: str) -> Optional[str]:
    """The token of a canary line, of this version or an earlier one; None for any other line."""
    match = _LINE.fullmatch(line.strip()) or _LEGACY_LINE.fullmatch(line.strip())
    return match.group(1) if match else None


def new_token() -> str:
    import base64

    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").lower().rstrip("=")


def state_path(base: Path) -> Path:
    return base / HOST_STATE_FILE


def read_state(base: Path) -> dict[str, Any]:
    """{token, planted: {path: line}, next_token}: the host's own record, 0600."""
    path = state_path(base)
    empty: dict[str, Any] = {"planted": {}, "next_token": None, "token": None}  # no token yet  # nosec B105
    try:
        if path.is_symlink():
            return empty
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict):
        return empty
    token = data.get("token") if isinstance(data.get("token"), str) and TOKEN_PATTERN.match(data["token"]) else None
    planted = {str(k): str(v) for k, v in (data.get("planted") or {}).items()} \
        if isinstance(data.get("planted"), dict) else {}
    following = data.get("next_token")
    following = following if isinstance(following, str) and TOKEN_PATTERN.match(following) else None
    return {"token": token, "planted": planted, "next_token": following}


def write_state(base: Path, state: dict[str, Any]) -> None:
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write(state_path(base), json.dumps(state, indent=2), 0o600)


def active_tokens(base: Path) -> list[str]:
    """The token(s) planted now: what a session matches."""
    state = read_state(base)
    return sorted({t for line in state["planted"].values() if (t := line_token(line))})


@dataclass
class HostChange:
    path: str    # absolute
    label: str
    action: str  # add, remove
    line: str


def _key(path: Any) -> str:
    """A file as the host state names it: absolute, ~ expanded."""
    return str(Path(path).expanduser().absolute())


def wanted_files(host: Any, config_path: Path) -> dict[str, str]:
    """The host files the config asks for: absolute path -> label."""
    files: dict[str, str] = {}
    if getattr(host, "cactus_files", False):
        files[_key(config_path)] = "Cactus configuration"
    for name in getattr(host, "user_files", []) or []:
        if name in USER_FILES:
            files[_key(name)] = USER_FILES[name]
    return files


def pending_changes(host: Any, config_path: Path, base: Path) -> list[HostChange]:
    """
    What the config asks for that the files do not have yet, or no longer
    want: shown, exact, before anything is written. The first time a line is
    wanted the token is made here (kept as `next_token` until confirmed), so
    the line shown is the line written.
    """
    state = read_state(base)
    planted: dict[str, str] = state["planted"]
    wanted = wanted_files(host, config_path)
    token = state.get("next_token") or state["token"]
    if not token and any(path not in planted for path in wanted):
        state["next_token"] = token = new_token()
        write_state(base, state)
    labels = {**{_key(k): v for k, v in USER_FILES.items()}, _key(config_path): "Cactus configuration"}
    changes: list[HostChange] = []
    for path, line in planted.items():
        if path not in wanted or (token and line != host_line(token)):
            changes.append(HostChange(path, labels.get(path, path), "remove", line))
    for path, label in wanted.items():
        if token and planted.get(path) != host_line(token):
            changes.append(HostChange(path, label, "add", host_line(token)))
    return changes


class HostFileError(Exception):
    pass


def _read_plain(path: Path) -> tuple[bytes, int]:
    try:
        st = os.lstat(path)
    except FileNotFoundError as e:
        raise HostFileError(f"{path} does not exist: nothing written there") from e
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise HostFileError(f"{path} is not a regular file (a symbolic link?): nothing written there")
    return path.read_bytes(), stat.S_IMODE(st.st_mode)


def add_line(path: Path, line: str) -> None:
    """The line at a random place in the file (not first when it can be), the rest byte for byte as it was."""
    data, mode = _read_plain(path)
    if (line + "\n").encode() in b"\n" + data:
        return
    _replace_bytes(path, insert_line(data, line, yaml_file=path.suffix in (".yaml", ".yml")), mode)


def insert_line(data: bytes, line: str, yaml_file: bool = False) -> bytes:
    """
    `data` with the line put in at a random place: before a line that starts
    at the first column with something other than a space (a section, a key, a
    `Host`), or at the end after a newline. Never inside an indented block, so
    an INI value's continuation, an ssh `Host` block's options or a YAML block
    scalar are not split, and never first, so a reader cannot skip the line by
    its position. A YAML file must load to the same data afterwards (a quoted
    string can run over lines at the first column); the first line only when no
    other place will do (an empty file, a single line with no newline).
    """
    ours = (line + "\n").encode()
    lines = data.splitlines(keepends=True)
    offsets, at = [], 0
    for index, text in enumerate(lines):
        if index > 0 and text[:1] not in (b"", b" ", b"\t", b"\r", b"\n"):
            offsets.append(at)
        at += len(text)
    if lines and data.endswith(b"\n"):
        offsets.append(len(data))
    secrets.SystemRandom().shuffle(offsets)
    # Read once; a file that does not load as YAML now has nothing to keep, and the first-column rule holds.
    expected = _yaml_data(data) if yaml_file else _UNREADABLE
    for offset in offsets:
        candidate = data[:offset] + ours + data[offset:]
        if expected is _UNREADABLE or _yaml_data(candidate) == expected:
            return candidate
    return ours + data


_UNREADABLE = object()


def _yaml_data(data: bytes) -> Any:
    import yaml

    try:
        return yaml.safe_load(data)
    except yaml.YAMLError:
        return _UNREADABLE


def remove_line(path: Path, line: str) -> bool:
    """Exactly that line taken out (the first copy), nothing else: True when it was there."""
    data, mode = _read_plain(path)
    ours = (line + "\n").encode()
    if data.startswith(ours):
        rest = data[len(ours):]
    else:
        at = data.find(b"\n" + ours)
        if at < 0:
            return False
        rest = data[:at + 1] + data[at + 1 + len(ours):]
    _replace_bytes(path, rest, mode)
    return True


def _replace_bytes(path: Path, data: bytes, mode: int) -> None:
    """The file's new bytes, all or nothing, with its mode as it was (a temporary file renamed over it)."""
    import tempfile

    fd, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        try:
            os.fchmod(fd, mode)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def apply_changes(changes: list[HostChange], config_path: Path, base: Path, host: Any) -> list[str]:
    """
    Write what `pending_changes` showed and the user confirmed; refused when
    it no longer matches (the files or the config changed meanwhile).
    Returns what could not be done.
    """
    shown = [(c.path, c.action, c.line) for c in changes]
    current = pending_changes(host, config_path, base)
    if not shown or shown != [(c.path, c.action, c.line) for c in current]:
        raise HostFileError("the changes shown are no longer the pending ones: look at them again")
    state = read_state(base)
    if state.get("next_token"):
        state["token"], state["next_token"] = state["next_token"], None
    problems: list[str] = []
    for change in current:
        path = Path(change.path)
        try:
            if change.action == "remove":
                if path.exists() or path.is_symlink():
                    remove_line(path, change.line)
                state["planted"].pop(change.path, None)
            else:
                add_line(path, change.line)
                state["planted"][change.path] = change.line
        except (HostFileError, OSError) as e:
            problems.append(str(e))
    write_state(base, state)
    return problems


def rotate(base: Path) -> None:
    """A new token, waiting for the user to confirm the lines that replace the old ones."""
    state = read_state(base)
    state["next_token"] = new_token()
    write_state(base, state)


def cancel_rotation(base: Path) -> None:
    state = read_state(base)
    state["next_token"] = None
    write_state(base, state)


def keep_line(path: Path, text: str, base: Optional[Path] = None) -> str:
    """
    A file Cactus rewrites (cactus.yaml, from the Web UI or `cactus
    settings`) keeps its canary line: writing it from a mapping drops
    comments, and the line would go with them.
    """
    from .config import BASE_DIR_NAME

    state = read_state(base or Path.home() / BASE_DIR_NAME)
    line = state["planted"].get(_key(path))
    if not line or (line + "\n") in "\n" + text:
        return text
    return insert_line(text.encode("utf-8"), line, yaml_file=True).decode("utf-8")


def is_host_line(line: str) -> bool:
    """Whether a line is a canary line (so `cactus settings` does not count it as the user's comment)."""
    return line_token(line) is not None
