# A win-job.sh job on the WSL machine, after wsl-cactus.ps1: every agent in every editor, with
# cactus, docker and the workspace inside the WSL Ubuntu and the editors on Windows, as tester in
# their desktop session, with Cursor and Kiro as windows-editors.ps1 installed them (not signed in). Every
# editor attaches over SSH (the default); VS Code and Cursor once more with their Dev Containers. Windows'
# OpenSSH agent holds a throwaway key: over SSH it must not reach the container; with Dev Containers,
# whether it does is reported. Also
# no agent in Cursor and Kiro (their own AI: the session's hooks for it are in the container, no
# agent's extension), and both agents together in VS Code. For each one: the editor attaches, what
# it needs is in the container, at stop the window closes and the container is gone. One PASS or
# FAIL line each; the job fails if any failed. Whether the session window's extension ran is reported.
# With the logins installed ($TEST_LOGINS, wsl-logins.ps1): each agent's login, and Kiro's, reach
# the container, and with both agents each one answers a prompt there (agents-prompt.sh: a few tokens).
$ProgressPreference = 'SilentlyContinue'
"cursor $(cursor --version | Select-Object -First 1); kiro $(kiro --version | Select-Object -First 1)"
# Cactus, docker and the workspace live in the WSL Ubuntu, their tools reached with wsl.exe;
# Windows programs, the editors among them, are on its PATH through interop.
function Host-Run { wsl.exe -d Ubuntu-24.04 -- @args }
$ws = '/home/tester/ws/demo'
$cactus = '/home/tester/venv/bin/cactus'
# Kiro attaches with Open Remote - SSH from Open VSX (0.4.0 or later: --force updates an earlier one).
kiro --install-extension jeanp413.open-remote-ssh --force 2>&1 | Select-Object -Last 1
wsl.exe -d Ubuntu-24.04 -- bash -lc 'mkdir -p ~/ws/demo && cd ~/ws/demo && { [ -d .git ] || { git init -q; echo demo > README.md; git add .; git -c user.name=t -c user.email=t@t commit -qm init; }; }'
if ($TEST_LOGINS) {
  # The prompt script goes into the container as base64 on the command line: no quoting to survive.
  Invoke-WebRequest -UseBasicParsing $CODE_URL -OutFile "$HOME\code.tgz"
  tar -xzf "$HOME\code.tgz" -C $HOME tests/infra/scripts/agents-prompt.sh
  $promptB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes("$HOME\tests\infra\scripts\agents-prompt.sh"))
  Remove-Item -Recurse -Force "$HOME\code.tgz", "$HOME\tests"
}
# Windows' own agent, as a user's (the service is off by default on Windows Server).
Set-Service ssh-agent -StartupType Manual -ErrorAction SilentlyContinue; Start-Service ssh-agent -ErrorAction SilentlyContinue
Remove-Item -Force "$HOME\.ssh\desktop-check*" -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force "$HOME\.ssh" | Out-Null
ssh-keygen.exe -q -t ed25519 -N '""' -C desktop-check -f "$HOME\.ssh\desktop-check" | Out-Null
ssh-add.exe "$HOME\.ssh\desktop-check" 2>&1 | Out-Null
"Windows SSH agent: $((ssh-add.exe -l 2>&1) -join ' ')"
# Whether the host's SSH agent reached the container: a forwarded socket, or SSH_AUTH_SOCK in a process there.
# As base64 on the command line, like the prompt script: no quoting to survive wsl.exe.
$agentProbe = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(
  'n=$(ls /tmp 2>/dev/null | grep -c ssh-auth); for e in /proc/[0-9]*/environ; do tr "\0" "\n" < "$e" 2>/dev/null; done | grep -q "^SSH_AUTH_SOCK=." && n=$((n + 1)); echo $n'))
