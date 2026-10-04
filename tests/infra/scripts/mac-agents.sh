# A mac-job.sh (or scaleway-mac.sh) job, after mac-cactus.sh: every agent in every editor (VS Code,
# Cursor, Kiro), with Cursor and Kiro as mac-install.sh installed them (not signed in). Also no agent
# in Cursor and Kiro (their own AI: the session's hooks for it are in the container, no agent's
# extension), and both agents together in VS Code. For each one: the editor attaches, what it needs
# is in the container, and at stop the window closes and the container is gone. One PASS or FAIL
# line each; the job fails if any failed. Whether the session window's extension ran is reported.
# A Scaleway Mac set up before mac-install.sh installed them: set it up again (scaleway-mac.sh setup).
command -v cursor >/dev/null && command -v kiro >/dev/null || { echo "FAIL: Cursor or Kiro is not installed (mac-install.sh)"; exit 1; }
cursor --version | head -1; kiro --version | head -1

# shellcheck source=/dev/null

. ~/venv/bin/activate
# Kiro attaches with the Open Remote - SSH build cactus ships (src/editor-extensions).
kiro --install-extension ~/cactus/src/editor-extensions/open-remote-ssh-0.3.3.vsix 2>&1 | tail -1
# check <agent> <ide> <cli> <window marker> <server dir> <expected...>: each expected item is a
# file in the container (an absolute path) or the prefix of an extension that must be there. With
# no agent, neither agent's extension may be.
check() {
  agent=$1 ide=$2 cli=$3 marker=$4 server=$5; shift 5
  echo "== $agent in $ide"
  pkill -f "Visual Studio Code.app/Contents/MacOS" ; pkill -f "Cursor.app/Contents/MacOS"; pkill -f "Kiro.app/Contents/MacOS"; sleep 3
  # What the last check left (already counted there) must not be taken for this one's.
  docker ps -aq --filter label=cactus.workspace | xargs docker rm -f >/dev/null 2>&1
  PYTHONUNBUFFERED=1 nohup cactus start -p none --yes --agent "$agent" --ide "$ide" ~/ws/demo > ~/start-$agent-$ide.log 2>&1 &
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
    echo "PASS $agent in $ide"
  else
    echo "FAIL $agent in $ide"; failed=$((failed + 1))
  fi
}
failed=0
check claude-code vscode code "Dev Container" .vscode-server anthropic.claude-code
check codex vscode code "Dev Container" .vscode-server openai.chatgpt
check claude-code cursor cursor "Container" .cursor-server anthropic.claude-code
check codex cursor cursor "Container" .cursor-server openai.chatgpt
check claude-code kiro kiro "SSH:" .kiro-server anthropic.claude-code
check codex kiro kiro "SSH:" .kiro-server openai.chatgpt
check none cursor cursor "Container" .cursor-server /etc/cursor/hooks.json
check none kiro kiro "SSH:" .kiro-server /home/vscode/.kiro/hooks/cactus.json
check claude-code,codex vscode code "Dev Container" .vscode-server anthropic.claude-code openai.chatgpt
pkill -f "Cursor.app/Contents/MacOS"; pkill -f "Kiro.app/Contents/MacOS"
echo "desktop checks failed: $failed"
[ "$failed" -eq 0 ]
