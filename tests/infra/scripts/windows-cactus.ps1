# A win-job.sh job: install the working tree as tester, run the unit tests and the e2e
# scenarios that need no AWS login.
Set-Location $HOME; Remove-Item -Recurse -Force cactus -ErrorAction SilentlyContinue; New-Item -ItemType Directory cactus | Out-Null
Invoke-WebRequest -UseBasicParsing $CODE_URL -OutFile cactus.tgz; tar -xzf cactus.tgz -C cactus; Set-Location cactus
if (-not (Test-Path $HOME\venv)) { python -m venv $HOME\venv }
& $HOME\venv\Scripts\python.exe -m pip install -q -e ".[dev,ui]" 2>&1 | Out-Null
& $HOME\venv\Scripts\python.exe -m pytest -q -p no:cacheprovider 2>&1 | Select-Object -Last 1
$env:CACTUS_E2E = '1'
& $HOME\venv\Scripts\python.exe -m pytest tests/e2e -m "not aws" -q -rs -p no:cacheprovider 2>&1 | Select-Object -Last 6
