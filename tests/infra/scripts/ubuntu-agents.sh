# A linux-job.sh job, after ubuntu-cactus.sh: the experimental agents and editors (Codex; Cursor, Kiro)
# on a headless desktop (Xvfb + openbox). Cursor and Kiro from their own .deb packages (a throwaway
# machine: their downloads are not verified further), not signed in. For each pair: the editor
# attaches, the agent's extension is installed in the container, and at stop the window closes
# and the container is gone.
set -e
export DEBIAN_FRONTEND=noninteractive
curl -fsSL -o /tmp/cursor.deb "https://api2.cursor.sh/updates/download/golden/linux-x64-deb/cursor/latest"
url=$(curl -fsSL https://prod.download.desktop.kiro.dev/stable/metadata-linux-x64-deb-stable.json | python3 -c \
  "import json,sys; print([r['updateTo']['url'] for r in json.load(sys.stdin)['releases'] if r['updateTo']['url'].endswith('.deb')][0])")
curl -fsSL -o /tmp/kiro.deb "$url"
apt-get install -y -qq /tmp/cursor.deb /tmp/kiro.deb >/dev/null 2>&1
# Ubuntu 24.04 lets only AppArmor-profiled programs use user namespaces, which Electron's sandbox
# needs; the .deb packages bring no profile.
sysctl -qw kernel.apparmor_restrict_unprivileged_userns=0
sudo -u ubuntu -H bash -l <<'JOB'
set +e
pgrep -x Xvfb >/dev/null || { Xvfb :99 -screen 0 1600x1000x24 >/dev/null 2>&1 & sleep 2; }
export DISPLAY=:99
eval "$(dbus-launch --sh-syntax)"
pgrep -x openbox >/dev/null || { openbox >/dev/null 2>&1 & sleep 1; }
for app in Code Cursor Kiro; do
  S="$HOME/.config/$app/User"; mkdir -p "$S"
  echo '{ "security.workspace.trust.enabled": false, "workbench.startupEditor": "none", "telemetry.telemetryLevel": "off", "update.mode": "none", "extensions.autoUpdate": false }' > "$S/settings.json"
done
cursor --install-extension anysphere.remote-containers 2>&1 | tail -1
kiro --install-extension jeanp413.open-remote-ssh 2>&1 | tail -1
echo "cursor $(cursor --version | head -1); kiro $(kiro --version | head -1)"
. ~/venv/bin/activate
mkdir -p ~/ws/demo && cd ~/ws/demo && { [ -d .git ] || { git init -q; echo demo > README.md; git add .; git -c user.name=t -c user.email=t@t commit -qm init; }; }
cd ~
# check <agent> <ide> <window marker> <server dir> <extension prefix>
check() {
  agent=$1 ide=$2 marker=$3 server=$4 ext=$5
  echo "== $agent in $ide"
  pkill -f '/usr/share/code/code' ; pkill -f '/usr/share/cursor/cursor'; pkill -f '/usr/share/kiro/kiro'; sleep 3
  PYTHONUNBUFFERED=1 nohup cactus start --no-aws --yes --agent "$agent" --ide "$ide" ~/ws/demo > ~/start-$agent-$ide.log 2>&1 &
  for i in $(seq 1 120); do wmctrl -l | grep -q "$marker" && break; sleep 5; done
  echo "window: $(wmctrl -l | grep "$marker" | cut -d' ' -f5- | head -1)"
  C=$(docker ps -q --filter label=cactus.workspace | head -1)
  for i in $(seq 1 60); do docker exec -u vscode "$C" sh -c "ls ~/$server/extensions" 2>/dev/null | grep -qi "^$ext" && break; sleep 5; done
  echo "extensions in the container: $(docker exec -u vscode "$C" sh -c "ls ~/$server/extensions" 2>/dev/null | grep -v json | tr '\n' ' ')"
  cactus stop ~/ws/demo | tail -1
  for i in $(seq 1 30); do wmctrl -l | grep -q "$marker" || break; sleep 1; done
  sleep 3
  echo "window gone after ${i}s: $(wmctrl -l | grep -c "$marker") left; containers left: $(docker ps -aq --filter label=cactus.workspace | wc -l)"
  grep -iE "error|warning" ~/start-$agent-$ide.log | head -3
}
check codex vscode "Dev Container" .vscode-server openai.chatgpt
check claude-code cursor "Container" .cursor-server anthropic.claude-code
check codex cursor "Container" .cursor-server openai.chatgpt
check claude-code kiro "SSH:" .kiro-server anthropic.claude-code
pkill -f '/usr/share/cursor/cursor'; pkill -f '/usr/share/kiro/kiro'
JOB
