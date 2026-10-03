# A mac-job.sh job: colima and the Docker CLI, Python, Node + Dev Containers CLI, VS Code with
# Dev Containers, Cursor and Kiro (not signed in; before the suites: the end-to-end suite checks
# Kiro's way in when Kiro is installed), each with settings without the trust and welcome prompts,
# all with Homebrew; starts colima.
set -x
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_INSTALL_CLEANUP=1
grep -q 'brew shellenv' ~/.zprofile 2>/dev/null || echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
brew update --quiet >/dev/null 2>&1
brew install colima docker python@3.13 node awscli 2>&1 | tail -2   # awscli: results up with the instance role
brew install --cask visual-studio-code cursor kiro 2>&1 | tail -1
xattr -dr com.apple.quarantine "/Applications/Visual Studio Code.app" /Applications/Cursor.app /Applications/Kiro.app
# Their commands on every job's PATH (Homebrew's), as `code` is.
ln -sf /Applications/Cursor.app/Contents/Resources/app/bin/cursor "$(brew --prefix)/bin/cursor"
ln -sf /Applications/Kiro.app/Contents/Resources/app/bin/kiro "$(brew --prefix)/bin/kiro"
npm install -g @devcontainers/cli >/dev/null 2>&1
colima start --vm-type vz --mount-type virtiofs --cpu 4 --memory 8 --disk 80 2>&1 | tail -3
for app in Code Cursor Kiro; do
  S="$HOME/Library/Application Support/$app/User"; mkdir -p "$S"
  cat > "$S/settings.json" <<'J'
{ "security.workspace.trust.enabled": false, "workbench.startupEditor": "none", "telemetry.telemetryLevel": "off",
  "update.mode": "none", "extensions.autoUpdate": false, "window.restoreWindows": "none" }
J
done
code --install-extension ms-vscode-remote.remote-containers 2>&1 | tail -1
cursor --install-extension anysphere.remote-containers 2>&1 | tail -1
kiro --install-extension jeanp413.open-remote-ssh 2>&1 | tail -1
sw_vers -productVersion; colima version | head -1; docker version --format 'docker {{.Client.Version}} / engine {{.Server.Version}}'
code --version | head -1; cursor --version | head -1; kiro --version | head -1; python3.13 --version; node --version; devcontainer --version
