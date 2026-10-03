# A win-job.sh job: the whole test suite on native Windows as tester (unit, e2e, Web UI,
# extension), the PowerShell twin of test-suite.sh. $CODE_URL and $RESULTS_URL come from
# win-job.sh; with $CACTUS_E2E_AWS = 1 the `aws` scenarios run on the profile cactus-e2e. $SUITES picks
# suites (default: all; ext-editors is the extension's tests again in Cursor and in Kiro, installed
# by windows-editors.ps1). Results (JUnit XML, coverage, logs, screenshots) go up as results.tgz.
function Defined($name) { (Get-Variable -Name $name -ValueOnly -ErrorAction SilentlyContinue) }
$out = "$HOME\results"
Set-Location $HOME
Remove-Item -Recurse -Force cactus, $out -ErrorAction SilentlyContinue
New-Item -ItemType Directory cactus, $out | Out-Null
Invoke-WebRequest -UseBasicParsing $CODE_URL -OutFile cactus.tgz; tar -xzf cactus.tgz -C cactus; Set-Location cactus
if (-not (Test-Path $HOME\venv)) { python -m venv $HOME\venv }
$py = "$HOME\venv\Scripts\python.exe"
$env:Path = "$HOME\venv\Scripts;$env:Path"
& $py -m pip install -q -e ".[dev,ui]" "coverage>=7.10" playwright *> "$out\install.log"
& $py -m playwright install chromium *>> "$out\install.log"

# Host code measured in pytest and in the cactus processes it starts (coverage's subprocess patch).
@"
[run]
source = cactus, api
branch = true
parallel = true
patch = subprocess
"@ | Set-Content -Encoding ascii "$out\.coveragerc"
$env:COVERAGE_RCFILE = "$out\.coveragerc"; $env:COVERAGE_FILE = "$out\.coverage"

$markers = 'not aws'
if ((Defined CACTUS_E2E_AWS) -eq '1') {
  # The AWS scenarios' host profile: the instance role's credentials (terraform/iam.tf), which
  # botocore and the AWS CLI find in the instance metadata for a profile that names none.
  New-Item -ItemType Directory -Force "$HOME\.aws" | Out-Null
  $region = if (Defined CACTUS_E2E_REGION) { $CACTUS_E2E_REGION } else { 'eu-west-1' }
  "[profile cactus-e2e]`nregion = $region" | Set-Content -Encoding ascii "$HOME\.aws\config"
  $env:CACTUS_E2E_PROFILE = 'cactus-e2e'
  $env:CACTUS_E2E_BEDROCK_PROFILE = 'cactus-e2e'   # the scan's analysis on Bedrock, with --model
  $markers = 'e2e or not e2e'
}
foreach ($name in 'CACTUS_E2E_ROLE', 'CACTUS_E2E_MODEL', 'CACTUS_E2E_AWS_WRITE', 'CACTUS_E2E_SLOW') {
  if (Defined $name) { Set-Item "env:$name" (Defined $name) }
}
$suites = if (Defined SUITES) { $SUITES -split ' ' } else { 'unit', 'e2e', 'ui', 'ext', 'ext-editors' }

$global:failed = 0   # global: the job runs dot-sourced (as-tester.py), where $script: is another scope
function Suite([string]$name, [scriptblock]$block) {
  "== $name"
  $start = Get-Date
  & $block *> "$out\$name.log"
  $code = $LASTEXITCODE
  if ($code -ne 0) { $global:failed++ }
  "${name}: exit $code ($([int]((Get-Date) - $start).TotalSeconds)s)" | Tee-Object -Append -FilePath "$out\summary.txt"
  Get-Content "$out\$name.log" -Tail 3
}
foreach ($s in $suites) {
  switch ($s) {
    'unit' { Suite unit { & $py -m coverage run -m pytest -q -p no:cacheprovider --junitxml="$out\unit.xml" } }
    'e2e' {
      $env:CACTUS_E2E = '1'
      $only = if (Defined E2E_K) { @('-k', $E2E_K) } else { @() }   # a rerun of the failed ones
      Suite e2e { & $py -m coverage run -m pytest tests/e2e -m $markers @only -q -rs -p no:cacheprovider --junitxml="$out\e2e.xml" }
    }
    'ui' {
      # The Web UI is built from the checkout (dist/ is not committed), as a user's install builds it.
      Suite ui-build { Push-Location ui\web; npm ci --no-audit --no-fund; if ($LASTEXITCODE -eq 0) { npm run build }; Pop-Location }
      $env:CACTUS_E2E = '1'; $env:CACTUS_UI_TESTS = '1'; $env:CACTUS_UI_ARTIFACTS = "$out\ui"
      Suite ui { & $py -m coverage run -m pytest tests/ui -q -rs -p no:cacheprovider --junitxml="$out\ui.xml" }
    }
    'ext' {
      $env:CACTUS_EXT_TESTS = '1'; $env:CACTUS_PYTHON = $py; $env:CACTUS_EXT_ARTIFACTS = "$out\ext"
      Suite ext { Push-Location ui\vscode-extension; npm ci --no-audit --no-fund; if ($LASTEXITCODE -eq 0) { npm test }; Pop-Location }
    }
    'ext-editors' {
      $env:CACTUS_EXT_TESTS = '1'; $env:CACTUS_PYTHON = $py
      foreach ($editor in @{ cursor = "$env:LOCALAPPDATA\Programs\cursor\Cursor.exe"; kiro = "$env:LOCALAPPDATA\Programs\Kiro\Kiro.exe" }.GetEnumerator()) {
        $env:CACTUS_EXT_EDITOR = $editor.Value; $env:CACTUS_EXT_ARTIFACTS = "$out\ext-$($editor.Key)"
        Suite "ext-$($editor.Key)" {
          if (-not (Test-Path $env:CACTUS_EXT_EDITOR)) { "$env:CACTUS_EXT_EDITOR is not installed (windows-editors.ps1)"; $global:LASTEXITCODE = 1; return }
          Push-Location ui\vscode-extension
          $global:LASTEXITCODE = 0
          if (-not (Test-Path node_modules)) { npm ci --no-audit --no-fund }
          if ($LASTEXITCODE -eq 0) { npm test }
          Pop-Location
        }
      }
      Remove-Item env:CACTUS_EXT_EDITOR
    }
  }
}

& $py -m coverage combine -q *> $null
& $py -m coverage report --skip-empty *> "$out\coverage.txt"; Get-Content "$out\coverage.txt" -Tail 1
& $py -m coverage xml -q -o "$out\coverage.xml" *> $null
"$([Environment]::OSVersion.VersionString); $(& $py --version); $(docker version --format 'docker {{.Client.Version}} / {{.Server.Version}}' 2>&1)" | Set-Content "$out\platform.txt"
tar -czf "$HOME\results.tgz" -C $out .
# With the machine's role (it does not expire with the operator's credentials); else the presigned URL.
& aws s3 cp --quiet --region $RESULTS_REGION "$HOME\results.tgz" $RESULTS_S3 2>$null
if ($LASTEXITCODE -eq 0) { 'results uploaded' }
else {
  try { Invoke-WebRequest -UseBasicParsing -Method Put -InFile "$HOME\results.tgz" -Uri $RESULTS_URL | Out-Null; 'results uploaded (presigned URL)' }
  catch { "results NOT uploaded: they stay in $HOME\results.tgz" }
}
$global:LASTEXITCODE = [int]($global:failed -gt 0)
