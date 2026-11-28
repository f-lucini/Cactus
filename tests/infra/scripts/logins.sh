#!/usr/bin/env bash
# The agents' and editors' logins for the test machines, so that the desktop checks and the model
# scenarios run signed in:   logins.sh upload | delete | pack [--access-only]
#
# upload: packs the files found in $CACTUS_TEST_LOGINS (a folder in your home, never in a git
# repository) as a home folder lays them out, uploads it to s3://<bucket>/logins.tgz (deleted by
# `delete`, and with the bucket) and prints nothing. The jobs that install it (ubuntu-logins.sh,
# wsl-logins.ps1) get a presigned URL valid 15 minutes (env.sh, WANT_LOGINS=1).
#   claude-credentials.json   Claude Code's .credentials.json          -> .claude/.credentials.json
#   codex/auth.json           Codex's auth.json                        -> .codex/auth.json
#   kiro/token.json           an AWS SSO-OIDC token (Builder ID or IAM Identity Center), with
#   kiro/client.json          its client registration                  -> .aws/sso/cache/kiro-auth-token.json
#                                                                         and <clientIdHash>.json, as Kiro writes them
#   cursor-home/.config/cursor/auth.json   the Cursor CLI's login       -> .config/cursor/auth.json (the editor
#                                                                         stays signed out: signed in, its first
#                                                                         window is an onboarding nobody can skip here)
# Any of them may be missing. Refresh tokens are single-use for some of them: a machine that
# refreshes one can leave your own copy dead; sign in again then.
#
# pack: the same archive on standard output, with no AWS (scaleway-mac.sh pipes it over SSH). Also
# looks at this computer's own logins (~/.claude, ~/.codex, ~/.aws/sso/cache, ~/.config/cursor,
# and in WSL the same under the Windows home), $CACTUS_TEST_LOGINS being optional; of each login
# the copy whose access token expires last wins. With --access-only the Claude Code and Cursor
# copies lose their refresh tokens, and Codex's gets a placeholder instead (and says it was just
# refreshed, so it does not try): the machine works with the access tokens while they last (Claude Code's: hours) and can
# never spend a refresh token, so this computer stays signed in. Kiro's IAM Identity Center
# refresh token is not single-use (login.py) and stays. What is packed goes to standard error,
# with each access token's expiry, never a token.
here=$(dirname "$0")
case ${1:-} in
  delete) source "$here/env.sh"; aws s3 rm "s3://$BUCKET/logins.tgz" --quiet; exit 0 ;;
  upload) source "$here/env.sh"; src=${CACTUS_TEST_LOGINS:?set CACTUS_TEST_LOGINS to the folder with the logins} ;;
  pack) set -euo pipefail; src=${CACTUS_TEST_LOGINS:-} ;;
  *) echo "usage: logins.sh upload|delete|pack [--access-only]" >&2; exit 2 ;;
esac
access_only=0; [ "${2:-}" = --access-only ] && access_only=1
if [ -n "$src" ] && top=$(git -C "$src" rev-parse --show-toplevel 2>/dev/null); then
  echo "refusing $src: it is inside the git repository $top. Keep the logins in your home." >&2; exit 1
fi
homes=()
if [ "$1" = pack ]; then
  homes=("$HOME")
  # In WSL the agents and Kiro may be signed in on the Windows side (as cactus looks for them: host.py).
  if grep -qi microsoft /proc/version 2>/dev/null; then
    profile=$(wslvar USERPROFILE 2>/dev/null || (cd /mnt/c && cmd.exe /d /c 'echo %USERPROFILE%' 2>/dev/null) | tr -d '\r') || profile=""
    [ -n "$profile" ] && win=$(wslpath -u "$profile" 2>/dev/null) && [ -d "$win" ] && homes+=("$win")
  fi
fi
stage=$(mktemp -d); trap 'rm -rf "$stage" "$stage.tgz"' EXIT; chmod 700 "$stage"
# ${homes[@]+...}: an empty array under set -u is an error in bash 3.2 (macOS), which may run upload.
python3 - "$src" "$stage" "$access_only" ${homes[@]+"${homes[@]}"} >&2 <<'PY'
import base64, hashlib, json, os, shutil, sys, time
from datetime import datetime, timezone
src, out, access_only, homes = sys.argv[1], sys.argv[2], sys.argv[3] == "1", sys.argv[4:]

def put(rel, data, note=""):
    path = os.path.join(out, rel)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f)
    os.chmod(path, 0o600)
    print(f"  {rel}{note}")
def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
def load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None
def jwt_exp(token):
    try:
        part = token.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["exp"])
    except Exception:
        return 0.0
def until(seconds):
    return f" (access token {'expired on' if seconds < time.time() else 'valid until'} {iso(seconds)})" if seconds else ""
