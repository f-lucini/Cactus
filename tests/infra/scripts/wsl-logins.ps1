# A win-job.sh job on the WSL machine (WANT_LOGINS=1: $LOGINS_URL), as tester, after
# windows-editors.ps1: the logins logins.sh packed, where cactus looks for them (login.py): Claude
# Code's and Kiro's in the Windows home only, which cactus in WSL must find there
# (host.windows_home), Codex's in the WSL home.
$ProgressPreference = 'SilentlyContinue'
# In the profile (private to tester), not in C:\tests, and removed at the end.
$tmp = "$HOME\logins-tmp"
Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force "$tmp\home" | Out-Null
Invoke-WebRequest -UseBasicParsing $LOGINS_URL -OutFile "$tmp\logins.tgz"
tar -xzf "$tmp\logins.tgz" -C "$tmp\home"
$toWsl = @('.codex')
$bad = 0
foreach ($dir in Get-ChildItem -Force "$tmp\home" -Directory) {
  if ($toWsl -contains $dir.Name) {
    $wslPath = '/mnt/c/' + ("$($dir.FullName)".Substring(3) -replace '\\', '/')
    wsl.exe -d Ubuntu-24.04 -- bash -c "umask 077; cp -r '$wslPath' ~/ && find ~/$($dir.Name) -type f"
    if ($LASTEXITCODE -ne 0) { $bad = 1 }
  } else {
    Copy-Item -Recurse -Force $dir.FullName "$HOME\"
    Get-ChildItem -Recurse -File $dir.FullName | ForEach-Object { "installed ~" + $_.FullName.Substring("$tmp\home".Length) }
  }
}
Remove-Item -Recurse -Force $tmp
# They are installed for the sessions to start with: auth.host_login is `separate` by default. No double
# quotes in the command (Windows PowerShell 5.1 does not escape them for a native program), and no `$`:
# `wsl.exe --` hands the line to the distribution's shell first, which would expand it.
wsl.exe -d Ubuntu-24.04 -- bash -c 'mkdir -p ~/.cactus && { grep -qs ^auth: ~/.cactus/cactus.yaml || printf ''\nauth:\n  host_login: share\n'' >> ~/.cactus/cactus.yaml; } && echo ~/.cactus/cactus.yaml: auth.host_login: share'
if ($LASTEXITCODE -ne 0) { $bad = 1 }
$global:LASTEXITCODE = $bad
