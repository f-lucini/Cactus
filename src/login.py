"""
The agent's login, shared between workspaces.

Claude Code keeps its OAuth tokens in `.credentials.json` under its config
directory, Codex in `auth.json` under CODEX_HOME (its ChatGPT tokens, or an
API key); both rewrite the whole file (a new inode) whenever they refresh them.
Every workspace has its own config directory, so the login is shared by copying,
on the host: `claude-auth/.credentials.json` and the workspace's copy are kept
equal, best-token wins - before the container starts, once a second while the
session runs, once more at stop. Refresh tokens are single-use, so a stale copy
is not merely old, it is dead: a symlink (replaced by the rewrite) or a copy
made only at start did not survive the first refresh.

Token selection priority:
1. Valid (non-expired) tokens, by latest expiry - the one that expires last wins
   (Claude: `expiresAt`; Codex: the `exp` of its access token, a JWT)
2. Expired tokens that still have tokens (refresh might work), by latest mtime
3. Files without tokens are never selected

One exception to best-token-wins: when a refresh fails (or on /logout) the CLI
rewrites the file with the tokens emptied. Copied around as the newest, that
one file would log every workspace and the report analysis out at once, so a
token-less file never replaces a login; the login is put back over it instead.

A workspace's copy is written by the container, so it is hostile input: each
file is opened once, without following a symlink, and the bytes that were
ranked are the bytes that are copied (a symlink swapped in between the two
cannot make the host copy one of its own files). An `expiresAt` that is not a
number, or lies further ahead than any token Claude Code issues, ranks as an
expired token: a made-up expiry cannot win the shared login for good.

Where a login is looked for (`refresh_shared_login`): the shared copy, every
workspace's copy, and, with `auth.host_login: share` (not the default), the host's
own login of the agent (`$CLAUDE_CONFIG_DIR` or `~/.claude`; `$CODEX_HOME` or
`~/.codex`). The best token is copied over the shared one before a session or
an analysis starts, so a login made on the host (or in a workspace whose
session crashed before its copy was synced) is picked up. Of the host's Claude
Code file only `claudeAiOauth` is taken (`_shareable`): the rest of it, its MCP
servers' OAuth tokens among them, never reaches a container.

Sharing one refresh token between the host and the containers would sign the
host out: the first refresh in a container kills the host's copy. So with
`share` a newer shared Claude Code or Codex login is written back into the
host's file (HostLoginWriter), and only when its issuer says the access token
belongs to the account the host is signed in to. The refresh token beside it
cannot be checked without spending it, so a container can still pair a good
access token with another account's refresh token: the host switches account
at its next refresh, which HostLoginWriter then notices and says (`alerts`),
too late to prevent. That is why `auth.host_login: separate`, the default,
never reads nor writes the host's login: the containers sign in once on
their own. Kiro's IAM Identity Center refresh token is not single-use (the
same one goes on refreshing), so Kiro's needs no writing back.

Kiro's own AI is shared the same way (KIRO_LOGIN). Its extension runs in the
container when Kiro attaches over SSH, and reads its token from
`~/.aws/sso/cache/kiro-auth-token.json` there; with an IAM Identity Center
sign-in the token names the client registration it refreshes with
(`<clientIdHash>.json` next to it). Those two files, and nothing else from the
host's `~/.aws/sso/cache`, go to `kiro-auth/` and to the workspace's
`kiro-data/`, which is mounted at that path in the container: the host's SSO
cache is only ever read, and only for those two files.
"""

import base64
import json
import os
import re
import stat
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional, Union

from .agents import CLAUDE_CODE, CODEX, Agent
from .credentials import same_file
from .host import windows_home

CREDENTIALS_FILE = CLAUDE_CODE.login_file  # ".credentials.json"
HOST_CLAUDE_DIR = CLAUDE_CODE.host_home


@dataclass(frozen=True)
class EditorLogin:
    """
    The login of an editor's own AI, shared like an agent's: the fields
    login.py and Layout read from an Agent, for an editor (launcher.py).
    """

    name: str
    title: str
    login_file: str
    host_home: str  # under the user's home, on the host (and on WSL, the Windows one)
    host_home_env: str  # an environment variable that moves it, "" for none
    data_dir: str  # workspaces/<hash>/<data_dir>, mounted at `home`
    auth_dir: str  # the shared copy, never mounted
    home: str  # in the container