function Titles($proc) { Get-Process $proc -ErrorAction SilentlyContinue | Where-Object MainWindowTitle | ForEach-Object MainWindowTitle }
# What Kiro asks before it connects, answered as a user would: to trust the session's SSH host, then (Open
# Remote - SSH 0.6 or later, which reads known_hosts files and not StrictHostKeyChecking) to accept the
# container's host key. Both are task dialogs (#32770) owned by Kiro's window, whose buttons are child
# windows of their own: the affirmative one is found by its text and clicked with BM_CLICK, with no
# coordinates. (UI Automation sees none of them: it lists owned dialogs under the owner, where Chromium's
# tree can hang a search, and shows a task dialog as one pane.)
Add-Type -TypeDefinition @'
using System; using System.Text; using System.Collections.Generic; using System.Runtime.InteropServices;
public static class KiroPrompts {
  delegate bool EnumProc(IntPtr h, IntPtr p);
  [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc f, IntPtr p);
  [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr w, EnumProc f, IntPtr p);
  [DllImport("user32.dll")] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint p);
  [DllImport("user32.dll")] static extern IntPtr SendMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
  static string Class(IntPtr h) { var c = new StringBuilder(64); GetClassName(h, c, 64); return c.ToString(); }
  static string Text(IntPtr h) { var t = new StringBuilder(256); GetWindowText(h, t, 256); return t.ToString(); }
  // Clicks the first button named in `names` of a visible dialog of the processes `pids`: its name, or null.
  public static string Answer(HashSet<uint> pids, string[] names) {
    string done = null;
    EnumWindows((w, p) => {
      uint pid; GetWindowThreadProcessId(w, out pid);
      if (done != null || !pids.Contains(pid) || !IsWindowVisible(w) || Class(w) != "#32770") return true;
      EnumChildWindows(w, (b, q) => {
        if (done == null && Class(b) == "Button" && Array.IndexOf(names, Text(b)) >= 0) { SendMessage(b, 0x00F5, IntPtr.Zero, IntPtr.Zero); done = Text(b); }
        return done == null; }, IntPtr.Zero);
      return done == null; }, IntPtr.Zero);
    return done;
  }
}
'@
function Answer-Kiro {
  $pids = New-Object 'System.Collections.Generic.HashSet[uint32]'
  Get-Process Kiro -ErrorAction SilentlyContinue | ForEach-Object { [void]$pids.Add([uint32]$_.Id) }
  $done = [KiroPrompts]::Answer($pids, [string[]]@('Trust and Connect', 'Connect'))
  if ($done) { "answered Kiro's prompt: $done" }
}
$global:failed = 0
# Check <agent> <ide>[/<attach>] <process> <window marker> <server dir> <expected...>: each expected item is a
# file in the container (an absolute path) or the prefix of an extension that must be there. With
# no agent, neither agent's extension may be. Each command reaches the container without a shell
# pipe: through wsl.exe, a pipe would run on the WSL side of docker exec, not in the container.
function Extensions($c, $server) { (Host-Run docker exec -u vscode $c sh -c "ls ~/$server/extensions" 2>$null) -join ' ' }
function Check($agent, $ide, $proc, $marker, $server) {
  $expected = @($args)
  $attach = 'ssh'
  if ($ide -like '*/*') { $ide, $attach = $ide -split '/', 2 }
  if ($TEST_LOGINS) {
    if (",$agent," -like '*,claude-code,*') { $expected += '/home/vscode/.claude/.credentials.json' }
    if (",$agent," -like '*,codex,*') { $expected += '/home/vscode/.codex/auth.json' }
    if ($ide -eq 'kiro') { $expected += '/home/vscode/.aws/sso/cache/kiro-auth-token.json' }
  }
  "== $agent in $ide ($attach)"
  Get-Process Code, Cursor, Kiro -ErrorAction SilentlyContinue | Stop-Process -Force; Start-Sleep 3
  # What the last check left (already counted there) must not be taken for this one's.
  foreach ($old in @(Host-Run docker ps -aq --filter label=cactus.workspace)) { Host-Run docker rm -f $old | Out-Null }
  $log = "$HOME\start-$agent-$ide.log"
  $startArgs = '-d', 'Ubuntu-24.04', '--', $cactus, 'start', '-p', 'none', '--yes', '--agent', $agent, '--ide', "$ide,attach=$attach", $ws
  Start-Process wsl.exe -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError "$log.err" -ArgumentList $startArgs | Out-Null
  $window = $null
  for ($i = 0; $i -lt 120 -and -not $window; $i++) {
    if ($ide -eq 'kiro') { Answer-Kiro }
    $window = Titles $proc | Select-String -SimpleMatch $marker | Select-Object -First 1; if (-not $window) { Start-Sleep 5 }
  }
  "window: $window"
  # A window Kiro restores names the SSH host before it has connected: its prompts may still be up.
  if ($ide -eq 'kiro') { for ($i = 0; $i -lt 24; $i++) { Answer-Kiro; Start-Sleep 5 } }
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
  Start-Sleep 5
  $forwarded = ((Host-Run docker exec -u vscode $c sh -c "echo $agentProbe | base64 -d | sh" 2>$null) -join '').Trim()
  "host SSH agent in the container: $forwarded"
  if ($attach -eq 'ssh' -and $forwarded -ne '0') { $missing += "(the host's SSH agent reached the container)" }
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
  # The verdicts are printed together at the end: SSM keeps only the last 24000 characters of the
  # output, and the first checks' details (with a verdict among them) fell off the start.
  $verdict = if ($window -and -not $missing -and $left -eq 0 -and $containers -eq 0) { 'PASS' } else { 'FAIL'; $global:failed++ }
  "-> $verdict"
  $global:verdicts += "$verdict $agent in $ide ($attach)"
}
$global:verdicts = @()
Check claude-code vscode Code 'SSH:' .vscode-server anthropic.claude-code
Check codex vscode Code 'SSH:' .vscode-server openai.chatgpt
Check claude-code cursor Cursor 'SSH:' .cursor-server anthropic.claude-code
Check codex cursor Cursor 'SSH:' .cursor-server openai.chatgpt
Check claude-code kiro Kiro 'SSH:' .kiro-server anthropic.claude-code
Check codex kiro Kiro 'SSH:' .kiro-server openai.chatgpt
Check none cursor Cursor 'SSH:' .cursor-server /etc/cursor/hooks.json
Check none kiro Kiro 'SSH:' .kiro-server /home/vscode/.kiro/hooks/cactus.json
Check 'claude-code,codex' vscode Code 'SSH:' .vscode-server anthropic.claude-code openai.chatgpt
Check claude-code vscode/dev-container Code 'Dev Container' .vscode-server anthropic.claude-code
Check claude-code cursor/dev-container Cursor 'Container' .cursor-server anthropic.claude-code
Get-Process Code, Cursor, Kiro -ErrorAction SilentlyContinue | Stop-Process -Force
ssh-add.exe -D 2>&1 | Out-Null
$global:verdicts
"desktop checks failed: $global:failed"
$global:LASTEXITCODE = [int]($global:failed -gt 0)
