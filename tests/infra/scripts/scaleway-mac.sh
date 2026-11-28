#!/usr/bin/env bash
# macOS tests on a Scaleway Mac mini instead of an EC2 Mac host (Apple's licence: 24 hours at
# least on both; Scaleway's M2 costs a fraction of mac2.metal). One-time setup and the price:
# ../README.md, "macOS on Scaleway". Needs nothing on AWS: the code goes up and the results come
# down over SSH.
#
#   scaleway-mac.sh keys            once: asks for the API key (not echoed) and saves it, creates
#                                   the SSH key if missing (setup installs it on the Mac)
#   scaleway-mac.sh wait-stock      wait until one of the types in CACTUS_SCW_TYPES is in stock, and
#                                   print it (checked every CACTUS_SCW_POLL seconds)
#   scaleway-mac.sh create [type]   order a Mac mini (default: the first type in stock, waiting for
#                                   one), within the spending cap; flagged for deletion as soon as
#                                   its 24 hours end; wait until it is ready
#   scaleway-mac.sh setup           passwordless sudo, autologin into the desktop, no sleep, reboot,
#                                   then mac-install.sh (Homebrew: colima, Docker CLI, Python, Node, editors)
#   scaleway-mac.sh logins          the agents' and Kiro's logins, as logins.sh packs them with
#                                   --access-only, into the Mac user's home
#   scaleway-mac.sh logins-delete   removes them from the Mac
#   scaleway-mac.sh job <job.sh>    copy the working tree to ~/cactus, run a job as the Mac's user in
#                                   its desktop session (mac-cactus.sh, mac-agents.sh); a ~/results.tgz
#                                   it leaves comes down to $RESULTS_DIR/$RESULTS_NAME.tgz
#   scaleway-mac.sh schedule        flag it for deletion at the end of its 24 hours (create does it)
#   scaleway-mac.sh info            id, status, address, user, when it can be deleted (no password)
#   scaleway-mac.sh delete          delete now if its 24 hours are over (it is flagged anyway)
#
# Settings: CACTUS_SCW_TYPES (default "M2-M M2-L M4-S M4-SP": the 16 GB ones, cheapest first; 8 GB
# leave colima too little), CACTUS_SCW_POLL (300), CACTUS_SCW_WAIT_HOURS (24), CACTUS_SCW_MAX_EUR
# (15: what the Macs recorded in out/scaleway-spend.tsv may cost in all, VAT included).
#
# The keys live on the machine that runs this script, never on a test machine, the way Scaleway's
# own tools keep them:
#   - the API key in a Scaleway CLI config file of its own, ~/.config/scw/cactus-tests.yaml
#     (SCW_CONFIG_PATH to move it), readable by you only (0600); or, instead, Scaleway's standard
#     variables SCW_SECRET_KEY, SCW_DEFAULT_PROJECT_ID, SCW_DEFAULT_ZONE;
#   - the SSH key in ~/.ssh/cactus-scaleway (CACTUS_SCW_SSH_KEY to move it), 0600 like any SSH key.
# The same on Linux, macOS and WSL. What limits a leak is the key itself: AppleSiliconFullAccess
# on one project only, with an expiry.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
INFRA=$(cd "$here/.." && pwd)
conf=${SCW_CONFIG_PATH:-$HOME/.config/scw/cactus-tests.yaml}
ssh_key=${CACTUS_SCW_SSH_KEY:-$HOME/.ssh/cactus-scaleway}

# Never a key inside a git repository, this one or any other: a `git add -A` would take it.
# (.gitignore names the files too, and tests/test_no_secrets.py fails on a key in the tree.)
for f in "$conf" "$ssh_key"; do
  d=$(dirname "$f")
  while [ ! -d "$d" ]; do d=$(dirname "$d"); done
  if top=$(git -C "$d" rev-parse --show-toplevel 2>/dev/null); then
    echo "refusing $f: it is inside the git repository $top. Keep the keys in your home (the defaults)." >&2
    exit 1
  fi
done

if [ "${1:-}" = keys ]; then
  mkdir -p "$(dirname "$conf")"
  read -rp  'Scaleway access key (SCW...): ' access
  read -rsp 'Scaleway secret key (not shown): ' secret; echo
  read -rp  'Scaleway project ID (Project settings in the console): ' project
  read -rp  'Zone [fr-par-1]: ' zone
  # printf is a builtin: the secret never appears on a command line, nor in the shell history.
  (umask 077; printf 'access_key: %s\nsecret_key: %s\ndefault_project_id: %s\ndefault_zone: %s\n' \
     "$access" "$secret" "$project" "${zone:-fr-par-1}" > "$conf")
  echo "saved $conf (readable by you only)"
  if [ ! -f "$ssh_key" ]; then
    mkdir -p "$(dirname "$ssh_key")"
    ssh-keygen -q -t ed25519 -N '' -C cactus-tests -f "$ssh_key"
  fi
  echo "SSH key $ssh_key: setup installs it on the Mac (nothing to add in the console)"
  exit 0