KIRO_LOGIN = EditorLogin(
    name="kiro", title="Kiro", login_file="kiro-auth-token.json", host_home=".aws/sso/cache", host_home_env="",
    data_dir="kiro-data", auth_dir="kiro-auth", home="/home/vscode/.aws/sso/cache",
)
# Keyed by the editor's `key` (launcher.py).
EDITOR_LOGINS = {KIRO_LOGIN.name: KIRO_LOGIN}
LoginOwner = Union[Agent, EditorLogin]

# A login file is a few KB (Codex's carries three JWTs); anything much larger is not one.
MAX_LOGIN_BYTES = 64 * 1024
# How far ahead a real expiry can lie: Claude Code's access tokens last hours
# (8 today), Codex's days, Kiro's an hour. An expiry further ahead was not
# written by the agent.
MAX_EXPIRY_AHEAD_MS = {CLAUDE_CODE.name: 48 * 3600 * 1000, CODEX.name: 31 * 24 * 3600 * 1000,
                       KIRO_LOGIN.name: 24 * 3600 * 1000}
# Kiro's IAM Identity Center client registration: `<sha1 hex>.json`.
KIRO_CLIENT_HASH = re.compile(r"^[0-9a-f]{40}$")


def host_login_paths(agent: LoginOwner = CLAUDE_CODE) -> list[Path]:
    """
    The host's own login file(s) of the agent.

    Searches in order:
    1. $CLAUDE_CONFIG_DIR / $CODEX_HOME (if set)
    2. ~/.claude / ~/.codex (Linux/WSL home)
    3. The Windows user's home, when running in WSL
    """
    paths: list[Path] = []
    config_dir = os.environ.get(agent.host_home_env, "").strip()
    if config_dir:
        paths.append(Path(config_dir).expanduser() / agent.login_file)
    paths.append(Path.home() / agent.host_home / agent.login_file)

    # On WSL, also the login of the agent on the Windows side
    win_home = windows_home()
    if win_home:
        paths.append(win_home / agent.host_home / agent.login_file)

    return list(dict.fromkeys(paths))


@dataclass
class _Login:
    """One login file as read, once: its stat, its bytes and their expiry."""

    path: Path
    stat: os.stat_result
    content: bytes
    expires_at: Optional[int]  # None: no tokens (logged out, or not a login at all)

    @property
    def has_tokens(self) -> bool:
        return self.expires_at is not None

    def score(self, now_ms: int) -> tuple[int, int, int]:
        """Higher is better: has tokens, then valid, then latest expiry (valid) or newest mtime (expired)."""
        if not self.has_tokens:
            return (0, 0, self.stat.st_mtime_ns)
        if self.expires_at > now_ms:
            return (1, 1, self.expires_at)
        return (1, 0, self.stat.st_mtime_ns)


def newest_login(candidates: Iterable[Path], agent: LoginOwner = CLAUDE_CODE) -> Optional[Path]:
    """
    The candidate that is a regular file with tokens and is the "best" login.

    Selection priority:
    1. Files with valid (non-expired) tokens, by latest expiresAt
    2. If none are valid, files with tokens (may still have a usable refresh token), by latest mtime
    """
    best = _best([_read(path, agent) for path in candidates])
    return best.path if best else None


def _best(logins: list[Optional["_Login"]]) -> Optional[_Login]:
    now_ms = int(time.time() * 1000)
    with_tokens = [login for login in logins if login is not None and login.has_tokens]
    return max(with_tokens, key=lambda login: login.score(now_ms), default=None)


def adopt_newest_login(shared: Path, candidates: Iterable[Path], agent: LoginOwner = CLAUDE_CODE) -> Optional[Path]:
    """
    Copy the best login among `candidates` over `shared` when it is better than
    the shared one (or the shared one is missing or logged out).

    "Best" means: valid (non-expired) token with latest expiresAt, or if none
    are valid, the newest by mtime that still has tokens.

    Returns:
        The path that was copied, or None when the shared copy was already the best.

    Raises:
        OSError: the copy failed.
    """
    paths = list(dict.fromkeys([*candidates, shared]))
    source = _best([_read(path, agent) for path in paths])
    if source is None or source.path == shared:
        return None
    return source.path if _copy(_shareable(source, agent), shared, agent) else None


