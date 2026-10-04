# A linux-job.sh job, after ubuntu-cactus.sh: every agent in every editor (VS Code, Cursor, Kiro)
# on a headless desktop (Xvfb + openbox), with Cursor and Kiro as ubuntu-setup.sh installed them (not
# signed in). Also no agent in Cursor and Kiro (their own AI: the session's hooks for it are in the
# container, no agent's extension), and both agents together in VS Code. For each one: the editor
# attaches, what it needs is in the container, and at stop the window closes and the container is
# gone. One PASS or FAIL line each; the job fails if any failed. Whether the session window's
# extension ran is reported, not checked (Cursor and Kiro not signed in start it late or not at all).
# With the logins installed (TEST_LOGINS, ubuntu-logins.sh): each agent's login, and Kiro's, reach the
# container, and with both agents each one answers a prompt there (agents-prompt.sh: a few tokens).
set -e
sudo -u ubuntu -H env TEST_LOGINS="${TEST_LOGINS:-}" bash -l <<'JOB'
set +e
pgrep -x Xvfb >/dev/null || { Xvfb :99 -screen 0 1600x1000x24 >/dev/null 2>&1 & sleep 2; }
export DISPLAY=:99
eval "$(dbus-launch --sh-syntax)"
pgrep -x openbox >/dev/null || { openbox >/dev/null 2>&1 & sleep 1; }
echo "cursor $(cursor --version | head -1); kiro $(kiro --version | head -1)"
. ~/venv/bin/activate
# Kiro attaches with the Open Remote - SSH build cactus ships (src/editor-extensions).
kiro --install-extension ~/cactus/src/editor-extensions/open-remote-ssh-0.3.3.vsix 2>&1 | tail -1
mkdir -p ~/ws/demo && cd ~/ws/demo && { [ -d .git ] || { git init -q; echo demo > README.md; git add .; git -c user.name=t -c user.email=t@t commit -qm init; }; }
cd ~
# check <agent> <ide> <window marker> <server dir> <expected...>: each expected item is a file in
# the container (an absolute path) or the prefix of an extension that must be there.
# With no agent, neither agent's extension may be.
check() {
  agent=$1 ide=$2 marker=$3 server=$4; shift 4
  if [ -n "$TEST_LOGINS" ]; then
    case ,$agent, in *,claude-code,*) set -- "$@" /home/vscode/.claude/.credentials.json ;; esac
    case ,$agent, in *,codex,*) set -- "$@" /home/vscode/.codex/auth.json ;; esac
    [ "$ide" = kiro ] && set -- "$@" /home/vscode/.aws/sso/cache/kiro-auth-token.json
  fi
  echo "== $agent in $ide"
  pkill -f '/usr/share/code/code' ; pkill -f '/usr/share/cursor/cursor'; pkill -f '/usr/share/kiro/kiro'; sleep 3
  # What the last check left (already counted there) must not be taken for this one's.
  docker ps -aq --filter label=cactus.workspace | xargs -r docker rm -f >/dev/null
  PYTHONUNBUFFERED=1 nohup cactus start -p none --yes --agent "$agent" --ide "$ide" ~/ws/demo > ~/start-$agent-$ide.log 2>&1 &
  [ "$ide" = kiro ] && { trust_kiro 150 & }
  for i in $(seq 1 120); do wmctrl -l | grep -q "$marker" && break; sleep 5; done
  window=$(wmctrl -l | grep "$marker" | cut -d' ' -f5- | head -1)
  echo "window: $window"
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
  if [ -n "$TEST_LOGINS" ] && [ "$agent" = claude-code,codex ]; then
    docker exec -i -u vscode "$C" sh -s "$server" < ~/cactus/tests/infra/scripts/agents-prompt.sh > ~/prompt.log 2>&1
    cat ~/prompt.log
    for a in claude codex; do grep -q "^$a answered" ~/prompt.log || missing="$missing ($a did not answer)"; done
  fi
  extensions=$(docker exec -u vscode "$C" sh -c "ls ~/$server/extensions" 2>/dev/null | grep -v json | tr '\n' ' ')
  echo "extensions in the container: $extensions"
  echo "session window extension ran: $(docker exec -u vscode "$C" sh -c "grep -rls session-window ~/$server/data/logs/ 2>/dev/null | wc -l")"
  cactus stop ~/ws/demo | tail -1
  [ "$ide" = cursor ] && confirm_close "$marker"
  for i in $(seq 1 30); do wmctrl -l | grep -q "$marker" || break; sleep 1; done
  sleep 3
  left=$(wmctrl -l | grep -c "$marker"); containers=$(docker ps -aq --filter label=cactus.workspace | wc -l)
  echo "window gone after ${i}s: $left left; containers left: $containers; missing:${missing:- nothing}"
  grep -iE "error|warning" ~/start-$agent-$ide.log | head -3
  if [ -n "$window" ] && [ -z "$missing" ] && [ "$left" -eq 0 ] && [ "$containers" -eq 0 ]; then
    echo "PASS $agent in $ide"
  else
    echo "FAIL $agent in $ide"; failed=$((failed + 1))
  fi
}
# What the editors ask the user, answered as a user would (xdotool on this desktop): Kiro asks to trust
# the session's SSH host before it connects; Cursor 3 confirms closing its window at stop.
trust_kiro() {  # trust_kiro <seconds>: click "Trust and Connect" in Kiro's dialog (a small window titled "Kiro")
  for i in $(seq 1 "$1"); do
    for w in $(xdotool search --name '^Kiro$' 2>/dev/null); do
      eval "$(xdotool getwindowgeometry --shell "$w")"
      if [ "$HEIGHT" -lt 400 ]; then
        xdotool mousemove --sync $((X + WIDTH * 3 / 4)) $((Y + HEIGHT - 17)) click 1; echo "answered Kiro's trust prompt"; return
      fi
    done
    sleep 2
  done
}
confirm_close() {  # confirm_close <marker>: Enter on Cursor's "Close this window?" when the window is still there
  sleep 3
  for w in $(xdotool search --name "$1" 2>/dev/null); do
    xdotool windowactivate --sync "$w" key Return 2>/dev/null && echo "confirmed closing the window"
  done
}
failed=0
check claude-code vscode "Dev Container" .vscode-server anthropic.claude-code
check codex vscode "Dev Container" .vscode-server openai.chatgpt
check claude-code cursor "Container" .cursor-server anthropic.claude-code
check codex cursor "Container" .cursor-server openai.chatgpt
check claude-code kiro "SSH:" .kiro-server anthropic.claude-code
check codex kiro "SSH:" .kiro-server openai.chatgpt
check none cursor "Container" .cursor-server /etc/cursor/hooks.json
check none kiro "SSH:" .kiro-server /home/vscode/.kiro/hooks/cactus.json
check claude-code,codex vscode "Dev Container" .vscode-server anthropic.claude-code openai.chatgpt
pkill -f '/usr/share/cursor/cursor'; pkill -f '/usr/share/kiro/kiro'
echo "desktop checks failed: $failed"
[ "$failed" -eq 0 ]
JOB
