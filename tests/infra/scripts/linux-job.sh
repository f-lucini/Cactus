#!/usr/bin/env bash
# Run a shell job as root on a Linux test instance, starting with the variables of env.sh's
# job_vars (CODE_URL, RESULTS_URL, ...):   linux-job.sh <instance-id> <job.sh> [timeout-seconds]
# The job's results go to <RESULTS_NAME>.tgz (default: <job>-<instance-id>), fetched with get.sh.
source "$(dirname "$0")/env.sh"
here=$(dirname "$0"); job=$(mktemp --suffix .sh)
{ job_vars sh "${RESULTS_NAME:-$(basename "$2" .sh)-$1}"; cat "$2"; } > "$job"
"$here/run.sh" "$1" linux "$job" "${3:-10800}"; status=$?
rm -f "$job"; exit $status