def refresh_shared_login(shared: Path, workspaces_dir: Path, agent: LoginOwner = CLAUDE_CODE,
                         host: bool = True) -> Optional[Path]:
    """
    Bring the shared login up to date from every place a login may be: the
    workspaces' copies (`<workspaces_dir>/*/claude-data/.credentials.json`,
    or codex-data/auth.json) and, with `host` (`auth.host_login: share`), the
    host's own login of the agent. Returns the path adopted, or None.

    Raises:
        OSError: the copy failed.
    """
    return adopt_newest_login(shared, [shared, *login_candidates(workspaces_dir, agent, host)], agent)


def login_candidates(workspaces_dir: Path, agent: LoginOwner = CLAUDE_CODE, host: bool = True) -> list[Path]:
    """
    Where a login of the agent may be besides the shared one: the workspaces'
    copies, then (`host`) the host's own.
    """
    candidates: list[Path] = []
    try:
        for entry in sorted(workspaces_dir.iterdir()):
            if entry.is_dir() and not entry.is_symlink():
                candidates.append(entry / agent.data_dir / agent.login_file)
    except OSError:
        pass
    return candidates + (host_login_paths(agent) if host else [])


def other_logins(shared: Path, candidates: Iterable[Path], limit: int, margin_ms: int) -> list[Path]:
    """
    Up to `limit` Claude logins among `candidates` that are not the shared
    one (another access token) and stay valid for `margin_ms` more, the
    latest-expiring first: what is tried when the shared login is refused.
    """
    now_ms = int(time.time() * 1000)
    seen = {_access_token(login.content) for login in [_read(shared)] if login is not None}
    found: list[_Login] = []
    for path in dict.fromkeys(candidates):
        login = _read(path)
        if login is None or not login.expires_at or login.expires_at <= now_ms + margin_ms:
            continue
        token = _access_token(login.content)
        if token is None or token in seen:
            continue
        seen.add(token)
        found.append(login)
    found.sort(key=lambda login: login.expires_at, reverse=True)
    return [login.path for login in found[:limit]]


def _access_token(content: bytes) -> Optional[str]:
    """The access token of a Claude login, which tells two logins apart."""
    try:
        data = json.loads(content)
    except (ValueError, RecursionError):
        return None
    oauth = data.get("claudeAiOauth") if isinstance(data, dict) else None
    token = oauth.get("accessToken") if isinstance(oauth, dict) else None
    return token if isinstance(token, str) and token else None


def adopt_login(shared: Path, source: Path, agent: LoginOwner = CLAUDE_CODE) -> bool:
    """
    Copy `source` over `shared` whatever their expiry, when it holds tokens:
    a login that works replaces one that was refused. True if copied.

    Raises:
        OSError: the copy failed.
    """
    login = _read(source, agent)
    return login is not None and login.has_tokens and _copy(_shareable(login, agent), shared, agent)


def sync_login(shared: Path, local: Path, agent: LoginOwner = CLAUDE_CODE) -> Optional[str]:
    """
    Copy the better of the two files over the other.

    "Better" means: valid (non-expired) token with later expiresAt wins.
    If both are expired or neither has expiresAt, fall back to mtime.
    A file without tokens never replaces one with tokens.

    Returns:
        "to-local", "to-shared", or None when nothing had to be copied.

    Raises:
        OSError: the copy failed.
    """
    shared_login, local_login = _read(shared, agent), _read(local, agent)
    if shared_login is None and local_login is None:
        return None
    if shared_login is None:
        return "to-shared" if _copy(local_login, shared, agent) else None
    if local_login is None:
        return "to-local" if _copy(shared_login, local, agent) else None
    now_ms = int(time.time() * 1000)
    shared_score, local_score = shared_login.score(now_ms), local_login.score(now_ms)
    if shared_score == local_score:
        return None
    if shared_score > local_score:
        return "to-local" if _copy(shared_login, local, agent) else None
    return "to-shared" if _copy(local_login, shared, agent) else None


def has_login(path: Path, agent: LoginOwner = CLAUDE_CODE) -> bool:
    """True if `path` is a regular (non-symlink) login file that holds tokens (or, for Codex, an API key)."""
    login = _read(path, agent)
    return login is not None and login.has_tokens


