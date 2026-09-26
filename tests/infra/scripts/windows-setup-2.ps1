# Stage 2, as SYSTEM through run.sh after the reboot: WSL itself (the Store package is not on
# Windows Server: the release MSI from GitHub). Then, as tester (win-job.sh), windows-podman.ps1.
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
query user 2>&1 | Out-String   # tester must be logged on at the console
$rel = Invoke-RestMethod https://api.github.com/repos/microsoft/WSL/releases/latest
$msi = $rel.assets | Where-Object { $_.name -like '*x64.msi' } | Select-Object -First 1
Invoke-WebRequest -UseBasicParsing $msi.browser_download_url -OutFile C:\setup\wsl.msi
$s = Get-AuthenticodeSignature C:\setup\wsl.msi   # the latest release: its signature, not a pinned hash
if ($s.Status -eq 'HashMismatch') { throw 'wsl.msi does not match its signature: not running it' }
"wsl.msi: $($s.Status) $($s.SignerCertificate.Subject)"
Start-Process msiexec.exe -Wait -ArgumentList '/i','C:\setup\wsl.msi','/qn','/norestart'
(& wsl.exe --version 2>&1 | Out-String) -replace "`0",''
