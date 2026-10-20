# A win-job.sh job on the WSL machine (after windows-setup.ps1, the reboot and
# windows-setup-2.ps1): as tester, an Ubuntu 24.04 WSL 2 distribution of tester's own, set up as
# the guide says for "From a WSL shell": systemd, then install.sh as that user (git, Python, the AWS
# CLI, Docker Engine and the docker group, VS Code's Dev Containers extension on Windows), whose
# --check must then find nothing missing; plus what the tests need inside (Node + Dev Containers
# CLI, Xvfb and the libraries of Chromium and of VS Code's extension host). On Windows: VS Code's
# WSL extension, the user settings without the trust and welcome prompts.
# Imported from Ubuntu's WSL root file system, checked against its SHA256SUMS: an imported
# distribution has no first-run prompt asking for a user, which nobody could answer here.
$ErrorActionPreference = 'Stop'
$distro = 'Ubuntu-24.04'
$base = 'https://cloud-images.ubuntu.com/wsl/releases/24.04/current'
$file = 'ubuntu-noble-wsl-amd64-wsl.rootfs.tar.gz'
if (-not ((wsl.exe --list --quiet) -replace "`0", '' | Select-String -SimpleMatch -Quiet $distro)) {
  Invoke-WebRequest -UseBasicParsing "$base/$file" -OutFile "$env:TEMP\$file"
  # As a file: Windows PowerShell returns a body it does not take for text as bytes, not a string.
  Invoke-WebRequest -UseBasicParsing "$base/SHA256SUMS" -OutFile "$env:TEMP\SHA256SUMS"
  $sums = Get-Content -Raw "$env:TEMP\SHA256SUMS"
  $want = ($sums -split "`n" | Where-Object { $_ -match [regex]::Escape($file) } | ForEach-Object { ($_ -split '\s+')[0] })
  $got = (Get-FileHash "$env:TEMP\$file" -Algorithm SHA256).Hash.ToLower()
  if (-not $want -or $got -ne $want.ToLower()) { throw "$file does not match SHA256SUMS ($got)" }
  New-Item -ItemType Directory -Force "$HOME\wsl\$distro" | Out-Null
  wsl.exe --import $distro "$HOME\wsl\$distro" "$env:TEMP\$file" --version 2
  Remove-Item "$env:TEMP\$file", "$env:TEMP\SHA256SUMS"
}
wsl.exe --set-default $distro
# From here on, native commands: in a job (as-tester.py, all output redirected) Windows PowerShell
# turns their first line on stderr into an error, which 'Stop' would make fatal. Exit codes decide.
$ErrorActionPreference = 'Continue'

# As root inside: the user `tester` (passwordless sudo: a throwaway machine), systemd and the
# tests' own tools. Line endings: the script crosses to Linux through a file.
$setup = @'
set -e
export DEBIAN_FRONTEND=noninteractive
id tester >/dev/null 2>&1 || useradd -m -s /bin/bash tester
echo 'tester ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/tester
printf '[boot]\nsystemd=true\n[user]\ndefault=tester\n' > /etc/wsl.conf
apt-get update -qq
apt-get install -y -qq ca-certificates curl gnupg xvfb dbus-x11 \
  libnss3 libgtk-3-0t64 libxss1 libasound2t64 libgbm1 libsecret-1-0 libxkbfile1 libatk-bridge2.0-0t64 libdrm2 >/dev/null
curl -fsSL https://deb.nodesource.com/setup_22.x | bash - >/dev/null && apt-get install -y -qq nodejs >/dev/null
npm install -g @devcontainers/cli >/dev/null 2>&1
npx -y playwright install-deps chromium >/dev/null 2>&1
'@
$setup -replace "`r", '' | Set-Content -Encoding ascii -NoNewline C:\tests\wsl-setup.sh
wsl.exe -d $distro -u root -- bash /mnt/c/tests/wsl-setup.sh
if ($LASTEXITCODE -ne 0) { throw "the setup inside $distro failed (exit $LASTEXITCODE)" }
# systemd and the default user take effect at the distribution's next start.
wsl.exe --terminate $distro

# The instance role's credentials for WSL (the AWS scenarios' profile, see test-suite.sh): the
# instance metadata answers IMDSv2 one hop away only, and WSL is one hop behind Windows, as a
# container is behind the host. Windows reads them and hands them over as credential_process.
@'
$h = @{ 'X-aws-ec2-metadata-token' = (Invoke-RestMethod -Method Put -Uri http://169.254.169.254/latest/api/token -Headers @{ 'X-aws-ec2-metadata-token-ttl-seconds' = '300' }) }
$base = 'http://169.254.169.254/latest/meta-data/iam/security-credentials/'
$c = Invoke-RestMethod -Uri ($base + (Invoke-RestMethod -Uri $base -Headers $h)) -Headers $h
$expires = if ($c.Expiration -is [datetime]) { $c.Expiration.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ') } else { $c.Expiration }
@{ Version = 1; AccessKeyId = $c.AccessKeyId; SecretAccessKey = $c.SecretAccessKey; SessionToken = $c.Token; Expiration = $expires } | ConvertTo-Json -Compress
'@ | Set-Content -Encoding ascii C:\tests\imds-credentials.ps1

code --install-extension ms-vscode-remote.remote-wsl 2>&1 | Select-Object -Last 1
New-Item -ItemType Directory -Force "$env:APPDATA\Code\User" | Out-Null
'{ "workbench.startupEditor": "none", "security.workspace.trust.enabled": false, "telemetry.telemetryLevel": "off", "update.mode": "none", "extensions.autoUpdate": false, "window.restoreWindows": "none", "remote.SSH.remotePlatform": { "cactus-*": "linux" } }' |
  Set-Content "$env:APPDATA\Code\User\settings.json"

# What a user installs, with install.sh as tester (passwordless sudo), from the working tree; then
# --check in a fresh start of the distribution, where the docker group and ~/.local/bin apply.
("export CODE_URL='$CODE_URL'`n" + @'
set -e
rm -rf ~/cactus-install && mkdir -p ~/cactus-install && cd ~/cactus-install && curl -fsSL "$CODE_URL" | tar -xz
./install.sh --yes --ide vscode > ~/install-vscode.log 2>&1 || true
./install.sh --yes --ide vscode --attach dev-container > ~/install-vscode-dc.log 2>&1 || true
'@) -replace "`r", '' | Set-Content -Encoding ascii -NoNewline C:\tests\wsl-install.sh
wsl.exe -d $distro -- bash -l /mnt/c/tests/wsl-install.sh
Remove-Item C:\tests\wsl-install.sh
wsl.exe --terminate $distro
wsl.exe -d $distro -- bash -lc 'cd ~/cactus-install && ./install.sh --check --ide vscode && ./install.sh --check --ide vscode --attach dev-container || { tail -40 ~/install-vscode.log; exit 1; }'
$installed = $LASTEXITCODE
wsl.exe -d $distro -- bash -lc 'systemctl is-active docker; docker version --format "docker {{.Server.Version}}"; id -nG; lsb_release -ds; node --version; devcontainer --version; aws --version'
$global:LASTEXITCODE = [int]($LASTEXITCODE -ne 0 -or $installed -ne 0)