def best(candidates, expiry):
    """The readable candidate whose access token expires last: (data, expiry in seconds)."""
    found = [(expiry(d), d) for d in (load(p) for p in candidates if p and os.path.isfile(p)) if d]
    found = [(e, d) for e, d in found if e is not None]
    return max(found, key=lambda x: x[0], default=(None, None))[::-1]

def claude_exp(d):
    o = d.get("claudeAiOauth") if isinstance(d, dict) else None
    return (o.get("expiresAt") or 0) / 1000 if isinstance(o, dict) and (o.get("accessToken") or o.get("refreshToken")) else None
def codex_exp(d):
    t = d.get("tokens") if isinstance(d, dict) else None
    return jwt_exp(t.get("access_token", "")) if isinstance(t, dict) else (0.0 if isinstance(d, dict) and d.get("OPENAI_API_KEY") else None)
def kiro_exp(d):
    try:
        e = d["expiresAt"]
        return e / (1000 if e > 1e11 else 1) if isinstance(e, (int, float)) else datetime.fromisoformat(e.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None
def cursor_exp(d):
    return jwt_exp(d.get("accessToken", "")) if isinstance(d, dict) else None

j = lambda *p: os.path.join(*p) if p[0] else ""
# Claude Code: only its OAuth login, never the rest of the file (its MCP servers' tokens), as login.py.
data, exp = best([j(src, "claude-credentials.json")] + [j(h, ".claude/.credentials.json") for h in homes], claude_exp)
if data:
    oauth = dict(data["claudeAiOauth"])
    if access_only:
        oauth.pop("refreshToken", None)
    put(".claude/.credentials.json", {"claudeAiOauth": oauth}, until(exp))
data, exp = best([j(src, "codex/auth.json")] + [j(h, ".codex/auth.json") for h in homes], codex_exp)
if data:
    if access_only and isinstance(data.get("tokens"), dict):
        # A placeholder, not nothing: Codex, and cactus's copy of the login (login.py), take a Codex
        # login only with all its token fields; spent, it just fails.
        data["tokens"]["refresh_token"] = "access-only-copy"
        data["last_refresh"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    put(".codex/auth.json", data, until(exp))
data, exp = best([j(src, "cursor-home/.config/cursor/auth.json")] + [j(h, ".config/cursor/auth.json") for h in homes], cursor_exp)
if data:
    if access_only:
        data.pop("refreshToken", None)
    put(".config/cursor/auth.json", data, until(exp))

# Kiro: $CACTUS_TEST_LOGINS keeps a token and its client registration (kiro/token.json, client.json),
# turned into Kiro's own files; a home has Kiro's own files already.
kiro = []
token, client = j(src, "kiro/token.json"), j(src, "kiro/client.json")
if token and os.path.isfile(token) and os.path.isfile(client):
    t, c = load(token), load(client)
    # Kiro names the registration by the hash of its start URL (JSON.stringify({startUrl})).
    start = t["startUrl"]
    digest = hashlib.sha1(json.dumps({"startUrl": start}, separators=(",", ":")).encode()).hexdigest()
    builder = "view.awsapps.com/start" in start
    kiro.append((kiro_exp(t) or 0, {
        "accessToken": t["accessToken"], "refreshToken": t["refreshToken"], "expiresAt": iso(kiro_exp(t) or 0),
        "clientIdHash": digest, "authMethod": "IdC", "provider": "BuilderId" if builder else "Enterprise",
        "region": t.get("region", "us-east-1"), **({} if builder else {"startUrl": start})},
        {"clientId": c["clientId"], "clientSecret": c["clientSecret"], "expiresAt": iso(c["clientSecretExpiresAt"])}))
for h in homes:
    t = load(os.path.join(h, ".aws/sso/cache/kiro-auth-token.json"))
    reg = load(os.path.join(h, ".aws/sso/cache", f"{t.get('clientIdHash')}.json")) if isinstance(t, dict) and t.get("clientIdHash") else None
    if isinstance(t, dict) and kiro_exp(t) is not None:
        kiro.append((kiro_exp(t), t, reg))
if kiro:
    exp, t, reg = max(kiro, key=lambda x: x[0])
    put(".aws/sso/cache/kiro-auth-token.json", t, until(exp))
    if reg and t.get("clientIdHash"):
        put(f".aws/sso/cache/{t['clientIdHash']}.json", reg)
PY
# The top-level folders only, not ".": extracting "." would change the home folder's own mode.
(cd "$stage" && ls -A) | tar -czf "$stage.tgz" -C "$stage" -T - && chmod 600 "$stage.tgz"
if [ "$1" = pack ]; then cat "$stage.tgz"; exit 0; fi
aws s3 cp "$stage.tgz" "s3://$BUCKET/logins.tgz" --quiet
