#!/usr/bin/env bash
# The agents' and editors' logins for the test machines, so that the desktop checks and the model
# scenarios run signed in:   logins.sh upload | delete
#
# upload: packs the files found in $CACTUS_TEST_LOGINS (a folder in your home, never in a git
# repository) as a home folder lays them out, uploads it to s3://<bucket>/logins.tgz (deleted by
# `delete`, and with the bucket) and prints nothing. The jobs that install it (ubuntu-logins.sh,
# windows-logins.ps1) get a presigned URL valid 15 minutes (env.sh, WANT_LOGINS=1).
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
source "$(dirname "$0")/env.sh"
src=${CACTUS_TEST_LOGINS:?set CACTUS_TEST_LOGINS to the folder with the logins}
case ${1:-} in
  delete) aws s3 rm "s3://$BUCKET/logins.tgz" --quiet; exit 0 ;;
  upload) ;;
  *) echo "usage: logins.sh upload|delete" >&2; exit 2 ;;
esac
if top=$(git -C "$src" rev-parse --show-toplevel 2>/dev/null); then
  echo "refusing $src: it is inside the git repository $top. Keep the logins in your home." >&2; exit 1
fi
stage=$(mktemp -d); trap 'rm -rf "$stage"' EXIT; chmod 700 "$stage"
python3 - "$src" "$stage" <<'PY'
import hashlib, json, os, shutil, sys
from datetime import datetime, timezone
src, out = sys.argv[1:]
def put(rel, data=None, copy=None):
    path = os.path.join(out, rel)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    if copy:
        shutil.copyfile(copy, path)
    else:
        with open(path, "w") as f:
            json.dump(data, f)
    os.chmod(path, 0o600)
    print("  " + rel)
def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
for name, rel in (("claude-credentials.json", ".claude/.credentials.json"), ("codex/auth.json", ".codex/auth.json"),
                  ("cursor-home/.config/cursor/auth.json", ".config/cursor/auth.json")):
    if os.path.isfile(os.path.join(src, name)):
        put(rel, copy=os.path.join(src, name))
token, client = os.path.join(src, "kiro/token.json"), os.path.join(src, "kiro/client.json")
if os.path.isfile(token) and os.path.isfile(client):
    t, c = json.load(open(token)), json.load(open(client))
    # Kiro names the registration by the hash of its start URL (JSON.stringify({startUrl})).
    start = t["startUrl"]
    digest = hashlib.sha1(json.dumps({"startUrl": start}, separators=(",", ":")).encode()).hexdigest()
    expires = t["expiresAt"] / 1000 if t["expiresAt"] > 1e11 else t["expiresAt"]
    builder = "view.awsapps.com/start" in start
    put(".aws/sso/cache/kiro-auth-token.json", {
        "accessToken": t["accessToken"], "refreshToken": t["refreshToken"], "expiresAt": iso(expires),
        "clientIdHash": digest, "authMethod": "IdC", "provider": "BuilderId" if builder else "Enterprise",
        "region": t.get("region", "us-east-1"), **({} if builder else {"startUrl": start})})
    put(f".aws/sso/cache/{digest}.json", {"clientId": c["clientId"], "clientSecret": c["clientSecret"],
                                          "expiresAt": iso(c["clientSecretExpiresAt"])})
PY
# The top-level folders only, not ".": extracting "." would change the home folder's own mode.
(cd "$stage" && ls -A) | tar -czf "$stage.tgz" -C "$stage" -T - && chmod 600 "$stage.tgz"
aws s3 cp "$stage.tgz" "s3://$BUCKET/logins.tgz" --quiet; rc=$?
rm -f "$stage.tgz"; exit $rc