fi

state="$INFRA/out/scaleway-mac.id"
spend="$INFRA/out/scaleway-spend.tsv"
known_hosts="$INFRA/out/scaleway_known_hosts"
mkdir -p "$INFRA/out"

# A value from Scaleway's standard variable, else from the config file (flat `key: value` lines,
# as `scw init` writes them).
setting() {
  local var=$1 key=$2 default=${3:-} value
  value=${!var:-}
  [ -n "$value" ] || value=$(sed -n "s/^$key: *//p" "$conf" 2>/dev/null | head -1)
  printf '%s' "${value:-$default}"
}
[ -n "${SCW_SECRET_KEY:-}" ] || [ -r "$conf" ] || { echo "no Scaleway key: run '$0 keys' first" >&2; exit 1; }
[ -f "$ssh_key" ] || { echo "no SSH key $ssh_key: run '$0 keys' first" >&2; exit 1; }
project=$(setting SCW_DEFAULT_PROJECT_ID default_project_id)
zone=$(setting SCW_DEFAULT_ZONE default_zone fr-par-1)
[ -n "$project" ] || { echo "no project ID in $conf: run '$0 keys' again" >&2; exit 1; }
api="https://api.scaleway.com/apple-silicon/v1alpha1/zones/$zone"
types=${CACTUS_SCW_TYPES:-M2-M M2-L M4-S M4-SP}
max_eur=${CACTUS_SCW_MAX_EUR:-15}

# What 24 hours of each type cost, in euros, VAT (20 %) included: Scaleway's public catalog,
# November 2026 (https://www.scaleway.com/en/pricing/apple-silicon/). A type not listed here is
# never ordered: the spending cap could not be kept.
price_24h() {
  case $1 in
    M1-M) echo 3.17 ;; M2-M) echo 4.90 ;; M2-L) echo 6.05 ;; M4-S) echo 6.34 ;; M4-SP) echo 6.91 ;;
    M4-M) echo 8.35 ;; M4-XL) echo 14.11 ;; *) echo "" ;;
  esac
}