def _expires_at(content: bytes, agent: LoginOwner = CLAUDE_CODE) -> Optional[int]:
    """
    The expiry (ms) of a file with tokens, or None if logged out / not a
    login. A missing, non-numeric or implausibly distant expiry is 0: the
    file still has tokens, and ranks as expired (by mtime).
    """
    try:
        data = json.loads(content)
    except (ValueError, RecursionError):
        return None
    if agent is CODEX:
        return _codex_expires_at(data)
    if agent is KIRO_LOGIN:
        return _kiro_expires_at(data)
    oauth = data.get("claudeAiOauth") if isinstance(data, dict) else None
    if not isinstance(oauth, dict):
        return None
    if not (oauth.get("accessToken") or oauth.get("refreshToken")):
        return None  # logged out
    value = oauth.get("expiresAt")
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return 0
    if value > time.time() * 1000 + MAX_EXPIRY_AHEAD_MS[CLAUDE_CODE.name]:
        return 0
    return int(value)


def _codex_expires_at(data: object) -> Optional[int]:
    """
    Codex's auth.json: {"OPENAI_API_KEY": ..., "tokens": {"access_token", "refresh_token", ...}, "last_refresh"}.
    The expiry is the access token's `exp` (a JWT, read without checking its
    signature: only the order matters here). An API key has no expiry: 0.
    """
    if not isinstance(data, dict):
        return None
    tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
    access, refresh = tokens.get("access_token"), tokens.get("refresh_token")
    api_key = data.get("OPENAI_API_KEY")
    if not (isinstance(access, str) and access) and not (isinstance(refresh, str) and refresh) \
            and not (isinstance(api_key, str) and api_key):
        return None  # logged out
    if not isinstance(access, str) or access.count(".") != 2:
        return 0
    try:
        payload = access.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        exp = claims.get("exp") if isinstance(claims, dict) else None
    except (ValueError, RecursionError, UnicodeDecodeError):
        return 0
    if not isinstance(exp, (int, float)) or isinstance(exp, bool):
        return 0
    value = int(exp * 1000)
    return 0 if value > time.time() * 1000 + MAX_EXPIRY_AHEAD_MS[CODEX.name] else value


def _kiro_expires_at(data: object) -> Optional[int]:
    """
    Kiro's kiro-auth-token.json: {"accessToken", "refreshToken", "expiresAt"
    (ISO 8601), "authMethod", "provider", "clientIdHash" (IdC), "region"}.
    """
    if not isinstance(data, dict):
        return None
    if not any(isinstance(data.get(key), str) and data.get(key) for key in ("accessToken", "refreshToken")):
        return None  # logged out
    value = data.get("expiresAt")
    try:
        expires = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else None
        ms = int(expires.timestamp() * 1000) if expires and expires.tzinfo else None
    except (ValueError, OverflowError):
        ms = None
    if ms is None or ms > time.time() * 1000 + MAX_EXPIRY_AHEAD_MS[KIRO_LOGIN.name]:
        return 0
    return ms


def _companions(login: _Login, agent: LoginOwner) -> list[str]:
    """
    The files that travel with a login: for Kiro signed in with IAM Identity
    Center, the client registration its token names (`<clientIdHash>.json`),
    which it refreshes with. Nothing else of the SSO cache is ever copied.
    """
    if agent is not KIRO_LOGIN:
        return []
    try:
        data = json.loads(login.content)
    except (ValueError, RecursionError):
        return []
    client = data.get("clientIdHash") if isinstance(data, dict) else None
    return [f"{client}.json"] if isinstance(client, str) and KIRO_CLIENT_HASH.match(client) else []


def _is_registration(content: bytes) -> bool:
    try:
        data = json.loads(content)
    except (ValueError, RecursionError):
        return False
    return isinstance(data, dict) and all(isinstance(data.get(k), str) for k in ("clientId", "clientSecret"))


def _shareable(login: _Login, agent: LoginOwner) -> _Login:
    """
    What of a login goes to the shared copy: all of it, except the host's own
    Claude Code file, which also keeps the host's MCP servers' OAuth tokens
    (`mcpOAuth`) and whatever else Claude Code adds there. Of that file only
    `claudeAiOauth` is the login: the rest never reaches a container.
    """
    if agent is not CLAUDE_CODE or login.path not in host_login_paths(agent):
        return login
    try:
        oauth = json.loads(login.content).get("claudeAiOauth")
    except (ValueError, RecursionError, AttributeError):
        return login  # not a login at all: _expires_at said so, and it was not chosen
    content = json.dumps({"claudeAiOauth": oauth}).encode()
    return _Login(path=login.path, stat=login.stat, content=content, expires_at=login.expires_at)


# --- The agent's login written back to the host (auth.host_login: share) -------------------------

