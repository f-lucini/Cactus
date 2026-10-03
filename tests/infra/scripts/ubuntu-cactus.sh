#!/usr/bin/env bash
# A linux-job.sh job (env.sh's job_vars defined: $CODE_URL, $RESULTS_URL, maybe $CACTUS_E2E_AWS...):
# unpack the working tree as `ubuntu` and run test-suite.sh there (unit, e2e, Web UI, extension).
set -e
sudo -u ubuntu -H env CODE_URL="$CODE_URL" RESULTS_URL="$RESULTS_URL" RESULTS_S3="$RESULTS_S3" \
  RESULTS_REGION="$RESULTS_REGION" CACTUS_E2E_AWS="${CACTUS_E2E_AWS:-}" \
  CACTUS_E2E_ROLE="${CACTUS_E2E_ROLE:-}" CACTUS_E2E_REGION="${CACTUS_E2E_REGION:-}" \
  CACTUS_E2E_MODEL="${CACTUS_E2E_MODEL:-}" CACTUS_E2E_AWS_WRITE="${CACTUS_E2E_AWS_WRITE:-}" \
  CACTUS_E2E_SLOW="${CACTUS_E2E_SLOW:-}" SUITES="${SUITES:-}" E2E_K="${E2E_K:-}" bash -l <<'JOB'
set -e
rm -rf ~/cactus && mkdir -p ~/cactus && cd ~/cactus && curl -fsSL "$CODE_URL" | tar -xz
# Unset what was not given, so the suites see their defaults.
for v in CACTUS_E2E_AWS CACTUS_E2E_ROLE CACTUS_E2E_REGION CACTUS_E2E_MODEL CACTUS_E2E_AWS_WRITE CACTUS_E2E_SLOW SUITES E2E_K; do
  [ -n "${!v}" ] || unset "$v"
done
bash tests/infra/scripts/test-suite.sh
JOB
