# A win-job.sh job, after windows-cactus.ps1 (native Windows) or wsl-cactus.ps1 (WSL machine,
# with $WSL = 1 set before it by wsl-agents.ps1): every agent in every editor, as tester in their
# desktop session, with Cursor and Kiro as windows-editors.ps1 installed them (not signed in). Also
# no agent in Cursor and Kiro (their own AI: the session's hooks for it are in the container, no
# agent's extension), and both agents together in VS Code. For each one: the editor attaches, what
# it needs is in the container, at stop the window closes and the container is gone. One PASS or
# FAIL line each; the job fails if any failed. Whether the session window's extension ran is reported.
# With the logins installed ($TEST_LOGINS, windows-logins.ps1): each agent's login, and Kiro's, reach
# the container, and with both agents each one answers a prompt there (agents-prompt.sh: a few tokens).
$ProgressPreference = 'SilentlyContinue'
$onWsl = [bool](Get-Variable -Name WSL -ValueOnly -ErrorAction SilentlyContinue)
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
if ($TEST_LOGINS) {
  # The prompt script goes into the container as base64 on the command line: no quoting to survive.
  Invoke-WebRequest -UseBasicParsing $CODE_URL -OutFile "$HOME\code.tgz"
  tar -xzf "$HOME\code.tgz" -C $HOME tests/infra/scripts/agents-prompt.sh
  $promptB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes("$HOME\tests\infra\scripts\agents-prompt.sh"))
  Remove-Item -Recurse -Force "$HOME\code.tgz", "$HOME\tests"
}
function Titles($proc) { Get-Process $proc -ErrorAction SilentlyContinue | Where-Object MainWindowTitle | ForEach-Object MainWindowTitle }
$global:failed = 0
# Check <agent> <ide> <process> <window marker> <server dir> <expected...>: each expected item is a
# file in the container (an absolute path) or the prefix of an extension that must be there. With
# no agent, neither agent's extension may be. Each command reaches the container without a shell
# pipe: through wsl.exe, a pipe would run on the WSL side of docker exec, not in the container.
function Extensions($c, $server) { (Host-Run docker exec -u vscode $c sh -c "ls ~/$server/extensions" 2>$null) -join ' ' }
function Check($agent, $ide, $proc, $marker, $server) {
  $expected = @($args)
  if ($TEST_LOGINS) {
    if (",$agent," -like '*,claude-code,*') { $expected += '/home/vscode/.claude/.credentials.json' }
    if (",$agent," -like '*,codex,*') { $expected += '/home/vscode/.codex/auth.json' }
    if ($ide -eq 'kiro') { $expected += '/home/vscode/.aws/sso/cache/kiro-auth-token.json' }
  }
  "== $agent in $ide"
  Get-Process Code, Cursor, Kiro -ErrorAction SilentlyContinue | Stop-Process -Force; Start-Sleep 3
  # What the last check left (already counted there) must not be taken for this one's.
  foreach ($old in @(Host-Run docker ps -aq --filter label=cactus.workspace)) { Host-Run docker rm -f $old | Out-Null }
  $log = "$HOME\start-$agent-$ide.log"
  $startArgs = 'start', '-p', 'none', '--yes', '--agent', $agent, '--ide', $ide, $ws
  if ($onWsl) { $exe = 'wsl.exe'; $startArgs = @('-d', 'Ubuntu-24.04', '--', $cactus) + $startArgs } else { $exe = $cactus }
  Start-Process $exe -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError "$log.err" -ArgumentList $startArgs | Out-Null
  $window = $null
  for ($i = 0; $i -lt 120 -and -not $window; $i++) { $window = Titles $proc | Select-String -SimpleMatch $marker | Select-Object -First 1; if (-not $window) { Start-Sleep 5 } }
  "window: $window"
  # The container, which may come up after a window (one the editor restored, or still attaching).
  $c = $null
  for ($i = 0; $i -lt 60 -and -not $c; $i++) {
    $c = Host-Run docker ps -q --filter label=cactus.workspace | Select-Object -First 1
    if (-not $c) { Start-Sleep 5 }
  }
  $missing = @()
  foreach ($want in $expected) {
    $found = $false
    for ($i = 0; $i -lt 60 -and -not $found; $i++) {
      if ($want.StartsWith('/')) { Host-Run docker exec -u vscode $c test -e $want 2>$null; $found = $LASTEXITCODE -eq 0 }
      else { $found = (Extensions $c $server) -match "(^| )$([regex]::Escape($want))" }
      if (-not $found) { Start-Sleep 5 }
    }
    if (-not $found) { $missing += $want }
  }
  if ($agent -eq 'none') {
    for ($i = 0; $i -lt 60; $i++) {
      Host-Run docker exec -u vscode $c test -e "/home/vscode/$server/extensions/extensions.json" 2>$null
      if ($LASTEXITCODE -eq 0) { break }; Start-Sleep 5
    }
    Start-Sleep 10
    if ((Extensions $c $server) -match '(^| )(anthropic\.claude-code|openai\.chatgpt)') { $missing += "(an agent's extension is there)" }
  }
  if ($TEST_LOGINS -and $agent -eq 'claude-code,codex') {
    $answers = Host-Run docker exec -u vscode $c sh -c "echo $promptB64 | base64 -d > /tmp/agents-prompt.sh; sh /tmp/agents-prompt.sh $server" 2>&1
    $answers
    foreach ($a in 'claude', 'codex') { if (-not ($answers | Select-String -Pattern "^$a answered")) { $missing += "($a did not answer)" } }
  }
  "extensions in the container: $(Extensions $c $server)"
  $ran = @(Host-Run docker exec -u vscode $c sh -c "grep -rls session-window ~/$server/data/logs/" 2>$null).Count
  "session window extension ran: $ran"
  Host-Run $cactus stop $ws | Select-Object -Last 1
  for ($i = 0; $i -lt 30; $i++) { if (-not (Titles $proc | Select-String -SimpleMatch $marker)) { break }; Start-Sleep 1 }
  Start-Sleep 5
  $left = @(Titles $proc | Select-String -SimpleMatch $marker).Count
  $containers = @(Host-Run docker ps -aq --filter label=cactus.workspace).Count
  "window gone after ${i}s: $left left; containers left: $containers; missing: $(if ($missing) { $missing -join ' ' } else { 'nothing' })"
  Get-Content $log, "$log.err" -ErrorAction SilentlyContinue | Select-String -Pattern 'error|warning' | Select-Object -First 3
  if ($window -and -not $missing -and $left -eq 0 -and $containers -eq 0) { "PASS $agent in $ide" }
  else { "FAIL $agent in $ide"; $global:failed++ }
}
Check claude-code vscode Code 'Dev Container' .vscode-server anthropic.claude-code
Check codex vscode Code 'Dev Container' .vscode-server openai.chatgpt
Check claude-code cursor Cursor 'Container' .cursor-server anthropic.claude-code
Check codex cursor Cursor 'Container' .cursor-server openai.chatgpt
Check claude-code kiro Kiro 'SSH:' .kiro-server anthropic.claude-code
Check codex kiro Kiro 'SSH:' .kiro-server openai.chatgpt
Check none cursor Cursor 'Container' .cursor-server /etc/cursor/hooks.json
Check none kiro Kiro 'SSH:' .kiro-server /home/vscode/.kiro/hooks/cactus.json
Check 'claude-code,codex' vscode Code 'Dev Container' .vscode-server anthropic.claude-code openai.chatgpt
Get-Process Code, Cursor, Kiro -ErrorAction SilentlyContinue | Stop-Process -Force
"desktop checks failed: $global:failed"
$global:LASTEXITCODE = [int]($global:failed -gt 0)
