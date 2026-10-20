# A win-job.sh job on the WSL machine, before the suites: Cursor and Kiro on Windows, from
# their own user installers, each checked with Authenticode before it runs; not signed in, with
# their remote extensions and settings without the trust and welcome prompts. Before the suites:
# the end-to-end suite checks Kiro's way in when Kiro is installed (in WSL through interop, which
# hands WSL the PATH of the Windows process that starts it).
$ProgressPreference = 'SilentlyContinue'
$dl = @{
  cursor = 'https://api2.cursor.sh/updates/download/golden/win32-x64-user/cursor/latest'
  kiro   = (Invoke-RestMethod 'https://prod.download.desktop.kiro.dev/stable/metadata-win32-x64-user-stable.json').releases[0].updateTo.url
}
foreach ($name in $dl.Keys) {
  $exe = "$env:TEMP\$name-setup.exe"
  Invoke-WebRequest -UseBasicParsing $dl[$name] -OutFile $exe
  $sig = Get-AuthenticodeSignature $exe
  "${name}: $($sig.Status) $($sig.SignerCertificate.Subject)"
  if ($sig.Status -ne 'Valid') { throw "$name installer is not validly signed" }
  Start-Process $exe -Wait -ArgumentList '/VERYSILENT', '/NORESTART', '/SUPPRESSMSGBOXES', '/MERGETASKS=!runcode'
}
# Their commands on the user's PATH, which every later job (win-job.sh) starts from.
$bins = "$env:LOCALAPPDATA\Programs\cursor\resources\app\bin", "$env:LOCALAPPDATA\Programs\Kiro\bin"
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
foreach ($bin in $bins) {
  if (($userPath -split ';') -notcontains $bin) { $userPath = "$userPath;$bin".TrimStart(';') }
}
[Environment]::SetEnvironmentVariable('Path', $userPath, 'User')
$env:Path += ';' + ($bins -join ';')
# The remote platform as the docs say to set it, so Remote - SSH asks nothing: Cursor takes no
# wildcard, so the desktop checks' one workspace (~/ws/demo of tester, wsl-agents.ps1) by its host.
foreach ($app in 'Cursor', 'Kiro') {
  New-Item -ItemType Directory -Force "$env:APPDATA\$app\User" | Out-Null
  '{ "security.workspace.trust.enabled": false, "workbench.startupEditor": "none", "telemetry.telemetryLevel": "off", "update.mode": "none", "extensions.autoUpdate": false, "window.restoreWindows": "none", "remote.SSH.remotePlatform": { "cactus-*": "linux", "cactus-24ccd3057f97": "linux" } }' | Set-Content "$env:APPDATA\$app\User\settings.json"
}
cursor --install-extension anysphere.remote-ssh 2>&1 | Select-Object -Last 1   # attach: ssh, the default
cursor --install-extension anysphere.remote-containers 2>&1 | Select-Object -Last 1   # attach: dev-container
cursor --install-extension anysphere.remote-wsl 2>&1 | Select-Object -Last 1   # the sessions in WSL
"cursor $(cursor --version | Select-Object -First 1); kiro $(kiro --version | Select-Object -First 1)"
$global:LASTEXITCODE = [int](-not ((Get-Command cursor -ErrorAction SilentlyContinue) -and (Get-Command kiro -ErrorAction SilentlyContinue)))
