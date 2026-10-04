#!/usr/bin/env python3
"""
Wrap a PowerShell script so it runs as the local user `tester`, in their
interactive (autologon) session, through a scheduled task; prints its output.
    as-tester.py job.ps1 [--elevated] > wrapped.ps1 ; run.sh <id> windows wrapped.ps1
The user `tester` and its autologon come from windows-setup.ps1. The job's
result is its $LASTEXITCODE: a job reports a failure with
`$global:LASTEXITCODE = 1` as its last statement. It travels in a file
(job-<id>.rc): the task's own result is conhost's, always 0.
"""
import base64
import sys
import uuid

src = open(sys.argv[1], encoding="utf-8").read()
elevated = "--elevated" in sys.argv
job = uuid.uuid4().hex[:8]
payload = base64.b64encode(src.encode("utf-8")).decode()
print(f'''$ErrorActionPreference = 'Stop'
$dir = 'C:\\tests'; New-Item -ItemType Directory -Force $dir | Out-Null
$job = "$dir\\job-{job}.ps1"; $log = "$dir\\job-{job}.log"; $rc = "$dir\\job-{job}.rc"
[IO.File]::WriteAllText($job, [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{payload}')), (New-Object Text.UTF8Encoding $true))
icacls $dir /grant 'tester:(OI)(CI)M' | Out-Null
# A terminating error would end the pipeline before Out-File writes anything: it is caught inside,
# written to the log, and fails the job. The exit code goes to $rc (see above).
$arg = "-NoProfile -ExecutionPolicy Bypass -Command `"& {{ try {{ . '$job' }} catch {{ `$_ | Out-String; `$global:LASTEXITCODE = 1 }} }} *>&1 | Out-File -Encoding utf8 '$log'; [int]`$LASTEXITCODE | Out-File -Encoding ascii '$rc'`""
# conhost --headless: no console window on tester's desktop to cover the apps under test.
$action = New-ScheduledTaskAction -Execute 'conhost.exe' -Argument "--headless powershell.exe $arg"
$principal = New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\\tester" -LogonType Interactive -RunLevel {"Highest" if elevated else "Limited"}
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours 4) -AllowStartIfOnBatteries
Register-ScheduledTask -TaskName "cactus-job-{job}" -Action $action -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "cactus-job-{job}"
Start-Sleep 3
while ((Get-ScheduledTask -TaskName "cactus-job-{job}").State -eq 'Running') {{ Start-Sleep 3 }}
$result = if (Test-Path $rc) {{ [int](Get-Content $rc -Raw).Trim() }} else {{ "none (the job did not finish)" }}
Unregister-ScheduledTask -TaskName "cactus-job-{job}" -Confirm:$false
if (Test-Path $log) {{ Get-Content $log -Tail 80 }}
"job result: $result"
if ($result -ne 0) {{ exit 1 }}''')
