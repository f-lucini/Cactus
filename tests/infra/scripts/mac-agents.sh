# A mac-job.sh (or scaleway-mac.sh) job, after mac-cactus.sh: every agent in every editor (VS Code,
# Cursor, Kiro), with Cursor and Kiro as mac-install.sh installed them (not signed in). Also no agent
# in Cursor and Kiro (their own AI: the session's hooks for it are in the container, no agent's
# extension), and both agents together in VS Code. For each one: the editor attaches, what it needs
# is in the container, and at stop the window closes and the container is gone. One PASS or FAIL
# line each; the job fails if any failed. Whether the session window's extension ran is reported.
# With the logins installed (TEST_LOGINS), each agent's login, and Kiro's, reach the container, and
# with both agents each one answers a prompt there (agents-prompt.sh: a few tokens).
# A Scaleway Mac set up before mac-install.sh installed them: set it up again (scaleway-mac.sh setup).
command -v cursor >/dev/null && command -v kiro >/dev/null || { echo "FAIL: Cursor or Kiro is not installed (mac-install.sh)"; exit 1; }
cursor --version | head -1; kiro --version | head -1

# shellcheck source=/dev/null

. ~/venv/bin/activate
# Kiro attaches with Open Remote - SSH from Open VSX (0.4.0 or later: --force updates an earlier one).
kiro --install-extension jeanp413.open-remote-ssh --force 2>&1 | tail -1
# An SSH agent with a throwaway key, as a user's: over SSH it must not reach the container; with Dev
# Containers, whether it does is reported.
eval "$(ssh-agent -s)" >/dev/null
rm -f ~/.ssh/desktop-check ~/.ssh/desktop-check.pub; mkdir -p ~/.ssh
ssh-keygen -q -t ed25519 -N "" -C desktop-check -f ~/.ssh/desktop-check && ssh-add -q ~/.ssh/desktop-check
# Kiro asks twice before it attaches: to trust the session's SSH host, then (Open Remote - SSH 0.6, whose
# default ssh2 backend ignores the StrictHostKeyChecking cactus writes) to accept the container's host
# key. On Ubuntu and Windows the checks click the answers; macOS lets nothing click without an
# Accessibility permission nobody can give here. So the answers are given beforehand, as a user's
# "remember" would keep them: the session's host in Kiro's trusted remote authorities (its global
# storage, written while Kiro is closed), and unknown host keys accepted (accept-new).
kiro_host="ssh-remote+cactus-$(python -c 'import os, sys; from cactus.devcontainer import workspace_hash; print(workspace_hash(os.path.realpath(sys.argv[1])))' ~/ws/demo)"
kiro_answers() {
  local dir="$HOME/Library/Application Support/Kiro/User"
  mkdir -p "$dir/globalStorage"
  sqlite3 "$dir/globalStorage/state.vscdb" "CREATE TABLE IF NOT EXISTS ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB);
    INSERT OR REPLACE INTO ItemTable (key, value) VALUES ('workbench.remote.trustedAuthorities', '[\"$kiro_host\"]');"
  python - "$dir/settings.json" <<'PY'
import json, sys
try:
    settings = json.load(open(sys.argv[1]))
except (OSError, ValueError):
    settings = {}
settings["remote.SSH.verifyUnknownHosts"] = "accept"
json.dump(settings, open(sys.argv[1], "w"), indent=1)
PY
}
# Cursor 3 asks "close this window?" when the session's stop closes it (Ubuntu's checks press Return): the
# answer its "don't ask again" keeps, in its global storage, written while Cursor is closed.
cursor_answers() {
  python - "$HOME/Library/Application Support/Cursor/User/globalStorage/state.vscdb" <<'PY'
import json, sqlite3, sys
key = "src.vs.platform.reactivestorage.browser.reactiveStorageServiceImpl.persistentStorage.applicationUser"
db = sqlite3.connect(sys.argv[1])
db.execute("CREATE TABLE IF NOT EXISTS ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
row = db.execute("SELECT value FROM ItemTable WHERE key = ?", (key,)).fetchone()
data = json.loads(row[0]) if row else {}
data.setdefault("dialogDontAskAgainPreferences", {})["closeWindowConfirmation"] = "close"
db.execute("INSERT OR REPLACE INTO ItemTable (key, value) VALUES (?, ?)", (key, json.dumps(data)))
db.commit()
PY
}
agent_in() {
  docker exec -u vscode "$1" sh -c 'n=$(ls /tmp 2>/dev/null | grep -c ssh-auth); for e in /proc/[0-9]*/environ; do tr "\0" "\n" < "$e" 2>/dev/null; done | grep -q "^SSH_AUTH_SOCK=." && n=$((n + 1)); echo $n' 2>/dev/null || echo 0
}
# check <agent> <ide>[/<attach>] <cli> <window marker> <server dir> <expected...>: each expected item is a
# file in the container (an absolute path) or the prefix of an extension that must be there. With
# no agent, neither agent's extension may be.
check() {
  attach=ssh; case $2 in */*) attach=${2#*/} ;; esac
  agent=$1 ide=${2%/*} cli=$3 marker=$4 server=$5; shift 5
  # With the logins installed (TEST_LOGINS: scaleway-mac.sh logins), each one must reach the container.
  if [ -n "${TEST_LOGINS:-}" ]; then
    case ,$agent, in *,claude-code,*) set -- "$@" /home/vscode/.claude/.credentials.json ;; esac
    case ,$agent, in *,codex,*) set -- "$@" /home/vscode/.codex/auth.json ;; esac
    [ "$ide" = kiro ] && set -- "$@" /home/vscode/.aws/sso/cache/kiro-auth-token.json
  fi
  echo "== $agent in $ide ($attach)"
  pkill -f "Visual Studio Code.app/Contents/MacOS" ; pkill -f "Cursor.app/Contents/MacOS"; pkill -f "Kiro.app/Contents/MacOS"; sleep 3
  [ "$ide" = kiro ] && kiro_answers
  [ "$ide" = cursor ] && cursor_answers
  # What the last check left (already counted there) must not be taken for this one's.
  docker ps -aq --filter label=cactus.workspace | xargs docker rm -f >/dev/null 2>&1
  PYTHONUNBUFFERED=1 nohup cactus start -p none --yes --agent "$agent" --ide "$ide,attach=$attach" ~/ws/demo > ~/start-$agent-$ide.log 2>&1 &
  for i in $(seq 1 120); do "$cli" --status 2>/dev/null | grep -q "$marker" && break; sleep 5; done
  attached=$("$cli" --status 2>/dev/null | grep -o "\[${marker}[^]]*\]" | head -1)
  echo "attached: $attached"
  # The container, which may come up after a window (one the editor restored, or still attaching).
  for i in $(seq 1 60); do C=$(docker ps -q --filter label=cactus.workspace | head -1); [ -n "$C" ] && break; sleep 5; done
  missing=""
  for want in "$@"; do
    case $want in
      /*) test="test -e $want" ;;
      *) test="ls ~/$server/extensions | grep -qi '^$want'" ;;
    esac
    for i in $(seq 1 60); do docker exec -u vscode "$C" sh -c "$test" 2>/dev/null && break; sleep 5; done
    docker exec -u vscode "$C" sh -c "$test" 2>/dev/null || missing="$missing $want"
  done
  if [ "$agent" = none ]; then
    for i in $(seq 1 60); do docker exec -u vscode "$C" sh -c "test -e ~/$server/extensions/extensions.json" 2>/dev/null && break; sleep 5; done
    sleep 10
    docker exec -u vscode "$C" sh -c "ls ~/$server/extensions" 2>/dev/null | grep -qiE '^(anthropic\.claude-code|openai\.chatgpt)' \
      && missing="$missing (an agent's extension is there)"
  fi
  # Signed in, both agents answer one prompt each from their extension's own CLI (a few tokens).
  if [ -n "${TEST_LOGINS:-}" ] && [ "$agent" = claude-code,codex ]; then
    docker exec -i -u vscode "$C" sh -s "$server" < ~/cactus/tests/infra/scripts/agents-prompt.sh > ~/prompt.log 2>&1
    cat ~/prompt.log
    for a in claude codex; do grep -q "^$a answered" ~/prompt.log || missing="$missing ($a did not answer)"; done
  fi
  sleep 5
  forwarded=$(agent_in "$C")
  echo "host SSH agent in the container: $forwarded"
  [ "$attach" = ssh ] && [ "$forwarded" != 0 ] && missing="$missing (the host's SSH agent reached the container)"
  extensions=$(docker exec -u vscode "$C" sh -c "ls ~/$server/extensions" 2>/dev/null | grep -v json | tr '\n' ' ')
  echo "extensions in the container: $extensions"
  for i in $(seq 1 60); do docker exec -u vscode "$C" sh -c "grep -rqs session-window ~/$server/data/logs/" 2>/dev/null && break; sleep 5; done
  echo "session window extension ran: $(docker exec -u vscode "$C" sh -c "grep -rls session-window ~/$server/data/logs/ | wc -l" 2>/dev/null)"
  cactus stop ~/ws/demo | tail -1
  for i in $(seq 1 30); do "$cli" --status 2>/dev/null | grep -q "$marker" || break; sleep 1; done
  sleep 5
  left=$("$cli" --status 2>/dev/null | grep -c "$marker"); containers=$(docker ps -aq --filter label=cactus.workspace | wc -l | tr -d ' ')
  echo "window gone after ${i}s: $left left; containers left: $containers; missing:${missing:- nothing}"
  tail -5 ~/start-$agent-$ide.log
  if [ -n "$attached" ] && [ -z "$missing" ] && [ "$left" -eq 0 ] && [ "$containers" -eq 0 ]; then
    result="PASS $agent in $ide ($attach)"
  else
    result="FAIL $agent in $ide ($attach)"; failed=$((failed + 1))
  fi
  # "-> " here, the lines full-run.sh reads all together at the end: only the job log's tail comes back.
  echo "-> $result"; results="$results$result
"
}
failed=0; results=""
check claude-code vscode code "SSH:" .vscode-server anthropic.claude-code
check codex vscode code "SSH:" .vscode-server openai.chatgpt
check claude-code cursor cursor "SSH:" .cursor-server anthropic.claude-code
check codex cursor cursor "SSH:" .cursor-server openai.chatgpt
check claude-code kiro kiro "SSH:" .kiro-server anthropic.claude-code
check codex kiro kiro "SSH:" .kiro-server openai.chatgpt
check none cursor cursor "SSH:" .cursor-server /etc/cursor/hooks.json
check none kiro kiro "SSH:" .kiro-server /home/vscode/.kiro/hooks/cactus.json
check claude-code,codex vscode code "SSH:" .vscode-server anthropic.claude-code openai.chatgpt
check claude-code vscode/dev-container code "Dev Container" .vscode-server anthropic.claude-code
check claude-code cursor/dev-container cursor "Container" .cursor-server anthropic.claude-code
pkill -f "Cursor.app/Contents/MacOS"; pkill -f "Kiro.app/Contents/MacOS"
ssh-agent -k >/dev/null
printf '%s' "$results"
echo "desktop checks failed: $failed"
[ "$failed" -eq 0 ]
