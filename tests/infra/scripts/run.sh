#!/usr/bin/env bash
# Run a script on a test instance through SSM Run Command and print its output.
#   run.sh <instance-id> <linux|windows> <script-file> [timeout-seconds]
# SSM caps the output at 24000 characters: print tails, upload long logs (put-url.sh).
# Linux and macOS scripts run as root, Windows ones as SYSTEM (see as-tester.py).
source "$(dirname "$0")/env.sh"
id=$1; kind=$2; script=$3; timeout=${4:-3600}
doc=AWS-RunShellScript; [ "$kind" = windows ] && doc=AWS-RunPowerShellScript
params=$(python3 -c 'import json,sys; print(json.dumps({"commands":[open(sys.argv[1]).read()],"executionTimeout":[sys.argv[2]]}))' "$script" "$timeout")
cid=$(aws ssm send-command --instance-ids "$id" --document-name "$doc" --timeout-seconds 600 \
      --parameters "$params" --query Command.CommandId --output text)
while :; do
  sleep 5
  st=$(aws ssm get-command-invocation --command-id "$cid" --instance-id "$id" --query Status --output text 2>/dev/null || echo Pending)
  case $st in Pending|InProgress|Delayed) continue;; esac
  break
done
aws ssm get-command-invocation --command-id "$cid" --instance-id "$id" \
  --query '[StandardOutputContent,StandardErrorContent]' --output text | tr -d '\000'
echo "status: $st" >&2
[ "$st" = Success ]
