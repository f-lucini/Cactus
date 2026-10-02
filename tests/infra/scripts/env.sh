# Sourced by the other scripts: the profile the user named, and the run's region and bucket.
set -euo pipefail
: "${CACTUS_TEST_PROFILE:?set CACTUS_TEST_PROFILE to the AWS profile the user chose for the test machines}"
INFRA=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
REPO=$(git -C "$INFRA" rev-parse --show-toplevel)
export AWS_PROFILE=$CACTUS_TEST_PROFILE
export AWS_REGION=$(terraform -chdir="$INFRA/terraform" output -raw region)
BUCKET=$(terraform -chdir="$INFRA/terraform" output -raw bucket)

# job_vars <sh|ps1> <results-name>: the variables a job starts with, as shell or PowerShell
# assignments: CODE_URL (the working tree), RESULTS_URL (where the job uploads <results-name>.tgz,
# fetched afterwards with get.sh), and, when set here, CREDS_URL (aws-creds.sh), CACTUS_E2E_ROLE,
# CACTUS_E2E_REGION, CACTUS_E2E_MODEL, CACTUS_E2E_AWS_WRITE, CACTUS_E2E_SLOW and SUITES. The URLs carry temporary
# credentials: never print them in logs.
job_vars() {
  local kind=$1 name=$2 here v
  here=$(dirname "${BASH_SOURCE[0]}")
  _assign() { if [ "$kind" = ps1 ]; then echo "\$$1 = '$2'"; else echo "$1='$2'"; fi; }
  _assign CODE_URL "$("$here/push.sh")"
  _assign RESULTS_URL "$("$here/put-url.sh" "$name.tgz")"
  for v in CREDS_URL CACTUS_E2E_ROLE CACTUS_E2E_REGION CACTUS_E2E_MODEL CACTUS_E2E_AWS_WRITE CACTUS_E2E_SLOW SUITES; do
    [ -n "${!v:-}" ] && _assign "$v" "${!v}"
  done
  return 0
}
