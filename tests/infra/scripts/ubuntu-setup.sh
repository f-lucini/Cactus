#!/usr/bin/env bash
# Ubuntu 24.04 test machine, run as root through run.sh: Docker Engine, Node + Dev Containers CLI,
# AWS CLI, VS Code with Dev Containers, and a headless desktop (Xvfb + openbox) for the GUI checks.
# The user `ubuntu` is the one the tests run as (docker group).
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
# Chromium's libraries for the Web UI tests (the browser itself is installed per user by test-suite.sh).
npx -y playwright install-deps chromium >/dev/null 2>&1
lsb_release -ds; docker --version; node --version; devcontainer --version; code --version | head -1
