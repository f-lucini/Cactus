#!/usr/bin/env bash
# Ubuntu 24.04 test machine, a linux-job.sh job as root ($CODE_URL: the working tree). What a user
# installs comes from install.sh, as the user `ubuntu` with its sudo, the way the guide says: git,
# Python, the AWS CLI, Docker Engine (and `ubuntu` in the docker group), VS Code and the editors'
# attach extensions; install.sh --check for each editor must then find nothing missing. The rest is
# the tests' own: Node 22 + Dev Containers CLI (the extension's tests and Kiro's way in), Cursor and
# Kiro (before the suites: the end-to-end suite checks Kiro's way in when Kiro is installed), and a
# headless desktop (Xvfb + openbox) for the GUI checks.
set -e
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq ca-certificates curl gnupg \
  xvfb dbus-x11 xdg-utils wmctrl x11-utils xdotool openbox imagemagick >/dev/null
curl -fsSL https://deb.nodesource.com/setup_22.x | bash - >/dev/null && apt-get install -y -qq nodejs >/dev/null
npm install -g @devcontainers/cli >/dev/null 2>&1
# Cursor and Kiro from their own .deb packages (a throwaway machine: their downloads are not verified
# further), not signed in, with their remote extensions.
curl -fsSL -o /tmp/cursor.deb "https://api2.cursor.sh/updates/download/golden/linux-x64-deb/cursor/latest"
url=$(curl -fsSL https://prod.download.desktop.kiro.dev/stable/metadata-linux-x64-deb-stable.json | python3 -c \
  "import json,sys; print([r['updateTo']['url'] for r in json.load(sys.stdin)['releases'] if r['updateTo']['url'].endswith('.deb')][0])")
curl -fsSL -o /tmp/kiro.deb "$url"
apt-get install -y -qq /tmp/cursor.deb /tmp/kiro.deb >/dev/null 2>&1
# Ubuntu 24.04 lets only AppArmor-profiled programs use user namespaces, which Electron's sandbox
# needs; the .deb packages bring no profile.
echo 'kernel.apparmor_restrict_unprivileged_userns = 0' > /etc/sysctl.d/60-electron-userns.conf
sysctl -qw kernel.apparmor_restrict_unprivileged_userns=0
sudo -u ubuntu -H bash -c '
for app in Code Cursor Kiro; do
  S="$HOME/.config/$app/User"; mkdir -p "$S"
  echo "{ \"security.workspace.trust.enabled\": false, \"workbench.startupEditor\": \"none\", \"telemetry.telemetryLevel\": \"off\", \"update.mode\": \"none\", \"extensions.autoUpdate\": false, \"window.restoreWindows\": \"none\" }" > "$S/settings.json"
done
# No keyring on this desktop: a signed-in editor would ask, in a dialog nobody answers, how to keep its secrets.
for dir in .vscode .cursor .kiro; do
  mkdir -p "$HOME/$dir"; echo "{ \"password-store\": \"basic\" }" > "$HOME/$dir/argv.json"
done
'
# install.sh, from the working tree, kept apart from ~/cactus (the suites replace that one).
sudo -u ubuntu -H env CODE_URL="$CODE_URL" bash -l <<'INSTALL'
set -e
rm -rf ~/cactus-install && mkdir -p ~/cactus-install && cd ~/cactus-install && curl -fsSL "$CODE_URL" | tar -xz
for ide in vscode cursor kiro; do ./install.sh --yes --ide "$ide" > ~/install-$ide.log 2>&1 || true; done
# The desktop checks attach VS Code and Cursor with their Dev Containers too (--attach dev-container).
for ide in vscode cursor; do ./install.sh --yes --ide "$ide" --attach dev-container > ~/install-$ide-dc.log 2>&1 || true; done
INSTALL
# A new session, as a new terminal: the docker group and ~/.local/bin, which the install added, apply.
for check in "vscode ssh" "cursor ssh" "kiro ssh" "vscode dev-container" "cursor dev-container"; do
  set -- $check
  sudo -u ubuntu -H bash -lc "cd ~/cactus-install && ./install.sh --check --ide $1 --attach $2 > ~/check-$1-$2.log 2>&1" || {
    echo "install.sh --check --ide $1 --attach $2:"; cat ~ubuntu/check-$1-$2.log
    echo "install.sh --yes --ide $1:"; grep -v -e '^Reading database' -e '^ *$' ~ubuntu/install-$1.log | tail -60; exit 1; }
done
echo "install.sh: nothing missing for vscode, cursor, kiro, over SSH and with Dev Containers"
# Chromium's libraries for the Web UI tests (the browser itself is installed per user by test-suite.sh).
npx -y playwright install-deps chromium >/dev/null 2>&1
lsb_release -ds; docker --version; node --version; devcontainer --version; sudo -u ubuntu -H bash -lc 'aws --version' 
# As `ubuntu`: the editors refuse to start as root, even for --version.
sudo -u ubuntu -H bash -c 'echo "code $(code --version | head -1); cursor $(cursor --version | head -1); kiro $(kiro --version | head -1)"'
