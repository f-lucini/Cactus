# A win-job.sh job, after windows-cactus.ps1: the experimental agents and editors (Codex; Cursor, Kiro)
# as tester in their desktop session. Cursor and Kiro from their own user installers, each checked
# with Authenticode before it runs; not signed in. For each pair: the editor attaches, the agent's
# extension is installed in the container, and at stop the window closes and the container is gone.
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
$env:Path += ";$env:LOCALAPPDATA\Programs\cursor\resources\app\bin;$env:LOCALAPPDATA\Programs\Kiro\bin"
foreach ($app in 'Cursor', 'Kiro') {
  New-Item -ItemType Directory -Force "$env:APPDATA\$app\User" | Out-Null
  '{ "security.workspace.trust.enabled": false, "workbench.startupEditor": "none", "telemetry.telemetryLevel": "off", "update.mode": "none", "extensions.autoUpdate": false }' | Set-Content "$env:APPDATA\$app\User\settings.json"
}
cursor --install-extension anysphere.remote-containers 2>&1 | Select-Object -Last 1
kiro --install-extension jeanp413.open-remote-ssh 2>&1 | Select-Object -Last 1
"cursor $(cursor --version | Select-Object -First 1); kiro $(kiro --version | Select-Object -First 1)"

$ws = "$HOME\ws\demo"
if (-not (Test-Path "$ws\.git")) {
  New-Item -ItemType Directory -Force $ws | Out-Null
  git -C $ws init -q; 'demo' | Set-Content "$ws\README.md"; git -C $ws add .; git -C $ws -c user.name=t -c user.email=t@t commit -qm init
}
$cactus = "$HOME\venv\Scripts\cactus.exe"
function Titles($proc) { Get-Process $proc -ErrorAction SilentlyContinue | Where-Object MainWindowTitle | ForEach-Object MainWindowTitle }
function Check($agent, $ide, $proc, $marker, $server, $ext) {
  "== $agent in $ide"
  Get-Process Code, Cursor, Kiro -ErrorAction SilentlyContinue | Stop-Process -Force; Start-Sleep 3
  $log = "$HOME\start-$agent-$ide.log"
  $p = Start-Process $cactus -PassThru -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError "$log.err" `
       -ArgumentList 'start', '-p', 'none', '--yes', '--agent', $agent, '--ide', $ide, $ws
  for ($i = 0; $i -lt 120; $i++) { if (Titles $proc | Select-String -SimpleMatch $marker) { break }; Start-Sleep 5 }
  "window: $(Titles $proc | Select-String -SimpleMatch $marker | Select-Object -First 1)"
  $c = docker ps -q --filter label=cactus.workspace | Select-Object -First 1
  for ($i = 0; $i -lt 60; $i++) { if ((docker exec -u vscode $c sh -c "ls ~/$server/extensions" 2>$null) -match "^$ext") { break }; Start-Sleep 5 }
  "extensions in the container: $((docker exec -u vscode $c sh -c "ls ~/$server/extensions" 2>$null) -join ' ')"
  & $cactus stop $ws | Select-Object -Last 1
  for ($i = 0; $i -lt 30; $i++) { if (-not (Titles $proc | Select-String -SimpleMatch $marker)) { break }; Start-Sleep 1 }
  Start-Sleep 5
  "window gone after ${i}s: $(@(Titles $proc | Select-String -SimpleMatch $marker).Count) left; containers left: $(@(docker ps -aq --filter label=cactus.workspace).Count)"
  Get-Content $log, "$log.err" -ErrorAction SilentlyContinue | Select-String -Pattern 'error|warning' | Select-Object -First 3
}
Check codex vscode Code 'Dev Container' .vscode-server openai.chatgpt
Check claude-code cursor Cursor 'Container' .cursor-server anthropic.claude-code
Check claude-code kiro Kiro 'SSH:' .kiro-server anthropic.claude-code
Get-Process Cursor, Kiro -ErrorAction SilentlyContinue | Stop-Process -Force