# Claude Code's own call for the account a token belongs to (`/api/oauth/profile`, read in its CLI,
# version 2.1): {"account": {"uuid", "email", ...}, "organization": {...}}.
PROFILE_URL = "https://api.anthropic.com/api/oauth/profile"
# Codex's ChatGPT sign-in: the issuer's OIDC userinfo endpoint (its discovery document's
# `userinfo_endpoint`, read in November 2026), which answers only for a token it issued: {"sub", ...}.
CODEX_USERINFO_URL = "https://auth.openai.com/api/accounts/oauth/userinfo"
CODEX_AUTH_CLAIM = "https://api.openai.com/auth"
PROFILE_TIMEOUT = 10
# A failed check (network, a refusal) is not tried again for the same token before this.
VERIFY_RETRY_SECONDS = 600
# The fields of `claudeAiOauth` written back, with their types: nothing else of the container's file.
OAUTH_FIELDS: dict[str, tuple[type, ...]] = {
    "accessToken": (str,), "refreshToken": (str,), "expiresAt": (int, float), "scopes": (list,),
    "subscriptionType": (str, type(None)), "rateLimitTier": (str, type(None)),
}
MAX_TOKEN_CHARS = 4096


def host_account(login_path: Path) -> Optional[str]:
    """
    The account the host's Claude Code is signed in to, from its own config
    (`oauthAccount.accountUuid` in `.claude.json`: `~/.claude.json` beside
    `~/.claude`, or inside `$CLAUDE_CONFIG_DIR`). A host file, only read.
    """
    folder = login_path.parent
    config = folder.parent / ".claude.json" if folder.name == ".claude" else folder / ".claude.json"
    try:
        if config.is_symlink() or config.stat().st_size > 16 * 1024 * 1024:
            return None
        data = json.loads(config.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    account = data.get("oauthAccount") if isinstance(data, dict) else None
    uuid = account.get("accountUuid") if isinstance(account, dict) else None
    return uuid if isinstance(uuid, str) and uuid else None


def _ask_issuer(url: str, access_token: str, timeout: int) -> Optional[dict[str, Any]]:
    """GET `url` (a fixed https URL of the token's issuer) with the token; its JSON object, or None."""
    import urllib.error
    import urllib.request
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {access_token}",
                                                   "Content-Type": "application/json", "User-Agent": "cactus"})
    try:
        # nosemgrep: dynamic-urllib-use-detected (PROFILE_URL or CODEX_USERINFO_URL, fixed https URLs)
        with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310 (fixed https URLs)
            data = json.loads(response.read(1024 * 1024))
    except (OSError, ValueError, RecursionError, urllib.error.URLError):
        return None
    return data if isinstance(data, dict) else None


def token_account(access_token: str, timeout: int = PROFILE_TIMEOUT) -> Optional[str]:
    """
    The account a Claude access token belongs to, as Anthropic answers for it
    (what Claude Code asks too); None when it cannot be told. The token goes
    to Anthropic only, where it is used anyway.
    """
    data = _ask_issuer(PROFILE_URL, access_token, timeout) or {}
    account = data.get("account")
    uuid = account.get("uuid") if isinstance(account, dict) else None
    return uuid if isinstance(uuid, str) and uuid else None


def _jwt_claims(token: Any) -> dict[str, Any]:
    """A JWT's claims, read without checking its signature: {} when it is not one."""
    if not isinstance(token, str) or token.count(".") != 2:
        return {}
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, RecursionError, UnicodeDecodeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def codex_identity(access_token: str, timeout: int = PROFILE_TIMEOUT) -> Optional[tuple[str, str]]:
    """
    (user, ChatGPT account) a Codex access token belongs to, or None. OpenAI's
    userinfo endpoint answers only for a token its issuer signed (a made-up one
    is refused), and says whose it is; once the token is known to be OpenAI's,
    the account it names in its own claims is OpenAI's word too.
    """
    data = _ask_issuer(CODEX_USERINFO_URL, access_token, timeout) or {}
    claims = _jwt_claims(access_token)
    account = (claims.get(CODEX_AUTH_CLAIM) or {}).get("chatgpt_account_id") \
        if isinstance(claims.get(CODEX_AUTH_CLAIM), dict) else None
    sub = data.get("sub")
    if not (isinstance(sub, str) and sub and sub == claims.get("sub") and isinstance(account, str) and account):
        return None
    return sub, account


