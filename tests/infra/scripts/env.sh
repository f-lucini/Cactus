# Sourced by the other scripts: the profile the user named, and the run's region and bucket.
set -euo pipefail
: "${CACTUS_TEST_PROFILE:?set CACTUS_TEST_PROFILE to the AWS profile the user chose for the test machines}"
INFRA=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
REPO=$(git -C "$INFRA" rev-parse --show-toplevel)
export AWS_PROFILE=$CACTUS_TEST_PROFILE
export AWS_REGION=$(terraform -chdir="$INFRA/terraform" output -raw region)
BUCKET=$(terraform -chdir="$INFRA/terraform" output -raw bucket)
