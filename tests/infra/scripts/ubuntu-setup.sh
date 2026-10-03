#!/usr/bin/env bash
# Ubuntu 24.04 test machine, run as root through run.sh: Docker Engine, Node + Dev Containers CLI,
# AWS CLI, VS Code with Dev Containers, Cursor and Kiro (before the suites: the end-to-end suite
# checks Kiro's way in when Kiro is installed), and a headless desktop (Xvfb + openbox) for the GUI
# checks. The user `ubuntu` is the one the tests run as (docker group).
set -e
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq ca-certificates curl gnupg python3-venv python3-pip unzip git \
  xvfb dbus-x11 xdg-utils wmctrl x11-utils xdotool openbox imagemagick >/dev/null
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable" \
  > /etc/apt/sources.list.d/docker.list
curl -fsSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor -o /etc/apt/keyrings/packages.microsoft.gpg
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/packages.microsoft.gpg] https://packages.microsoft.com/repos/code stable main" \
  > /etc/apt/sources.list.d/vscode.list
apt-get update -qq && apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin code >/dev/null
usermod -aG docker ubuntu
curl -fsSL https://deb.nodesource.com/setup_22.x | bash - >/dev/null && apt-get install -y -qq nodejs >/dev/null
npm install -g @devcontainers/cli >/dev/null 2>&1
curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip" -o /tmp/awscli.zip
unzip -q -o /tmp/awscli.zip -d /tmp && /tmp/aws/install --update >/dev/null
sudo -u ubuntu -H code --install-extension ms-vscode-remote.remote-containers >/dev/null 2>&1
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
cursor --install-extension anysphere.remote-containers >/dev/null 2>&1
kiro --install-extension jeanp413.open-remote-ssh >/dev/null 2>&1'
# Chromium's libraries for the Web UI tests (the browser itself is installed per user by test-suite.sh).
npx -y playwright install-deps chromium >/dev/null 2>&1
lsb_release -ds; docker --version; node --version; devcontainer --version
# As `ubuntu`: the editors refuse to start as root, even for --version.
sudo -u ubuntu -H bash -c 'echo "code $(code --version | head -1); cursor $(cursor --version | head -1); kiro $(kiro --version | head -1)"'
