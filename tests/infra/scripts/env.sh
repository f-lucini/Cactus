# Sourced by the other scripts: the profile the user named, and the run's region and bucket.
set -euo pipefail
: "${CACTUS_TEST_PROFILE:?set CACTUS_TEST_PROFILE to the AWS profile the user chose for the test machines}"
INFRA=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
REPO=$(git -C "$INFRA" rev-parse --show-toplevel)
export AWS_PROFILE=$CACTUS_TEST_PROFILE
export AWS_REGION=$(terraform -chdir="$INFRA/terraform" output -raw region)
BUCKET=$(terraform -chdir="$INFRA/terraform" output -raw bucket)

# job_vars <sh|ps1> <results-name>: the variables a job starts with, as shell or PowerShell
# assignments: CODE_URL (the working tree), RESULTS_S3 / RESULTS_URL (where the job uploads
# <results-name>.tgz, fetched afterwards with get.sh), and, when set here, CACTUS_E2E_AWS, CACTUS_E2E_ROLE,
# CACTUS_E2E_REGION, CACTUS_E2E_MODEL, CACTUS_E2E_AWS_WRITE, CACTUS_E2E_SLOW, SUITES and TEST_LOGINS (the
# logins were installed: logins.sh); with WANT_LOGINS=1, LOGINS_URL too, valid 15 minutes. The URLs carry
# temporary credentials: never print them in logs.
job_vars() {
  local kind=$1 name=$2 here v
  here=$(dirname "${BASH_SOURCE[0]}")
  _assign() { if [ "$kind" = ps1 ]; then echo "\$$1 = '$2'"; else echo "$1='$2'"; fi; }
  _assign CODE_URL "$("$here/push.sh")"
  _assign RESULTS_URL "$("$here/put-url.sh" "$name.tgz")"
  # Preferred over RESULTS_URL where the machine's role can write (terraform/iam.tf): it does
  # not expire with the operator's credentials.
  _assign RESULTS_S3 "s3://$BUCKET/out/$name.tgz"
  _assign RESULTS_REGION "$AWS_REGION"
  [ "${WANT_LOGINS:-}" = 1 ] && _assign LOGINS_URL "$(aws s3 presign "s3://$BUCKET/logins.tgz" --expires-in 900)"
  for v in CACTUS_E2E_AWS CACTUS_E2E_ROLE CACTUS_E2E_REGION CACTUS_E2E_MODEL CACTUS_E2E_AWS_WRITE CACTUS_E2E_SLOW SUITES E2E_K TEST_LOGINS; do
    [ -n "${!v:-}" ] && _assign "$v" "${!v}"
  done
  return 0
}
