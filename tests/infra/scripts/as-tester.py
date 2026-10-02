#!/usr/bin/env python3
"""
Wrap a PowerShell script so it runs as the local user `tester`, in their
interactive (autologon) session, through a scheduled task; prints its output.
    as-tester.py job.ps1 [--elevated] > wrapped.ps1 ; run.sh <id> windows wrapped.ps1
The user `tester` and its autologon come from windows-setup.ps1. The task's
result is the job's $LASTEXITCODE: a job reports a failure with
`$global:LASTEXITCODE = 1` as its last statement.
"""
import base64, sys, uuid

src = open(sys.argv[1], encoding="utf-8").read()
elevated = "--elevated" in sys.argv
job = uuid.uuid4().hex[:8]
payload = base64.b64encode(src.encode("utf-8")).decode()
print(f'''$ErrorActionPreference = 'Stop'
$dir = 'C:\\tests'; New-Item -ItemType Directory -Force $dir | Out-Null
$job = "$dir\\job-{job}.ps1"; $log = "$dir\\job-{job}.log"
[IO.File]::WriteAllText($job, [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{payload}')), (New-Object Text.UTF8Encoding $true))
icacls $dir /grant 'tester:(OI)(CI)M' | Out-Null
$arg = "-NoProfile -ExecutionPolicy Bypass -Command `"& {{ . '$job' }} *>&1 | Out-File -Encoding utf8 '$log'; exit `$LASTEXITCODE`""
# conhost --headless: no console window on tester's desktop to cover the apps under test.
$action = New-ScheduledTaskAction -Execute 'conhost.exe' -Argument "--headless powershell.exe $arg"
$principal = New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\\tester" -LogonType Interactive -RunLevel {"Highest" if elevated else "Limited"}
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours 4) -AllowStartIfOnBatteries
Register-ScheduledTask -TaskName "cactus-job-{job}" -Action $action -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "cactus-job-{job}"
Start-Sleep 3
while ((Get-ScheduledTask -TaskName "cactus-job-{job}").State -eq 'Running') {{ Start-Sleep 3 }}
$result = (Get-ScheduledTaskInfo -TaskName "cactus-job-{job}").LastTaskResult
Unregister-ScheduledTask -TaskName "cactus-job-{job}" -Confirm:$false
if (Test-Path $log) {{ Get-Content $log -Tail 80 }}
"task result: $result"
if ($result -ne 0) {{ exit 1 }}''')
