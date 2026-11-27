# A linux-job.sh job, after ubuntu-cactus.sh: every agent in every editor (VS Code, Cursor, Kiro)
# on a headless desktop (Xvfb + openbox), with Cursor and Kiro as ubuntu-setup.sh installed them (not
# signed in). Every editor attaches over SSH (the default); VS Code and Cursor once more with their
# Dev Containers (--ide NAME,attach=dev-container). An SSH agent with a throwaway key runs on this desktop:
# over SSH it must not reach the container; with Dev Containers, whether it does is reported. Also no agent in Cursor and Kiro (their own AI: the session's hooks for it are in the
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
# Kiro attaches with Open Remote - SSH from Open VSX (0.4.0 or later: --force updates an earlier one).
kiro --install-extension jeanp413.open-remote-ssh --force 2>&1 | tail -1
# The editors inherit this agent from cactus start, as a user's desktop session would hand it to them.
eval "$(ssh-agent -s)" >/dev/null
rm -f ~/.ssh/desktop-check ~/.ssh/desktop-check.pub; mkdir -p ~/.ssh
ssh-keygen -q -t ed25519 -N "" -C desktop-check -f ~/.ssh/desktop-check && ssh-add -q ~/.ssh/desktop-check
# Whether the host's SSH agent reached the container: a forwarded socket, or SSH_AUTH_SOCK in a process there.
agent_in() {
  docker exec -u vscode "$1" sh -c 'n=$(ls /tmp 2>/dev/null | grep -c ssh-auth); for e in /proc/[0-9]*/environ; do tr "\0" "\n" < "$e" 2>/dev/null; done | grep -q "^SSH_AUTH_SOCK=." && n=$((n + 1)); echo $n' 2>/dev/null || echo 0
}
mkdir -p ~/ws/demo && cd ~/ws/demo && { [ -d .git ] || { git init -q; echo demo > README.md; git add .; git -c user.name=t -c user.email=t@t commit -qm init; }; }
cd ~
# check <agent> <ide>[/<attach>] <window marker> <server dir> <expected...>: each expected item is a
# file in the container (an absolute path) or the prefix of an extension that must be there.
# With no agent, neither agent's extension may be.
check() {
  attach=ssh; case $2 in */*) attach=${2#*/} ;; esac
  agent=$1 ide=${2%/*} marker=$3 server=$4; shift 4
  if [ -n "$TEST_LOGINS" ]; then
    case ,$agent, in *,claude-code,*) set -- "$@" /home/vscode/.claude/.credentials.json ;; esac
    case ,$agent, in *,codex,*) set -- "$@" /home/vscode/.codex/auth.json ;; esac
    [ "$ide" = kiro ] && set -- "$@" /home/vscode/.aws/sso/cache/kiro-auth-token.json
  fi
  echo "== $agent in $ide ($attach)"
  pkill -f '/usr/share/code/code' ; pkill -f '/usr/share/cursor/cursor'; pkill -f '/usr/share/kiro/kiro'; sleep 3
  # A window the last check left (Cursor's, still asking to close) must not be taken for this one's.
  for w in $(wmctrl -l | grep -E 'SSH:|Container' | cut -d' ' -f1); do wmctrl -ic "$w"; done; sleep 1
  # What the last check left (already counted there) must not be taken for this one's.
  docker ps -aq --filter label=cactus.workspace | xargs -r docker rm -f >/dev/null
  PYTHONUNBUFFERED=1 nohup cactus start -p none --yes --agent "$agent" --ide "$ide,attach=$attach" ~/ws/demo > ~/start-$agent-$ide.log 2>&1 &
  trusting=""; [ "$ide" = kiro ] && { trust_kiro 150 & trusting=$!; }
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
  sleep 5
  forwarded=$(agent_in "$C")
  echo "host SSH agent in the container: $forwarded"
  [ "$attach" = ssh ] && [ "$forwarded" != 0 ] && missing="$missing (the host's SSH agent reached the container)"
  extensions=$(docker exec -u vscode "$C" sh -c "ls ~/$server/extensions" 2>/dev/null | grep -v json | tr '\n' ' ')
  echo "extensions in the container: $extensions"
  # The stop closes the window through the session window's extension: give it the minute a session
  # stays open at least (Cursor and Kiro not signed in start it late), as a user's window would have.
  ran=0
  for i in $(seq 1 12); do
    ran=$(docker exec -u vscode "$C" sh -c "grep -rls session-window ~/$server/data/logs/ 2>/dev/null | wc -l")
    [ "${ran:-0}" -gt 0 ] && break; sleep 5
  done
  echo "session window extension ran: $ran"
  [ -n "$trusting" ] && kill "$trusting" 2>/dev/null
  cactus stop ~/ws/demo | tail -1
  for i in $(seq 1 30); do
    wmctrl -l | grep -q "$marker" || break
    # Cursor 3 asks before closing a window: answered for as long as the window is there.
    [ "$ide" = cursor ] && [ $((i % 5)) -eq 3 ] && confirm_close "$marker"
    sleep 1
  done
  sleep 3
  left=$(wmctrl -l | grep -c "$marker"); containers=$(docker ps -aq --filter label=cactus.workspace | wc -l)
  echo "window gone after ${i}s: $left left; containers left: $containers; missing:${missing:- nothing}"
  grep -iE "error|warning" ~/start-$agent-$ide.log | head -3
  if [ -n "$window" ] && [ -z "$missing" ] && [ "$left" -eq 0 ] && [ "$containers" -eq 0 ]; then
    echo "PASS $agent in $ide ($attach)"
  else
    echo "FAIL $agent in $ide ($attach)"; failed=$((failed + 1))
    echo "windows now:"; wmctrl -l | cut -d' ' -f5- | sed 's/^/  /'
  fi
}
# What the editors ask the user, answered as a user would (xdotool on this desktop): Kiro asks to trust
# the session's SSH host before it connects, then (Open Remote - SSH 0.6 or later, which reads known_hosts
# files and not StrictHostKeyChecking) to accept the container's host key; Cursor 3 confirms closing its
# window at stop.
# Not ended by the window's title: a window Kiro restores names the SSH host before it has connected. The
# check stops it before the session's stop.
trust_kiro() {  # trust_kiro <rounds>: the affirmative button of each small dialog titled "Kiro", both prompts at most
  local answered=0
  for i in $(seq 1 "$1"); do
    [ "$answered" -ge 2 ] && return
    for w in $(xdotool search --name '^Kiro$' 2>/dev/null); do
      eval "$(xdotool getwindowgeometry --shell "$w")"
      [ "$HEIGHT" -gt 100 ] && [ "$HEIGHT" -lt 400 ] || continue   # not the main window, nor Electron's 10x10 one
      # "Trust and Connect", "Connect": the right one of the two buttons at the bottom. Placed relative to the
      # window: under openbox, getwindowgeometry's position counts the title bar twice, and a click from it
      # lands below the dialog.
      xdotool windowactivate --sync "$w" 2>/dev/null
      xdotool mousemove --window "$w" --sync $((WIDTH * 3 / 4)) $((HEIGHT - 17)) click 1
      answered=$((answered + 1)); echo "answered Kiro's prompt ($answered)"
      sleep 3
    done
    sleep 2
  done
}
confirm_close() {  # confirm_close <marker>: Enter on Cursor's "Close this window?" when the window is still there
  for w in $(xdotool search --name "$1" 2>/dev/null); do
    xdotool windowactivate --sync "$w" key Return 2>/dev/null && echo "confirmed closing the window"
  done
}
failed=0
# Each editor's own window: "SSH:" alone would take one editor's leftover window for another's.
check claude-code vscode "SSH:.*Visual Studio Code" .vscode-server anthropic.claude-code
check codex vscode "SSH:.*Visual Studio Code" .vscode-server openai.chatgpt
check claude-code cursor "SSH:.*Cursor" .cursor-server anthropic.claude-code
check codex cursor "SSH:.*Cursor" .cursor-server openai.chatgpt
check claude-code kiro "SSH:.*Kiro" .kiro-server anthropic.claude-code
check codex kiro "SSH:.*Kiro" .kiro-server openai.chatgpt
check none cursor "SSH:.*Cursor" .cursor-server /etc/cursor/hooks.json
check none kiro "SSH:.*Kiro" .kiro-server /home/vscode/.kiro/hooks/cactus.json
check claude-code,codex vscode "SSH:.*Visual Studio Code" .vscode-server anthropic.claude-code openai.chatgpt
check claude-code vscode/dev-container "Dev Container" .vscode-server anthropic.claude-code
check claude-code cursor/dev-container "Container" .cursor-server anthropic.claude-code
pkill -f '/usr/share/cursor/cursor'; pkill -f '/usr/share/kiro/kiro'
ssh-agent -k >/dev/null
echo "desktop checks failed: $failed"
[ "$failed" -eq 0 ]
JOB
