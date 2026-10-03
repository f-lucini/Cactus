# As tester, ELEVATED (as-tester.py --elevated; win-job.sh runs jobs non-elevated, so run this one
# with: as-tester.py windows-podman.ps1 --elevated > w.ps1; run.sh <id> windows w.ps1).
# The Podman MSI installs per user and on Windows Server is refused (1625) unless elevated.
$p = Start-Process msiexec.exe -Wait -PassThru -ArgumentList '/i','C:\setup\podman.msi','/qn','/norestart'
"podman msi exit $($p.ExitCode)"
$env:Path += ";$env:LOCALAPPDATA\Programs\Podman"
podman machine init --rootful 2>&1 | Select-Object -Last 2
podman machine start 2>&1 | Select-Object -Last 2
docker version --format '{{.Server.Version}} {{.Server.Os}}' 2>&1
code --install-extension ms-vscode-remote.remote-containers 2>&1 | Select-Object -Last 1
npm install -g @devcontainers/cli 2>&1 | Select-Object -Last 1
# As wsl-setup.ps1 and windows-editors.ps1: no window restored from the last session (the desktop checks
# would take it for the new one).
'{ "workbench.startupEditor": "none", "security.workspace.trust.enabled": false, "telemetry.telemetryLevel": "off", "update.mode": "none", "extensions.autoUpdate": false, "window.restoreWindows": "none" }' | Set-Content "$env:APPDATA\Code\User\settings.json"
