#!/usr/bin/env bash
# Run a shell job as root on a Linux or macOS test instance, with $CODE_URL (the working tree,
# see push.sh) defined:   linux-job.sh <instance-id> <job.sh> [timeout-seconds]
source "$(dirname "$0")/env.sh"
here=$(dirname "$0"); job=$(mktemp --suffix .sh)
{ echo "CODE_URL='$("$here/push.sh")'"; cat "$2"; } > "$job"
"$here/run.sh" "$1" linux "$job" "${3:-3600}"; status=$?
rm -f "$job"; exit $status
