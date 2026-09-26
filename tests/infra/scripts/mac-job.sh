#!/usr/bin/env bash
# Run a bash job as ec2-user in its desktop session on the macOS instance (after mac-setup.sh),
# with $CODE_URL (the working tree, see push.sh) and Homebrew on PATH:
#   mac-job.sh <instance-id> <job.sh> [timeout-seconds]
# The job's output is kept in ~/jobs on the instance; the last 20000 characters are printed.
source "$(dirname "$0")/env.sh"
here=$(dirname "$0"); inner=$(mktemp --suffix .sh); wrapped=$(mktemp --suffix .sh)
{ echo "CODE_URL='$("$here/push.sh")'"; echo 'eval "$(/opt/homebrew/bin/brew shellenv)"'; cat "$2"; } > "$inner"
name=job-$(date +%s)
cat > "$wrapped" <<WRAP
U=ec2-user; D=/Users/\$U/jobs; mkdir -p \$D; chown \$U:staff \$D
echo '$(base64 -w0 "$inner")' | base64 -D > \$D/$name.sh; chown \$U:staff \$D/$name.sh
launchctl asuser \$(id -u \$U) sudo -u \$U -i /bin/bash \$D/$name.sh > \$D/$name.log 2>&1; rc=\$?
rm -f \$D/$name.sh; tail -c 20000 \$D/$name.log; echo "job rc: \$rc"; exit \$rc
WRAP
"$here/run.sh" "$1" linux "$wrapped" "${3:-3600}"; status=$?
rm -f "$inner" "$wrapped"; exit $status