def host_codex_identity(content: bytes) -> Optional[tuple[str, str]]:
    """(user, ChatGPT account) the host's own Codex login names: a host file, trusted as it is."""
    try:
        tokens = json.loads(content).get("tokens")
    except (ValueError, RecursionError, AttributeError):
        return None
    if not isinstance(tokens, dict):
        return None
    claims = _jwt_claims(tokens.get("id_token")) or _jwt_claims(tokens.get("access_token"))
    sub, account = claims.get("sub"), tokens.get("account_id")
    return (sub, account) if isinstance(sub, str) and sub and isinstance(account, str) and account else None


def _clean_oauth(content: bytes) -> Optional[dict[str, Any]]:
    """A login's `claudeAiOauth`, its known fields only and each of the right type and size; None otherwise."""
    try:
        oauth = json.loads(content).get("claudeAiOauth")
    except (ValueError, RecursionError, AttributeError):
        return None
    if not isinstance(oauth, dict):
        return None
    clean: dict[str, Any] = {}
    for key, types in OAUTH_FIELDS.items():
        if key not in oauth:
            continue
        value = oauth[key]
        if not isinstance(value, types) or isinstance(value, bool):
            return None
        if isinstance(value, str) and (len(value) > MAX_TOKEN_CHARS or not value.isprintable()):
            return None
        if key == "scopes" and not all(isinstance(s, str) and len(s) < 200 for s in value[:50]):
            return None
        clean[key] = value[:50] if key == "scopes" else value
    if not (clean.get("accessToken") and clean.get("refreshToken") and clean.get("expiresAt")):
        return None
    return clean


CODEX_TOKEN_FIELDS = ("access_token", "refresh_token", "id_token", "account_id")


def _clean_codex(content: bytes) -> Optional[dict[str, Any]]:
    """
    A Codex login's `tokens` (and `last_refresh`), its known fields only, strings of a sensible size; None
    otherwise, and for an API key alone (nothing that refreshes).
    """
    try:
        data = json.loads(content)
    except (ValueError, RecursionError):
        return None
    tokens = data.get("tokens") if isinstance(data, dict) else None
    if not isinstance(tokens, dict):
        return None
    clean: dict[str, Any] = {}
    for key in CODEX_TOKEN_FIELDS:
        value = tokens.get(key)
        if not isinstance(value, str) or not value or len(value) > 3 * MAX_TOKEN_CHARS or not value.isprintable():
            return None
        clean[key] = value
    refreshed = data.get("last_refresh")
    if isinstance(refreshed, str) and len(refreshed) < 64 and refreshed.isprintable():
        clean["last_refresh"] = refreshed
    return clean


