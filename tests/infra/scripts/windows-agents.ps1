# A win-job.sh job, after windows-cactus.ps1 (native Windows) or wsl-cactus.ps1 (WSL machine,
# with $WSL = 1 set before it by wsl-agents.ps1): every agent in every editor, as tester in their
# desktop session. Cursor and Kiro from their own user installers, each checked with Authenticode
# before it runs; not signed in. For each pair: the editor attaches, the agent's extension is
# installed in the container, at stop the window closes and the container is gone. One PASS or
# FAIL line per pair; the job fails if any pair failed.
$ProgressPreference = 'SilentlyContinue'
$onWsl = [bool](Get-Variable -Name WSL -ValueOnly -ErrorAction SilentlyContinue)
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
$env:Path += ";$env:LOCALAPPDATA\Programs\cursor\resources\app\bin;$env:LOCALAPPDATA\Programs\Kiro\bin"
foreach ($app in 'Cursor', 'Kiro') {
  New-Item -ItemType Directory -Force "$env:APPDATA\$app\User" | Out-Null
  '{ "security.workspace.trust.enabled": false, "workbench.startupEditor": "none", "telemetry.telemetryLevel": "off", "update.mode": "none", "extensions.autoUpdate": false, "window.restoreWindows": "none" }' | Set-Content "$env:APPDATA\$app\User\settings.json"
}
cursor --install-extension anysphere.remote-containers 2>&1 | Select-Object -Last 1
kiro --install-extension jeanp413.open-remote-ssh 2>&1 | Select-Object -Last 1
if ($onWsl) { cursor --install-extension anysphere.remote-wsl 2>&1 | Select-Object -Last 1 }
"cursor $(cursor --version | Select-Object -First 1); kiro $(kiro --version | Select-Object -First 1)"

# Where cactus, docker and the workspace live: Windows itself, or the WSL Ubuntu (its tools
# reached with wsl.exe; Windows programs, the editors among them, are on its PATH through interop).
if ($onWsl) {
  function Host-Run { wsl.exe -d Ubuntu-24.04 -- @args }
  $ws = '/home/tester/ws/demo'
  $cactus = '/home/tester/venv/bin/cactus'
  wsl.exe -d Ubuntu-24.04 -- bash -lc 'mkdir -p ~/ws/demo && cd ~/ws/demo && { [ -d .git ] || { git init -q; echo demo > README.md; git add .; git -c user.name=t -c user.email=t@t commit -qm init; }; }'
} else {
  function Host-Run { $exe, $rest = $args; & $exe @rest }
  $ws = "$HOME\ws\demo"
  $cactus = "$HOME\venv\Scripts\cactus.exe"
  if (-not (Test-Path "$ws\.git")) {
    New-Item -ItemType Directory -Force $ws | Out-Null
    git -C $ws init -q; 'demo' | Set-Content "$ws\README.md"; git -C $ws add .; git -C $ws -c user.name=t -c user.email=t@t commit -qm init
  }
}
function Titles($proc) { Get-Process $proc -ErrorAction SilentlyContinue | Where-Object MainWindowTitle | ForEach-Object MainWindowTitle }
$failed = 0
function Check($agent, $ide, $proc, $marker, $server, $ext) {
  "== $agent in $ide"
  Get-Process Code, Cursor, Kiro -ErrorAction SilentlyContinue | Stop-Process -Force; Start-Sleep 3
  $log = "$HOME\start-$agent-$ide.log"
  $startArgs = 'start', '-p', 'none', '--yes', '--agent', $agent, '--ide', $ide, $ws
  if ($onWsl) { $exe = 'wsl.exe'; $startArgs = @('-d', 'Ubuntu-24.04', '--', $cactus) + $startArgs } else { $exe = $cactus }
  Start-Process $exe -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError "$log.err" -ArgumentList $startArgs | Out-Null
  $window = $null
  for ($i = 0; $i -lt 120 -and -not $window; $i++) { $window = Titles $proc | Select-String -SimpleMatch $marker | Select-Object -First 1; if (-not $window) { Start-Sleep 5 } }
  "window: $window"
  $c = Host-Run docker ps -q --filter label=cactus.workspace | Select-Object -First 1
  $extensions = ''
  for ($i = 0; $i -lt 60; $i++) {
    $extensions = (Host-Run docker exec -u vscode $c sh -c "ls ~/$server/extensions" 2>$null) -join ' '
    if ($extensions -match "(^| )$ext") { break }; Start-Sleep 5
  }
  "extensions in the container: $extensions"
  Host-Run $cactus stop $ws | Select-Object -Last 1
  for ($i = 0; $i -lt 30; $i++) { if (-not (Titles $proc | Select-String -SimpleMatch $marker)) { break }; Start-Sleep 1 }
  Start-Sleep 5
  $left = @(Titles $proc | Select-String -SimpleMatch $marker).Count
  $containers = @(Host-Run docker ps -aq --filter label=cactus.workspace).Count
  "window gone after ${i}s: $left left; containers left: $containers"
  Get-Content $log, "$log.err" -ErrorAction SilentlyContinue | Select-String -Pattern 'error|warning' | Select-Object -First 3
  if ($window -and $extensions -match "(^| )$ext" -and $left -eq 0 -and $containers -eq 0) { "PASS $agent in $ide" }
  else { "FAIL $agent in $ide"; $script:failed++ }
}
Check claude-code vscode Code 'Dev Container' .vscode-server anthropic.claude-code
Check codex vscode Code 'Dev Container' .vscode-server openai.chatgpt
Check claude-code cursor Cursor 'Container' .cursor-server anthropic.claude-code
Check codex cursor Cursor 'Container' .cursor-server openai.chatgpt
Check claude-code kiro Kiro 'SSH:' .kiro-server anthropic.claude-code
Check codex kiro Kiro 'SSH:' .kiro-server openai.chatgpt
Get-Process Code, Cursor, Kiro -ErrorAction SilentlyContinue | Stop-Process -Force
"desktop checks failed: $failed"
$global:LASTEXITCODE = [int]($failed -gt 0)
