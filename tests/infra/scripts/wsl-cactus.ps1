# A win-job.sh job on the WSL machine, after wsl-setup.ps1:
# 1. the extension's tests as a WSL user meets them: VS Code on Windows, the server, Docker and the
#    files in the WSL Ubuntu (CACTUS_WSL_DISTRO; the token read through \\wsl.localhost); then the
#    same in Cursor and in Kiro on Windows (ext-editors; windows-editors.ps1 installed them);
# 2. the whole test suite (test-suite.sh) inside the WSL Ubuntu as its user, as someone running
#    cactus from a WSL shell would; it adds step 1's results to its own (EXTRA_RESULTS, one folder
#    per run).
# The job's variables and commands cross into WSL through files: presigned URLs and quotes do not
# survive Windows PowerShell's command-line quoting.
$ErrorActionPreference = 'Continue'
$distro = 'Ubuntu-24.04'
$vars = foreach ($name in 'CODE_URL', 'RESULTS_URL', 'RESULTS_S3', 'RESULTS_REGION', 'CACTUS_E2E_AWS', 'CACTUS_E2E_ROLE', 'CACTUS_E2E_REGION', 'CACTUS_E2E_MODEL', 'CACTUS_E2E_AWS_WRITE', 'CACTUS_E2E_SLOW', 'SUITES', 'E2E_K') {
  $value = Get-Variable -Name $name -ValueOnly -ErrorAction SilentlyContinue
  if ($value) { "export $name='$value'" }
}
$runs = [ordered]@{ 'ext-windows' = ''; 'ext-cursor-windows' = "$env:LOCALAPPDATA\Programs\cursor\Cursor.exe"; 'ext-kiro-windows' = "$env:LOCALAPPDATA\Programs\Kiro\Kiro.exe" }
$extra = ($runs.Keys | ForEach-Object { "/mnt/c/tests/$_" }) -join ' '
(($vars -join "`n") + "`nexport EXTRA_RESULTS='$extra'`n") | Set-Content -Encoding ascii -NoNewline C:\tests\wsl-job-env.sh
function In-Wsl([string]$script) {
  ($script -replace "`r", '') | Set-Content -Encoding ascii -NoNewline C:\tests\wsl-job.sh
  wsl.exe -d $distro -- bash -l /mnt/c/tests/wsl-job.sh
}

# The checkout and its venv in WSL first: the Windows-side extension tests start the server there.
In-Wsl @'
. /mnt/c/tests/wsl-job-env.sh
rm -rf ~/cactus && mkdir -p ~/cactus && cd ~/cactus && curl -fsSL "$CODE_URL" | tar -xz
[ -d ~/venv ] || python3 -m venv ~/venv
~/venv/bin/pip install -q -e '.[dev,ui]'
'@

$suites = if ($SUITES) { $SUITES -split ' ' } else { 'ext', 'ext-editors' }
Remove-Item -Recurse -Force C:\tests\cactus -ErrorAction SilentlyContinue
foreach ($name in $runs.Keys) { Remove-Item -Recurse -Force "C:\tests\$name" -ErrorAction SilentlyContinue }
if ($suites -contains 'ext' -or $suites -contains 'ext-editors') {
  # A path without spaces: the extension's test runner starts VS Code through an unquoted shell line.
  New-Item -ItemType Directory -Force C:\tests\cactus | Out-Null
  Invoke-WebRequest -UseBasicParsing $CODE_URL -OutFile C:\tests\cactus.tgz
  tar -xzf C:\tests\cactus.tgz -C C:\tests\cactus
  Push-Location C:\tests\cactus\ui\vscode-extension
  $env:CACTUS_EXT_TESTS = '1'; $env:CACTUS_WSL_DISTRO = $distro
  $env:CACTUS_PYTHON = '/home/tester/venv/bin/python'
  foreach ($name in $runs.Keys) {
    $editor = $runs[$name]
    if (-not ($suites -contains $(if ($editor) { 'ext-editors' } else { 'ext' }))) { continue }
    $dir = "C:\tests\$name"
    New-Item -ItemType Directory -Force $dir | Out-Null
    $env:CACTUS_EXT_ARTIFACTS = $dir
    if ($editor) { $env:CACTUS_EXT_EDITOR = $editor } else { Remove-Item env:CACTUS_EXT_EDITOR -ErrorAction SilentlyContinue }
    if ($editor -and -not (Test-Path $editor)) {
      "$editor is not installed (windows-editors.ps1)" | Set-Content "$dir\$name.log"; $global:LASTEXITCODE = 1
    } else {
      $global:LASTEXITCODE = 0
      & { if (-not (Test-Path node_modules)) { npm ci --no-audit --no-fund }; if ($LASTEXITCODE -eq 0) { npm test } } *> "$dir\$name.log"
    }
    "$LASTEXITCODE" | Set-Content -Encoding ascii "$dir\exit.txt"
    "$name (extension tests from Windows): exit $(Get-Content $dir\exit.txt)"
  }
  Remove-Item env:CACTUS_EXT_EDITOR -ErrorAction SilentlyContinue
  Pop-Location
}

In-Wsl @'
. /mnt/c/tests/wsl-job-env.sh && rm -f /mnt/c/tests/wsl-job-env.sh
cd ~/cactus && bash tests/infra/scripts/test-suite.sh
'@
$global:LASTEXITCODE = $LASTEXITCODE