class HostLoginWriter:
    """
    Keeps the host's own login of an agent alive while sessions share it
    (`auth.host_login: share`): Claude Code's (`agent` CLAUDE_CODE) or Codex's
    ChatGPT sign-in (CODEX). Kiro's IAM Identity Center tokens need none: its
    refresh token is not single-use (the same one goes on refreshing).

    The shared login started as the host's (adopted from it) or as one made in
    a container. Refresh tokens are single-use: once a container refreshes, the
    host's copy holds a dead refresh token and the host's agent asks to sign in
    again. So when the shared login is newer than the host's, its tokens are
    written back into the host's file, the rest of that file (Claude Code's MCP
    logins, Codex's API key...) left as it was.

    What a container wrote is hostile input, and the host's agent is not
    sandboxed: a container must not be able to sign the host in to another
    account (whose owner would then read the host's conversations). So the
    token is written back only when its issuer says whose it is and that is
    the host's own: Anthropic's profile call against the account in the host's
    `.claude.json`, with no fewer scopes than the host's; OpenAI's userinfo
    against the user and ChatGPT account of the host's own Codex login (and
    Codex's ID token must name them too; its `account_id` is the one checked).
    Only into a host login file that exists and still has tokens, and only
    typed, bounded fields. A check that cannot be made writes nothing.

    What no check covers is the refresh token (checking it would spend it).
    So once a login was written into a host file, a different access token
    found there later (the host's agent refreshed) is asked about too: of
    another account, the host was switched, and nothing more is written into
    that file while this session runs; `alerts` says so, for the user.
    """

    def __init__(self, verify=None, paths=None, agent: Agent = CLAUDE_CODE):
        self.agent = agent
        # Looked up at each call (not bound here), so a test's stand-in for token_account applies.
        default = (lambda token: token_account(token)) if agent is CLAUDE_CODE else (lambda token: codex_identity(token))
        self._verify = verify or default
        self._paths = paths
        # The access token -> (its account, when asked). Kept as it is: this process already holds the tokens it
        # reads (`_confirmed` keeps one per file), and a digest would only add a hash of a secret beside it.
        self._checked: dict[str, tuple[Any, float]] = {}
        # Host files written into: the account confirmed, and the access token now known to be of it.
        self._confirmed: dict[Path, tuple[Any, str]] = {}
        self._switched: set[Path] = set()  # host files found on another account after a write-back
        self._lock = threading.Lock()
        self._busy = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self.notes: list[str] = []
        self.alerts: list[str] = []

    def write_back_soon(self, shared: Path) -> None:
        """write_back on a thread of its own: it may wait on Anthropic, and the session's loop must not."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self.write_back, args=(shared,), name="cactus-host-login",
                                            daemon=True)
            self._thread.start()

    def _clean(self, content: bytes) -> Optional[dict[str, Any]]:
        return _clean_oauth(content) if self.agent is CLAUDE_CODE else _clean_codex(content)

    def _access(self, fields: dict[str, Any]) -> str:
        return fields["accessToken"] if self.agent is CLAUDE_CODE else fields["access_token"]

    def write_back(self, shared: Path) -> list[Path]:
        """Write the shared login into every host login it is newer than; the paths written."""
        with self._busy:  # the thread of write_back_soon and the stop's own call, one at a time
            return self._write_back(shared)

    def _write_back(self, shared: Path) -> list[Path]:
        source = _read(shared, self.agent)
        fields = self._clean(source.content) if source is not None and source.has_tokens else None
        if fields is None:
            return []
        written = []
        now_ms = int(time.time() * 1000)
        for path in self._paths if self._paths is not None else host_login_paths(self.agent):
            if path in self._switched:
                continue
            host = _read(path, self.agent)
            if host is None or not host.has_tokens:
                continue  # no login there to keep alive: none is created, and a sign-out is respected
            host_fields = self._clean(host.content) or {}
            if not self._still_confirmed(path, host_fields) or source.score(now_ms) <= host.score(now_ms):
                continue  # switched to another account (said in `alerts`), or as new as the shared one
            if self.agent is not CLAUDE_CODE and not host_fields:
                continue  # Codex on an API key: nothing there refreshes
            if host_fields and self._access(host_fields) == self._access(fields):
                continue
            if self.agent is CLAUDE_CODE:
                if not set(host_fields.get("scopes") or []) <= set(fields.get("scopes") or []):
                    self._note(f"{path}: the shared login has fewer scopes than the host's; not written back")
                    continue
                account: Any = host_account(path)
                where = "no oauthAccount in .claude.json"
            else:
                account = host_codex_identity(host.content)
                where = "no ChatGPT user and account in its auth.json"
            if account is None:
                self._note(f"{path}: the host's account is not known ({where}); not written back")
                continue
            if not self._same_account(self._access(fields), account):
                continue
            merged = fields
            if self.agent is not CLAUDE_CODE:
                # The ID token is the host Codex's word on whose login it is: it must name the user and
                # account just confirmed, and the account id written is the confirmed one, not the file's.
                claims = _jwt_claims(fields["id_token"])
                auth = claims.get(CODEX_AUTH_CLAIM) if isinstance(claims.get(CODEX_AUTH_CLAIM), dict) else {}
                if claims.get("sub") != account[0] or auth.get("chatgpt_account_id", account[1]) != account[1]:
                    self._note(f"the shared {self.agent.title} login's ID token names another user or account; "
                               f"not written back")
                    continue
                merged = {**fields, "account_id": account[1]}
            if self._merge(path, host, merged):
                self._confirmed[path] = (account, self._access(merged))
                written.append(path)
        return written

    def _identify(self, token: str) -> Any:
        """Whose the token is, as its issuer says (None: it could not tell), asked once per token."""
        done = self._checked.get(token)
        if done is not None and (done[0] is not None or time.time() - done[1] < VERIFY_RETRY_SECONDS):
            return done[0]
        who = self._verify(token)
        self._checked[token] = (who, time.time())
        return who

    def _same_account(self, token: str, account: Any) -> bool:
        same = self._identify(token) == account
        if not same:
            self._note(f"the shared {self.agent.title} login could not be confirmed as the host's account; "
                       f"not written back")
        return same

    def _still_confirmed(self, path: Path, host_fields: dict[str, Any]) -> bool:
        """
        False when a host file this writer wrote into now holds a login of another account: its agent
        refreshed with a refresh token a container paired with a good access token (the one thing the
        checks cannot see). Said once in `alerts`; the file is not written again. An access token whose
        issuer cannot be asked now is asked again later.
        """
        if path not in self._confirmed or not host_fields:
            return True
        account, known = self._confirmed[path]
        token = self._access(host_fields)
        if token == known:
            return True
        who = self._identify(token)
        if who is None:
            return True
        if who == account:
            self._confirmed[path] = (account, token)
            return True
        self._switched.add(path)
        self.alerts.append(
            f"{path} is now signed in to another account than the one confirmed when Cactus wrote a session's "
            f"login into it. Unless you signed in to another account yourself, a session planted that login: "
            f"sign out of {self.agent.title} on this computer and in again, and consider auth.host_login: "
            f"separate. Nothing more is written into that file.")
        return False

    def _merge(self, path: Path, host: _Login, fields: dict[str, Any]) -> bool:
        """The host's file with its tokens replaced, written atomically if unchanged since it was read."""
        try:
            data = json.loads(host.content)
        except (ValueError, RecursionError):
            data = {}
        data = data if isinstance(data, dict) else {}
        if self.agent is CLAUDE_CODE:
            data["claudeAiOauth"] = fields
        else:
            tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
            data["tokens"] = {**tokens, **{k: fields[k] for k in CODEX_TOKEN_FIELDS}}
            if "last_refresh" in fields:
                data["last_refresh"] = fields["last_refresh"]
        current = _read(path, self.agent)
        if current is None or current.content != host.content:
            return False  # the host's agent wrote it meanwhile: its own is the newer
        temp = None
        try:
            fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-", suffix=".tmp")
            with os.fdopen(fd, "wb") as out:
                out.write(json.dumps(data).encode())
            os.chmod(temp, 0o600)
            os.replace(temp, path)
        except OSError as e:
            self._note(f"{path}: cannot be written ({e.strerror or e}); not written back")
            if temp is not None:
                try:
                    os.unlink(temp)
                except OSError:
                    pass
            return False
        return True

    def _note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)


