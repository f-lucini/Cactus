# The Windows side of the WSL test machine (Windows Server 2025), stage 1, as SYSTEM through
# run.sh. Then reboot (`shutdown.exe /r /t 5 /f`) and run windows-setup-2.ps1. Cactus, Docker Engine
# and the AWS CLI go into WSL later (wsl-setup.ps1): only what runs on Windows is installed here.
# - a local user `tester` with a random password generated here (it never leaves the machine),
#   logged on at the console (autologon), so GUI apps and WSL run in a real session; its password
#   is the LSA secret Winlogon reads (as Sysinternals Autologon keeps it), a registry value only
#   if LSA refuses it;
# - the Authenticode signature of every .exe and .msi checked before it runs;
# - Git, Node (the extension's tests run from Windows), VS Code, the static Docker CLI, the WSL
#   features.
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
Set-ItemProperty $wl DefaultDomainName $env:COMPUTERNAME
Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
public static class Lsa {
  [StructLayout(LayoutKind.Sequential)] struct UNICODE_STRING { public ushort Length; public ushort MaximumLength; public IntPtr Buffer; }
  [StructLayout(LayoutKind.Sequential)] struct OBJECT_ATTRIBUTES { public int Length; public IntPtr RootDirectory; public IntPtr ObjectName; public uint Attributes; public IntPtr SecurityDescriptor; public IntPtr SecurityQualityOfService; }
  [DllImport("advapi32.dll")] static extern uint LsaOpenPolicy(IntPtr system, ref OBJECT_ATTRIBUTES attributes, uint access, out IntPtr handle);
  [DllImport("advapi32.dll")] static extern uint LsaStorePrivateData(IntPtr handle, ref UNICODE_STRING key, ref UNICODE_STRING data);
  [DllImport("advapi32.dll")] static extern uint LsaClose(IntPtr handle);
  [DllImport("advapi32.dll")] static extern int LsaNtStatusToWinError(uint status);
  static UNICODE_STRING Str(string s) {
    UNICODE_STRING u = new UNICODE_STRING();
    u.Buffer = Marshal.StringToHGlobalUni(s); u.Length = (ushort)(s.Length * 2); u.MaximumLength = (ushort)(s.Length * 2 + 2);
    return u;
  }
  // 0 when stored; else the Windows error code.
  public static int Store(string name, string value) {
    OBJECT_ATTRIBUTES attributes = new OBJECT_ATTRIBUTES();
    attributes.Length = Marshal.SizeOf(typeof(OBJECT_ATTRIBUTES));
    IntPtr policy;
    uint status = LsaOpenPolicy(IntPtr.Zero, ref attributes, 0x000F0FFF, out policy);
    if (status != 0) return LsaNtStatusToWinError(status);
    UNICODE_STRING key = Str(name), data = Str(value);
    status = LsaStorePrivateData(policy, ref key, ref data);
    Marshal.FreeHGlobal(key.Buffer); Marshal.FreeHGlobal(data.Buffer); LsaClose(policy);
    return LsaNtStatusToWinError(status);
  }
}
'@
$lsa = [Lsa]::Store('DefaultPassword', $pw)
if ($lsa -eq 0) { Remove-ItemProperty $wl DefaultPassword -ErrorAction SilentlyContinue; 'autologon password: LSA secret' }
else { Set-ItemProperty $wl DefaultPassword $pw; "autologon password: registry value (LSA secret refused: error $lsa)" }
# A signed installer that does not match its signature stops the setup; any other state is shown.
function Test-Signature([string]$file) {
  $s = Get-AuthenticodeSignature $file
  if ($s.Status -eq 'HashMismatch') { throw "$file does not match its signature: not running it" }
  "$(Split-Path $file -Leaf): $($s.Status) $($s.SignerCertificate.Subject)"
}
# Node.js 22's current release, by the name its checksums file gives: latest-v22.x keeps only the newest
# (a pinned 22.23.3 went 404 in November 2026), and the file's hash is checked against that list.
$nodeDist = 'https://nodejs.org/dist/latest-v22.x'
$nodeSums = (Invoke-WebRequest -UseBasicParsing "$nodeDist/SHASUMS256.txt").Content -split "`n"
$nodeLine = $nodeSums | Where-Object { $_ -match '^([0-9a-f]{64})\s+(node-v22\.\d+\.\d+-x64\.msi)$' } | Select-Object -First 1
if (-not $nodeLine) { throw "no Node.js 22 x64 MSI in $nodeDist/SHASUMS256.txt" }
$nodeHash, $nodeMsi = $nodeLine -split '\s+'
$downloads = @{
  'git.exe'    = 'https://github.com/git-for-windows/git/releases/download/v2.55.0.windows.5/Git-2.55.0.5-64-bit.exe'
  'node.msi'   = "$nodeDist/$nodeMsi"
  'vscode.exe' = 'https://update.code.visualstudio.com/latest/win32-x64/stable'
  'docker.zip' = 'https://download.docker.com/win/static/stable/x86_64/docker-29.8.1.zip'
}
foreach ($k in $downloads.Keys) { Invoke-WebRequest -UseBasicParsing $downloads[$k] -OutFile "C:\setup\$k" }
if ((Get-FileHash C:\setup\node.msi -Algorithm SHA256).Hash -ne $nodeHash) { throw "$nodeMsi does not match SHASUMS256.txt" }
"node.msi: $nodeMsi, SHA-256 checked"
foreach ($k in $downloads.Keys) { if ($k -match '\.(exe|msi)$') { Test-Signature "C:\setup\$k" } }
Start-Process C:\setup\git.exe -Wait -ArgumentList '/VERYSILENT','/NORESTART','/NOCANCEL','/SP-','/SUPPRESSMSGBOXES'
Start-Process msiexec.exe -Wait -ArgumentList '/i','C:\setup\node.msi','/qn'
Start-Process C:\setup\vscode.exe -Wait -ArgumentList '/VERYSILENT','/NORESTART','/MERGETASKS=!runcode,addtopath'
Expand-Archive C:\setup\docker.zip -DestinationPath 'C:\Program Files' -Force
[Environment]::SetEnvironmentVariable('Path', [Environment]::GetEnvironmentVariable('Path','Machine') + ';C:\Program Files\docker', 'Machine')
dism.exe /online /enable-feature /featurename:Microsoft-Windows-Subsystem-Linux /all /norestart | Select-Object -Last 1
dism.exe /online /enable-feature /featurename:VirtualMachinePlatform /all /norestart | Select-Object -Last 1
'stage 1 done: reboot now'
