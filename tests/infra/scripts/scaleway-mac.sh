#!/usr/bin/env bash
# macOS tests on a Scaleway Mac mini instead of an EC2 Mac host (Apple's licence: 24 hours at
# least on both; Scaleway's M2 costs a fraction of mac2.metal). One-time setup and the price:
# ../README.md, "macOS on Scaleway". Runs from the machine that drives the AWS run (the code and
# results still go through the run's S3 bucket, so `terraform apply` must have run, even with no
# AWS instance enabled).
#
#   scaleway-mac.sh create [type]   order a Mac mini (default M2-M), flagged for deletion as soon as
#                                   its 24 hours end, and wait until it is ready
#   scaleway-mac.sh setup           passwordless sudo, autologin into the desktop, no sleep, reboot,
#                                   then mac-install.sh (Homebrew: colima, Docker CLI, Python, Node, VS Code)
#   scaleway-mac.sh job <job.sh>    run a job as the Mac's user in its desktop session, with env.sh's
#                                   job_vars (mac-cactus.sh, mac-agents.sh); results as for mac-job.sh
#   scaleway-mac.sh info            id, status, address, user, when it can be deleted (no password)
#   scaleway-mac.sh delete          delete now if its 24 hours are over (it is flagged anyway)
#
# The Scaleway API key and the SSH key come from SSM Parameter Store (SecureString) in the test
# account, read with CACTUS_TEST_PROFILE: /cactus-tests/scaleway ({"access_key", "secret_key",
# "project_id", "zone"}) and /cactus-tests/scaleway-ssh-key (the private key whose public half is
# in the Scaleway project). They stay in memory or in a private temporary directory removed at exit.
source "$(dirname "$0")/env.sh"
here=$(cd "$(dirname "$0")" && pwd)
state="$INFRA/out/scaleway-mac.id"
mkdir -p "$INFRA/out"
tmp=$(mktemp -d); chmod 700 "$tmp"; trap 'rm -rf "$tmp"' EXIT

secret=$(aws ssm get-parameter --name /cactus-tests/scaleway --with-decryption --query Parameter.Value --output text)
# Through the environment, not argv: a command line is visible to every user of this machine.
field() { JSON=$1 python3 -c 'import json,os,sys; print(json.loads(os.environ["JSON"]).get(sys.argv[1]) or sys.argv[2])' "$2" "${3:-}"; }
project=$(field "$secret" project_id)
zone=$(field "$secret" zone fr-par-1)
api="https://api.scaleway.com/apple-silicon/v1alpha1/zones/$zone"

scw() {  # scw <METHOD> <path> [json]: the token goes in a header read from stdin, never on a command line
  local method=$1 path=$2 body=${3:-}
  field "$secret" secret_key | sed 's/^/X-Auth-Token: /' |
    curl -fsS -X "$method" -H @- -H 'Content-Type: application/json' ${body:+--data "$body"} "$api$path"
}
server() { scw GET "/servers/$(cat "$state")"; }
get() { python3 -c 'import json,sys; print(json.load(sys.stdin).get(sys.argv[1], ""))' "$1"; }
ssh_key() {
  [ -s "$tmp/key" ] || { aws ssm get-parameter --name /cactus-tests/scaleway-ssh-key --with-decryption \
                           --query Parameter.Value --output text > "$tmp/key"; chmod 600 "$tmp/key"; }
}
remote() {  # remote <command>: over SSH as the Mac's user (stdin passed through)
  local s; s=$(server); ssh_key
  ssh -i "$tmp/key" -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$INFRA/out/scaleway_known_hosts" \
      -o ServerAliveInterval=30 "$(echo "$s" | get ssh_username)@$(echo "$s" | get ip)" "$@"
}
wait_ready() {
  local i st
  for i in $(seq 1 120); do
    st=$(server | get status); [ "$st" = ready ] && return 0
    echo "status: $st"; sleep 30
  done
  echo "not ready after an hour"; return 1
}

case ${1:-} in
  create)
    [ -s "$state" ] && { echo "a Mac is already recorded in $state: $(cat "$state")"; exit 1; }
    created=$(scw POST /servers "{\"name\": \"cactus-tests-$(date +%Y%m%d%H%M)\", \"project_id\": \"$project\", \"type\": \"${2:-M2-M}\"}")
    echo "$created" | get id > "$state"
    # Deleted by Scaleway as soon as the minimum lease ends: a forgotten Mac costs one day, not a month.
    scw PATCH "/servers/$(cat "$state")" '{"schedule_deletion": true}' >/dev/null
    echo "ordered $(cat "$state"), deletable at $(echo "$created" | get deletable_at)"
    wait_ready ;;
  setup)
    # The user's password (Scaleway gives it as sudo_password) goes over stdin only: passwordless
    # sudo for the jobs (a throwaway machine), and autologin, which needs that password (kcpassword,
    # as mac-setup.sh writes it for EC2).
    server | get sudo_password | remote 'IFS= read -r pw; u=$(id -un)
      printf "%s\n" "$pw" | sudo -S -p "" sh -c "echo \"$u ALL=(ALL) NOPASSWD:ALL\" > /etc/sudoers.d/cactus-tests"
      printf "%s" "$pw" | sudo /usr/bin/python3 -c "
import os, sys
key = [125, 137, 82, 35, 210, 188, 221, 234, 163, 185, 31]
pw = list(sys.stdin.buffer.read()); pw += [0] * (12 - len(pw) % 12)
fd = os.open(\"/etc/kcpassword\", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, bytes(b ^ key[i % len(key)] for i, b in enumerate(pw))); os.close(fd)"
      sudo defaults write /Library/Preferences/com.apple.loginwindow autoLoginUser "$u"
      sudo pmset -a sleep 0 displaysleep 0 disksleep 0
      (sleep 5; sudo shutdown -r now) >/dev/null 2>&1 &
      echo "rebooting"'
    sleep 120
    for i in $(seq 1 40); do remote 'stat -f %Su /dev/console' 2>/dev/null && break; sleep 15; done
    "$0" job "$here/mac-install.sh" ;;
  job)
    # As mac-job.sh: the job runs in the user's desktop session (launchctl asuser), so the editors
    # and the extension host can open windows; its output stays in ~/jobs and its tail is printed.
    job=$2; name=job-$(date +%s)
    { job_vars sh "${RESULTS_NAME:-$(basename "$job" .sh)-scaleway}" | sed 's/^/export /'
      echo 'eval "$(/opt/homebrew/bin/brew shellenv)"'; cat "$job"; } > "$tmp/$name.sh"
    remote "mkdir -p ~/jobs && cat > ~/jobs/$name.sh" < "$tmp/$name.sh"
    remote "sudo launchctl asuser \$(id -u) sudo -u \$(id -un) -i /bin/bash ~/jobs/$name.sh > ~/jobs/$name.log 2>&1; rc=\$?
            rm -f ~/jobs/$name.sh; tail -c 20000 ~/jobs/$name.log; echo \"job rc: \$rc\"; exit \$rc" ;;
  info)
    server | python3 -c 'import json,sys; s=json.load(sys.stdin); print({k: s.get(k) for k in ("id","type","status","ip","ssh_username","deletable_at","deletion_scheduled")})' ;;
  delete)
    scw DELETE "/servers/$(cat "$state")" && rm -f "$state" && echo deleted \
      || echo "not deleted (before its 24 hours?): it is flagged and Scaleway deletes it at deletable_at" ;;
  *)
    sed -n '2,/^$/p' "$0"; exit 2 ;;
esac