def _read(path: Path, agent: LoginOwner = CLAUDE_CODE) -> Optional[_Login]:
    """
    `path` read once, if it is a regular file (a symlink is not followed, a
    FIFO does not block) of a sensible size; None otherwise.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        before = os.lstat(path)
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        # Windows has no O_NOFOLLOW: what was opened must be what lstat saw.
        if not same_file(before, st) or not stat.S_ISREG(st.st_mode) or st.st_size > MAX_LOGIN_BYTES:
            return None
        chunks, size = [], 0
        while size <= MAX_LOGIN_BYTES:
            chunk = os.read(fd, MAX_LOGIN_BYTES + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        if size > MAX_LOGIN_BYTES:
            return None
    except OSError:
        return None
    finally:
        os.close(fd)
    content = b"".join(chunks)
    return _Login(path=path, stat=st, content=content, expires_at=_expires_at(content, agent))


def _copy(source: _Login, dest: Path, agent: LoginOwner = CLAUDE_CODE) -> bool:
    """
    Atomic copy of the bytes read, keeping the source timestamp, with the
    files that travel with the login (_companions); False if the login's
    content was already the same.
    """
    for name in _companions(source, agent):
        companion = _read(source.path.parent / name, agent)
        if companion is not None and _is_registration(companion.content):
            _write(companion, dest.parent / name)
    return _write(source, dest)


def _write(source: _Login, dest: Path) -> bool:
    """_copy's one file: False, and only the timestamp brought over, when the content was already the same."""
    times = (source.stat.st_atime_ns, source.stat.st_mtime_ns)
    current = _read(dest)
    if current is not None and current.content == source.content:
        # `dest` is in a directory the container writes. Where utime cannot
        # refuse a symlink (Windows), the timestamp is left alone rather than
        # risk setting it on whatever a link swapped in points to.
        if os.utime in os.supports_follow_symlinks:
            os.utime(dest, ns=times, follow_symlinks=False)
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}-", suffix=".tmp")
    try:
        os.write(fd, source.content)
        os.close(fd)
        os.chmod(temp_path, 0o600)
        os.utime(temp_path, ns=times)
        os.replace(temp_path, dest)  # replaces a symlink at `dest` too, never follows it
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    return True