scw() {  # scw <METHOD> <path> [json]: the token goes in a header read from stdin, never on a command line
  local method=$1 path=$2 body=${3:-}
  printf 'X-Auth-Token: %s\n' "$(setting SCW_SECRET_KEY secret_key)" |
    curl -fsS -X "$method" -H @- -H 'Content-Type: application/json' ${body:+--data "$body"} "$api$path"
}
server() { scw GET "/servers/$(cat "$state")"; }
get() { python3 -c 'import json,sys; print(json.load(sys.stdin).get(sys.argv[1], ""))' "$1"; }
remote() {  # remote <command>: over SSH as the Mac's user (stdin passed through)
  local s; s=$(server)
  ssh -i "$ssh_key" -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=accept-new \
      -o UserKnownHostsFile="$known_hosts" -o ServerAliveInterval=30 -o ServerAliveCountMax=20 \
      "$(echo "$s" | get ssh_username)@$(echo "$s" | get ip)" "$@"
}
# A new Mac mini takes only its user's password over SSH (the project's SSH keys are not installed):
# log in once with that password, given by SSH_ASKPASS from Scaleway's API (never on a command line
# nor in a file), and add the public key, which every later connection uses.
install_key() {
  remote true 2>/dev/null && return 0
  local s askpass rc; s=$(server); askpass=$(mktemp)
  printf '#!/bin/sh\nexec "%s" askpass\n' "$here/scaleway-mac.sh" > "$askpass"; chmod 700 "$askpass"
  SSH_ASKPASS="$askpass" SSH_ASKPASS_REQUIRE=force \
    ssh -o PreferredAuthentications=password,keyboard-interactive -o PubkeyAuthentication=no -o NumberOfPasswordPrompts=1 \
        -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$known_hosts" \
        "$(echo "$s" | get ssh_username)@$(echo "$s" | get ip)" \
        'umask 077; mkdir -p ~/.ssh; cat >> ~/.ssh/authorized_keys' < "$ssh_key.pub"
  rc=$?; rm -f "$askpass"
  [ $rc = 0 ] && remote true && echo "SSH key installed" || { echo "could not install the SSH key"; return 1; }
}
wait_ready() {
  local st
  for _ in $(seq 1 120); do
    st=$(server | get status); [ "$st" = ready ] && return 0
    echo "status: $st"; sleep 30
  done
  echo "not ready after an hour"; return 1
}
# Deleted by Scaleway as soon as the minimum lease ends: a forgotten Mac costs one day, not a month.
# Refused (409) while the Mac is still starting, so only once it is ready, and checked.
schedule_deletion() {
  for _ in $(seq 1 10); do
    scw PATCH "/servers/$(cat "$state")" '{"schedule_deletion": true}' >/dev/null 2>&1
    [ "$(server | get deletion_scheduled)" = True ] && { echo "deletion scheduled at $(server | get deletable_at)"; return 0; }
    sleep 30
  done
  echo "WARNING: deletion NOT scheduled: delete it in the console after $(server | get deletable_at)"; return 1
}
# The first of $types in stock, cheapest first as listed; nothing when none is. Mac minis are often
# out of stock for hours, every type at once: poll this rather than retrying orders.
in_stock() {
  scw GET /server-types | python3 -c '
import json, sys
stock = {t["name"]: t.get("stock") for t in json.load(sys.stdin).get("server_types", [])}
print(next((t for t in sys.argv[1:] if stock.get(t) not in (None, "no_stock")), ""))' $types
}
wait_stock() {
  local t deadline=$(( $(date +%s) + ${CACTUS_SCW_WAIT_HOURS:-24} * 3600 ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    t=$(in_stock 2>/dev/null || true)
    [ -n "$t" ] && { echo "$(date '+%F %T') in stock: $t" >&2; echo "$t"; return 0; }
    echo "$(date '+%F %T') none of $types in stock" >&2
    sleep "${CACTUS_SCW_POLL:-300}"
  done
  echo "none of $types came into stock in ${CACTUS_SCW_WAIT_HOURS:-24} hours" >&2; return 1
}
# Spent so far (out/scaleway-spend.tsv: date, id, type, euros), plus a new Mac of type $1, within the cap?
within_cap() {
  local cost; cost=$(price_24h "$1")
  [ -n "$cost" ] || { echo "no price known for $1: not ordered (price_24h)" >&2; return 1; }
  python3 - "$spend" "$cost" "$max_eur" "$1" <<'PY'
import sys
path, cost, cap, kind = sys.argv[1], float(sys.argv[2]), float(sys.argv[3]), sys.argv[4]
try:
    spent = sum(float(line.split("\t")[3]) for line in open(path) if line.strip())
except FileNotFoundError:
    spent = 0.0
ok = spent + cost <= cap
print(f"spent {spent:.2f} EUR, a {kind} adds {cost:.2f}, cap {cap:.2f}: {'ok' if ok else 'NOT ordered'}", file=sys.stderr)
sys.exit(0 if ok else 1)
PY
}
# A Mac already in the project is paid for its 24 hours: reuse it, never order a second one.
existing() {
  scw GET "/servers?project_id=$project" | python3 -c '
import json, sys
live = [s["id"] for s in json.load(sys.stdin).get("servers", []) if s.get("status") not in ("deleting", "deleted")]
print(live[0] if live else "")'
}

case ${1:-} in
  wait-stock)
    wait_stock ;;
  create)
    [ -s "$state" ] && { echo "a Mac is already recorded in $state: $(cat "$state")"; exit 1; }
    found=$(existing)
    if [ -n "$found" ]; then echo "$found" > "$state"; echo "reusing the Mac already in the project: $found"; wait_ready; schedule_deletion; exit; fi
    # A new Mac's address may be an old one's, with another host key: accept-new would refuse it.
    rm -f "$known_hosts"
    while :; do
      kind=${2:-$(wait_stock)}
      within_cap "$kind" || exit 1
      if created=$(scw POST /servers "{\"name\": \"cactus-tests-$(date +%Y%m%d%H%M)\", \"project_id\": \"$project\", \"type\": \"$kind\"}"); then
        break
      fi
      # Gone between the check and the order: wait for stock again (a type given by hand: give up).
      [ -n "${2:-}" ] && { echo "the order of a $kind failed"; exit 1; }
      echo "the order of a $kind failed (out of stock again?): waiting"; sleep 60
    done
    echo "$created" | get id > "$state"
    printf '%s\t%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "$(cat "$state")" "$kind" "$(price_24h "$kind")" >> "$spend"
    echo "ordered a $kind: $(cat "$state"), deletable at $(echo "$created" | get deletable_at)"
    wait_ready
    schedule_deletion ;;
  schedule)
    schedule_deletion ;;
  setup)
    wait_ready || exit 1; schedule_deletion || true   # a Mac reused while still starting
    install_key || exit 1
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
    for _ in $(seq 1 40); do remote 'stat -f %Su /dev/console' 2>/dev/null && break; sleep 15; done
    "$0" job "$here/mac-install.sh" ;;
  logins)
    # Access tokens only (logins.sh --access-only): nothing on the Mac can spend a refresh token
    # and so sign this computer out. Readable by the Mac's user only; auth.host_login: share, as
    # ubuntu-logins.sh sets it, since cactus never reads a computer's own logins by default.
    "$here/logins.sh" pack --access-only | remote 'umask 077; tar -xz --no-same-owner -C ~ &&
      find ~/.claude ~/.codex ~/.aws/sso/cache ~/.config/cursor -maxdepth 1 -type f 2>/dev/null | sed "s|^$HOME/|installed ~/|"
      mkdir -p ~/.cactus; f=~/.cactus/cactus.yaml; grep -qs "^auth:" "$f" || printf "\nauth:\n  host_login: share\n" >> "$f"
      echo "$f: auth.host_login: share"' ;;
  logins-delete)
    # The logins and cactus's copies of them (its shared copies and the workspaces').
    remote 'rm -f ~/.claude/.credentials.json ~/.codex/auth.json ~/.aws/sso/cache/kiro-auth-token.json ~/.config/cursor/auth.json
      find ~/.aws/sso/cache -name "*.json" -size -8k -delete 2>/dev/null
      rm -rf ~/.cactus/*-auth; find ~/.cactus -type d -name "*-data" -prune -exec rm -rf {} + 2>/dev/null
      echo "logins removed from the Mac"' ;;
  job)
    # The working tree (tracked files and uncommitted edits, as push.sh packs it) to ~/cactus; then,
    # as mac-job.sh, the job in the user's desktop session (launchctl asuser), so the editors and
    # the extension host can open windows; its output stays in ~/jobs and its tail is printed.
    job=$2; name=job-$(date +%s); tmp=$(mktemp)
    repo=$(git -C "$INFRA" rev-parse --show-toplevel)
    git -C "$repo" ls-files -z --cached --others --exclude-standard | (cd "$repo" && tar --null -T - -czf -) |
      remote 'rm -rf ~/cactus && mkdir -p ~/cactus && tar -xzf - -C ~/cactus && rm -f ~/results.tgz'
    { for v in CACTUS_E2E_MODEL CACTUS_E2E_SLOW SUITES E2E_K TEST_LOGINS; do
        [ -n "${!v:-}" ] && printf "export %s='%s'\n" "$v" "${!v}"
      done
      echo 'eval "$(/opt/homebrew/bin/brew shellenv)"'; cat "$job"; } > "$tmp"
    remote "mkdir -p ~/jobs && cat > ~/jobs/$name.sh" < "$tmp"; rm -f "$tmp"
    rc=0
    remote "sudo launchctl asuser \$(id -u) sudo -u \$(id -un) -i /bin/bash ~/jobs/$name.sh > ~/jobs/$name.log 2>&1; rc=\$?
            rm -f ~/jobs/$name.sh; tail -c 20000 ~/jobs/$name.log; echo \"job rc: \$rc\"; exit \$rc" || rc=$?
    # The suites' results (test-suite.sh leaves them in ~/results.tgz).
    if [ -n "${RESULTS_NAME:-}" ] && remote 'test -f ~/results.tgz' 2>/dev/null; then
      mkdir -p "${RESULTS_DIR:-$INFRA/out}"
      remote 'cat ~/results.tgz' > "${RESULTS_DIR:-$INFRA/out}/$RESULTS_NAME.tgz" && echo "results: ${RESULTS_DIR:-$INFRA/out}/$RESULTS_NAME.tgz"
    fi
    exit $rc ;;
  askpass)  # for install_key's SSH_ASKPASS only
    server | get sudo_password ;;
  info)
    server | python3 -c 'import json,sys; s=json.load(sys.stdin); print({k: s.get(k) for k in ("id","type","status","ip","ssh_username","deletable_at","deletion_scheduled")})' ;;
  delete)
    scw DELETE "/servers/$(cat "$state")" && rm -f "$state" && echo deleted \
      || echo "not deleted (before its 24 hours?): it is flagged and Scaleway deletes it at deletable_at" ;;
  *)
    sed -n '2,/^set -euo/p' "$0" | sed '$d'; exit 2 ;;
esac
