# A mac-job.sh job, after mac-cactus.sh: the experimental agents and editors (Codex; Cursor, Kiro).
# For each pair: the editor attaches, the agent's extension is installed in the container, and at
# stop the window closes and the container is gone. Cursor and Kiro are not signed in.
set -x
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_INSTALL_CLEANUP=1
brew install --cask cursor kiro 2>&1 | tail -2
xattr -dr com.apple.quarantine /Applications/Cursor.app /Applications/Kiro.app
export PATH="$PATH:/Applications/Cursor.app/Contents/Resources/app/bin:/Applications/Kiro.app/Contents/Resources/app/bin"
set +x
for app in Cursor Kiro; do
  S="$HOME/Library/Application Support/$app/User"; mkdir -p "$S"
  cat > "$S/settings.json" <<'J'
{ "security.workspace.trust.enabled": false, "workbench.startupEditor": "none", "telemetry.telemetryLevel": "off",
  "update.mode": "none", "extensions.autoUpdate": false }
J
done
cursor --install-extension anysphere.remote-containers 2>&1 | tail -1
kiro --install-extension jeanp413.open-remote-ssh 2>&1 | tail -1
cursor --version | head -1; kiro --version | head -1

. ~/venv/bin/activate
# check <agent> <ide> <cli> <window marker> <server dir> <extension prefix>
check() {
  agent=$1 ide=$2 cli=$3 marker=$4 server=$5 ext=$6
  echo "== $agent in $ide"
  pkill -f "Visual Studio Code.app/Contents/MacOS" ; pkill -f "Cursor.app/Contents/MacOS"; pkill -f "Kiro.app/Contents/MacOS"; sleep 3
  PYTHONUNBUFFERED=1 nohup cactus start --no-aws --yes --agent "$agent" --ide "$ide" ~/ws/demo > ~/start-$agent-$ide.log 2>&1 &
  for i in $(seq 1 120); do "$cli" --status 2>/dev/null | grep -q "$marker" && break; sleep 5; done
  echo "attached: $("$cli" --status 2>/dev/null | grep -o "\[$marker[^]]*\]" | head -1)"
  C=$(docker ps -q --filter label=cactus.workspace)
  for i in $(seq 1 60); do docker exec -u vscode "$C" sh -c "ls ~/$server/extensions" 2>/dev/null | grep -q "^$ext" && break; sleep 5; done
  echo "extensions in the container: $(docker exec -u vscode "$C" sh -c "ls ~/$server/extensions" 2>/dev/null | grep -v json | tr '\n' ' ')"
  for i in $(seq 1 60); do docker exec -u vscode "$C" sh -c "grep -rqs session-window ~/$server/data/logs/" 2>/dev/null && break; sleep 5; done
  echo "session window extension ran: $(docker exec -u vscode "$C" sh -c "grep -rls session-window ~/$server/data/logs/ | wc -l" 2>/dev/null)"
  cactus stop ~/ws/demo | tail -1
  for i in $(seq 1 30); do "$cli" --status 2>/dev/null | grep -q "$marker" || break; sleep 1; done
  sleep 5
  echo "window gone after ${i}s: $("$cli" --status 2>/dev/null | grep -c "$marker") left; containers left: $(docker ps -aq --filter label=cactus.workspace | wc -l | tr -d ' ')"
  tail -5 ~/start-$agent-$ide.log
}
check codex vscode code "Dev Container" .vscode-server openai.chatgpt
check claude-code cursor cursor "Container" .cursor-server anthropic.claude-code
check codex cursor cursor "Container" .cursor-server openai.chatgpt
check claude-code kiro kiro "SSH:" .kiro-server anthropic.claude-code
check codex kiro kiro "SSH:" .kiro-server openai.chatgpt
pkill -f "Cursor.app/Contents/MacOS"; pkill -f "Kiro.app/Contents/MacOS"
