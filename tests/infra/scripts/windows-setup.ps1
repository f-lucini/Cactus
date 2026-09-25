# Windows Server 2025 test machine, stage 1, as SYSTEM through run.sh. Then reboot
# (`shutdown.exe /r /t 5 /f`) and run windows-setup-2.ps1.
# - a local user `tester` with a random password generated here (it never leaves the machine),
#   logged on at the console (autologon), so GUI apps and WSL run in a real session;
# - Python, Git, Node, VS Code, the static Docker CLI, the WSL features.
# Versions: bump the URLs below to the current releases before a run.
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
New-Item -ItemType Directory -Force C:\setup, C:\tests | Out-Null
Add-Type -AssemblyName System.Web
$pw = [System.Web.Security.Membership]::GeneratePassword(24, 4)
if (-not (Get-LocalUser -Name tester -ErrorAction SilentlyContinue)) {
  New-LocalUser -Name tester -Password (ConvertTo-SecureString $pw -AsPlainText -Force) -PasswordNeverExpires | Out-Null
} else { Set-LocalUser -Name tester -Password (ConvertTo-SecureString $pw -AsPlainText -Force) }
Add-LocalGroupMember -Group Administrators -Member tester -ErrorAction SilentlyContinue
$wl = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
Set-ItemProperty $wl AutoAdminLogon '1'; Set-ItemProperty $wl DefaultUserName 'tester'
Set-ItemProperty $wl DefaultPassword $pw; Set-ItemProperty $wl DefaultDomainName $env:COMPUTERNAME
$downloads = @{
  'python.exe' = 'https://www.python.org/ftp/python/3.13.15/python-3.13.15-amd64.exe'
  'git.exe'    = 'https://github.com/git-for-windows/git/releases/download/v2.55.0.windows.5/Git-2.55.0.5-64-bit.exe'
  'node.msi'   = 'https://nodejs.org/dist/latest-v22.x/node-v22.23.3-x64.msi'
  'vscode.exe' = 'https://update.code.visualstudio.com/latest/win32-x64/stable'
  'podman.msi' = 'https://github.com/podman-container-tools/podman/releases/download/v6.1.2/podman-installer-windows-amd64.msi'
  'docker.zip' = 'https://download.docker.com/win/static/stable/x86_64/docker-29.8.1.zip'
}
foreach ($k in $downloads.Keys) { Invoke-WebRequest -UseBasicParsing $downloads[$k] -OutFile "C:\setup\$k" }
Start-Process C:\setup\python.exe -Wait -ArgumentList '/quiet','InstallAllUsers=1','PrependPath=1','Include_test=0'
Start-Process C:\setup\git.exe -Wait -ArgumentList '/VERYSILENT','/NORESTART','/NOCANCEL','/SP-','/SUPPRESSMSGBOXES'
Start-Process msiexec.exe -Wait -ArgumentList '/i','C:\setup\node.msi','/qn'
Start-Process C:\setup\vscode.exe -Wait -ArgumentList '/VERYSILENT','/NORESTART','/MERGETASKS=!runcode,addtopath'
Expand-Archive C:\setup\docker.zip -DestinationPath 'C:\Program Files' -Force
[Environment]::SetEnvironmentVariable('Path', [Environment]::GetEnvironmentVariable('Path','Machine') + ';C:\Program Files\docker', 'Machine')
dism.exe /online /enable-feature /featurename:Microsoft-Windows-Subsystem-Linux /all /norestart | Select-Object -Last 1
dism.exe /online /enable-feature /featurename:VirtualMachinePlatform /all /norestart | Select-Object -Last 1
'stage 1 done: reboot now'
