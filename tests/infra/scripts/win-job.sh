#!/usr/bin/env bash
# Run a PowerShell job as `tester` in its desktop session on the Windows instance:
#   win-job.sh <instance-id> <job.ps1> [shot-names...]
# The job gets $CODE_URL (the working tree, see push.sh), one $SHOT_<name> PUT URL per shot name
# (fetched afterwards as <name>.png), the helpers of win-helpers.ps1, and a PATH with podman and npm.
source "$(dirname "$0")/env.sh"
here=$(dirname "$0"); id=$1; job=$2; shift 2
wrapped=$(mktemp --suffix .ps1); inner=$(mktemp --suffix .ps1)
{
  echo "\$ErrorActionPreference = 'Continue'; \$ProgressPreference = 'SilentlyContinue'"
  echo "\$env:Path = [Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User') + \";\$env:LOCALAPPDATA\\Programs\\Podman;\$env:APPDATA\\npm\""
  echo "\$CODE_URL = '$("$here/push.sh")'"
  for n in "$@"; do echo "\$SHOT_$n = '$("$here/put-url.sh" "$n.png")'"; done
  cat "$here/win-helpers.ps1" "$job"
} > "$inner"
python3 "$here/as-tester.py" "$inner" > "$wrapped"
"$here/run.sh" "$id" windows "$wrapped" 3500 || true
for n in "$@"; do "$here/get.sh" "$n.png" || echo "no $n.png"; done
rm -f "$inner" "$wrapped"
