#!/usr/bin/env bash
# One complete platform run, for a person or a coding agent: create the machines (Spot), set each
# up, run every suite and the desktop checks on all of them in parallel, fetch the results, destroy
# everything. Run it only after the user agreed on the profile, the platforms and the cost
# (../README.md); `--estimate` prints the current prices and stops.
#
#   full-run.sh [--platforms ubuntu,windows,wsl] [--aws [--aws-write] [--slow] [--model]]
#               [--suites "unit e2e ui ext ext-editors"] [--no-desktop] [--var name=value ...] [--keep] [--estimate]
#
#   --platforms     any of ubuntu, windows, wsl, scaleway, mac. Default: ubuntu,windows,wsl.
#                   scaleway = a Scaleway Mac mini (scaleway-mac.sh: 24 hours at least, reused
#                   while they last); mac = an EC2 Mac dedicated host (24 hours at least, dearer)
#   --aws           also the `aws` scenarios: a test cactus role is deployed in the machines'
#                   account, trusted by their instance role only (terraform/iam.tf); no user
#                   credentials reach the machines. Not on Scaleway (no instance role there)
#   --aws-write     with --aws: also the scenarios that change IAM (an inline policy on that role)
#   --slow          with --aws: also the scenarios that wait for CloudTrail (`cactus scan`)
#   --model         also the scenarios that send a few tokens to a model (CACTUS_E2E_MODEL=1)
#   --var name=value  passed to Terraform: the network (enable_nat=true, existing_subnet_id=...,
#                   existing_subnet_public_ip=...), instance types, region, az
#   --keep          leave the machines up at the end (destroy later: ../README.md, Cleanup)
#
# With CACTUS_TEST_LOGINS set (a folder in your home: logins.sh), the agents' and editors' logins are
# installed on the AWS machines before the suites, and the desktop checks also check that they reach
# the container and that each agent answers one prompt. Not on the Macs yet.
#
# Results: tests/infra/out/<run>/ with one folder per platform (JUnit XML, coverage, logs,
# screenshots), one log per platform and SUMMARY.md. Exit status 0 only if everything passed.
set -uo pipefail
: "${CACTUS_TEST_PROFILE:?set CACTUS_TEST_PROFILE to the AWS profile the user chose for the test machines}"
here=$(cd "$(dirname "$0")" && pwd)
INFRA=$(cd "$here/.." && pwd)
export AWS_PROFILE=$CACTUS_TEST_PROFILE

platforms=ubuntu,windows,wsl; keep=0; estimate=0; desktop=1; aws=0; extra=()
while [ $# -gt 0 ]; do
  case $1 in
    --platforms) platforms=$2; shift ;;
    --aws) aws=1 ;;
    --var) extra+=(-var "$2"); shift ;;
    --model) export CACTUS_E2E_MODEL=1 ;;
    --aws-write) export CACTUS_E2E_AWS_WRITE=1 ;;
    --slow) export CACTUS_E2E_SLOW=1 ;;
    --suites) export SUITES=$2; shift ;;
    --no-desktop) desktop=0 ;;
    --keep) keep=1 ;;
    --estimate) estimate=1 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
  shift
done
has() { case ",$platforms," in *",$1,"*) return 0 ;; esac; return 1; }
region=$(sed -n 's/^ *default *= *"\(..-[a-z]*-[0-9]\)".*/\1/p' "$INFRA/terraform/main.tf" | head -1)
for v in "${extra[@]}"; do case $v in region=*) region=${v#region=} ;; esac; done
if [ $aws = 0 ] && [ -n "${CACTUS_E2E_AWS_WRITE:-}${CACTUS_E2E_SLOW:-}" ]; then
  echo "--aws-write and --slow need --aws" >&2; exit 2
fi

if [ $estimate = 1 ]; then
  # Spot prices move: the last few per type, and what the platforms chosen cost per hour.
  echo "Spot prices now in $region (USD/hour):"
  for os in Linux/UNIX Windows; do
    for t in m8i.large m8i.xlarge; do
      p=$(aws ec2 describe-spot-price-history --region "$region" --instance-types $t --product-descriptions "$os" \
          --start-time "$(date -u +%Y-%m-%dT%H:%M:%S)" --query 'SpotPriceHistory[0].SpotPrice' --output text)
      echo "  $os $t: $p"
    done
  done
  echo "Plus about 0.005 \$/h per public IPv4 address and the EBS volumes while they exist."
  case " ${extra[*]} " in *enable_nat=true*) echo "enable_nat: plus the NAT gateway, about 0.05 \$/h and its traffic." ;; esac
  echo "A full run (setup + suites + desktop checks) takes about 2-3 hours on Windows, 1-1.5 on Ubuntu."
  has mac && echo "mac: an EC2 Mac dedicated host is billed 24 hours at least (see ../README.md)."
  has scaleway && echo "scaleway: a Mac mini is billed 24 hours at least (see ../README.md, macOS on Scaleway)."
  exit 0
fi

flags=(-var "profile=$CACTUS_TEST_PROFILE")
for p in ubuntu windows wsl mac; do
  if has $p; then flags+=(-var "enable_$p=true"); else flags+=(-var "enable_$p=false"); fi
done
flags+=(-var "aws_scenarios=$([ $aws = 1 ] && echo true || echo false)")
flags+=(-var "aws_write=$([ -n "${CACTUS_E2E_AWS_WRITE:-}" ] && echo true || echo false)")
flags+=("${extra[@]}")
run=$(date +%Y%m%d-%H%M%S)
OUT="$INFRA/out/$run"; mkdir -p "$OUT"
echo "run $run: platforms $platforms; logs and results in $OUT"

destroy() {
  [ -n "${TEST_LOGINS:-}" ] && "$here/logins.sh" delete
  if [ $keep = 1 ]; then echo "--keep: the machines stay up; destroy them with: terraform -chdir=$INFRA/terraform destroy ${flags[*]}"; return; fi
  echo "destroying everything"
  terraform -chdir="$INFRA/terraform" destroy -auto-approve -input=false "${flags[@]}" > "$OUT/destroy.log" 2>&1 \
    || echo "destroy failed (a Mac host cannot be released for 24 hours): see $OUT/destroy.log and ../README.md, Cleanup"
}
terraform -chdir="$INFRA/terraform" init -input=false > "$OUT/init.log" 2>&1 || { tail "$OUT/init.log"; exit 1; }
terraform -chdir="$INFRA/terraform" apply -auto-approve -input=false "${flags[@]}" > "$OUT/apply.log" 2>&1
applied=$?
trap destroy EXIT
[ $applied = 0 ] || { tail -20 "$OUT/apply.log"; exit 1; }
source "$here/env.sh"; set +e   # env.sh's errexit would end the run at the first failed check
id_of() { terraform -chdir="$INFRA/terraform" output -raw "${1}_id"; }
if [ -n "${CACTUS_TEST_LOGINS:-}" ]; then
  echo "logins from $CACTUS_TEST_LOGINS:"
  "$here/logins.sh" upload && export TEST_LOGINS=1 || { echo "the logins could not be uploaded"; exit 1; }
fi

if [ $aws = 1 ]; then
  # The machines' instance role is the scenarios' host profile; the role they assume is the
  # test cactus role Terraform deployed in the same account.
  export CACTUS_E2E_AWS=1 CACTUS_E2E_REGION=$AWS_REGION
  export CACTUS_E2E_ROLE; CACTUS_E2E_ROLE=$(terraform -chdir="$INFRA/terraform" output -raw agent_role_name)
fi

# Online in SSM and answering a command; after a reboot the old status lingers for a while.
online() {
  local id=$1 kind=$2 i st probe
  probe=$(mktemp); echo 'echo ready' > "$probe"
  for i in $(seq 1 120); do
    st=$(aws ssm describe-instance-information --filters "Key=InstanceIds,Values=$id" \
         --query 'InstanceInformationList[0].PingStatus' --output text 2>/dev/null)
    if [ "$st" = Online ] && "$here/run.sh" "$id" "$kind" "$probe" 120 >/dev/null 2>&1; then rm -f "$probe"; return 0; fi
    state=$(aws ec2 describe-instances --instance-ids "$id" --query 'Reservations[0].Instances[0].State.Name' --output text 2>/dev/null)
    case $state in terminated|shutting-down) echo "instance $id is $state (Spot interruption?)"; rm -f "$probe"; return 1 ;; esac
    sleep 20
  done
  rm -f "$probe"; echo "instance $id never came online"; return 1
}
step() {  # step <label> <command...>: one line per step in the platform's log
  echo "---- $1 ($(date +%H:%M:%S))"; shift
  "$@"; local rc=$?
  echo "---- exit $rc"; return $rc
}
reboot_windows() {
  local cmd; cmd=$(mktemp); echo 'shutdown.exe /r /t 5 /f' > "$cmd"
  "$here/run.sh" "$1" windows "$cmd" 120; rm -f "$cmd"; sleep 120; online "$1" windows
}
windows_base() {  # setup stages shared by the Windows and WSL machines
  local id=$1
  step setup online "$id" windows || return 1
  step stage-1 "$here/run.sh" "$id" windows "$here/windows-setup.ps1" 3600 || return 1
  step reboot reboot_windows "$id" || return 1
  step stage-2 "$here/run.sh" "$id" windows "$here/windows-setup-2.ps1" 1800 || return 1
}

run_ubuntu() {
  local id; id=$(id_of ubuntu); local rc=0
  step online online "$id" linux || return 1
  step setup "$here/run.sh" "$id" linux "$here/ubuntu-setup.sh" 3600 || return 1
  [ -n "${TEST_LOGINS:-}" ] && { WANT_LOGINS=1 step logins "$here/linux-job.sh" "$id" "$here/ubuntu-logins.sh" || return 1; }
  RESULTS_NAME=ubuntu step suites "$here/linux-job.sh" "$id" "$here/ubuntu-cactus.sh" || rc=1
  [ $desktop = 1 ] && { RESULTS_NAME=ubuntu-desktop step desktop "$here/linux-job.sh" "$id" "$here/ubuntu-agents.sh" || rc=1; }
  return $rc
}
run_windows() {
  local id; id=$(id_of windows); local rc=0 w
  windows_base "$id" || return 1
  w=$(mktemp --suffix .ps1); python3 "$here/as-tester.py" "$here/windows-podman.ps1" --elevated > "$w"
  step podman "$here/run.sh" "$id" windows "$w" 3600; rm -f "$w"
  RESULTS_NAME=windows-editors step editors "$here/win-job.sh" "$id" "$here/windows-editors.ps1" || rc=1
  [ -n "${TEST_LOGINS:-}" ] && { WANT_LOGINS=1 step logins "$here/win-job.sh" "$id" "$here/windows-logins.ps1" || return 1; }
  RESULTS_NAME=windows step suites "$here/win-job.sh" "$id" "$here/windows-cactus.ps1" || rc=1
  [ $desktop = 1 ] && { RESULTS_NAME=windows-desktop step desktop "$here/win-job.sh" "$id" "$here/windows-agents.ps1" || rc=1; }
  return $rc
}
run_wsl() {
  local id; id=$(id_of wsl); local rc=0 j
  windows_base "$id" || return 1
  RESULTS_NAME=wsl-setup step wsl-setup "$here/win-job.sh" "$id" "$here/wsl-setup.ps1" || return 1
  RESULTS_NAME=wsl-editors step editors "$here/win-job.sh" "$id" "$here/windows-editors.ps1" || rc=1
  if [ -n "${TEST_LOGINS:-}" ]; then
    j=$(mktemp --suffix .ps1); cat "$here/wsl-agents.ps1" "$here/windows-logins.ps1" > "$j"
    WANT_LOGINS=1 step logins "$here/win-job.sh" "$id" "$j"; local lrc=$?; rm -f "$j"; [ $lrc = 0 ] || return 1
  fi
  RESULTS_NAME=wsl step suites "$here/win-job.sh" "$id" "$here/wsl-cactus.ps1" || rc=1
  if [ $desktop = 1 ]; then
    j=$(mktemp --suffix .ps1); cat "$here/wsl-agents.ps1" "$here/windows-agents.ps1" > "$j"
    RESULTS_NAME=wsl-desktop step desktop "$here/win-job.sh" "$id" "$j" || rc=1; rm -f "$j"
  fi
  return $rc
}
run_mac() {
  local id; id=$(id_of mac); local rc=0
  step online online "$id" linux || return 1
  # An account's SSM Quick Setup may still be updating the agent: see ../README.md, macOS.
  step setup "$here/run.sh" "$id" linux "$here/mac-setup.sh" 1800 || return 1
  sleep 180; step reboot online "$id" linux || return 1
  step install "$here/mac-job.sh" "$id" "$here/mac-install.sh" 7200 || return 1
  RESULTS_NAME=mac step suites "$here/mac-job.sh" "$id" "$here/mac-cactus.sh" || rc=1
  [ $desktop = 1 ] && { RESULTS_NAME=mac-desktop step desktop "$here/mac-job.sh" "$id" "$here/mac-agents.sh" || rc=1; }
  return $rc
}

run_scaleway() {
  # A Mac mini already ordered in the last 24 hours is reused: it is paid for that long anyway.
  local rc=0
  if [ ! -s "$INFRA/out/scaleway-mac.id" ]; then
    step create "$here/scaleway-mac.sh" create || return 1
  fi
  if [ ! -e "$INFRA/out/scaleway-mac.setup" ]; then
    step setup "$here/scaleway-mac.sh" setup && date > "$INFRA/out/scaleway-mac.setup" || return 1
  fi
  # No instance role on Scaleway: the AWS scenarios are left out there.
  CACTUS_E2E_AWS= RESULTS_NAME=scaleway step suites "$here/scaleway-mac.sh" job "$here/mac-cactus.sh" || rc=1
  [ $desktop = 1 ] && { RESULTS_NAME=scaleway-desktop step desktop "$here/scaleway-mac.sh" job "$here/mac-agents.sh" || rc=1; }
  step info "$here/scaleway-mac.sh" info
  return $rc
}

pids=""
for p in ubuntu windows wsl mac scaleway; do
  has $p || continue
  ( run_$p > "$OUT/$p.log" 2>&1; echo $? > "$OUT/$p.rc" ) &
  pids="$pids $!"
  echo "$p: started (tail -f $OUT/$p.log)"
done
wait $pids

# Results: each suite job uploaded <platform>.tgz; unpack them and summarize.
status=0
{
  echo "# Run $run"
  echo
  echo "| Platform | Result | Suites |"
  echo "|---|---|---|"
} > "$OUT/SUMMARY.md"
for p in ubuntu windows wsl mac scaleway; do
  has $p || continue
  rc=$(cat "$OUT/$p.rc" 2>/dev/null || echo 1); [ "$rc" = 0 ] || status=1
  mkdir -p "$OUT/$p"
  "$here/get.sh" "$p.tgz" "$OUT/$p.tgz" 2>/dev/null && tar -xzf "$OUT/$p.tgz" -C "$OUT/$p" && rm -f "$OUT/$p.tgz"
  suites=$(tr '\n' ';' < "$OUT/$p/summary.txt" 2>/dev/null)
  desk=$(grep -E '^(PASS|FAIL) ' "$OUT/$p.log" | tr '\n' ';')
  echo "| $p | $([ "$rc" = 0 ] && echo pass || echo FAIL) | ${suites:-no results} ${desk} |" >> "$OUT/SUMMARY.md"
done
python3 - "$OUT" >> "$OUT/SUMMARY.md" <<'PY'
# Totals from the JUnit XML files, and each failure's test id, so a reader knows where to look.
import sys, pathlib, xml.etree.ElementTree as ET
out = pathlib.Path(sys.argv[1])
print("\n| Platform | Suite | Tests | Failed | Errors | Skipped |\n|---|---|---|---|---|---|")
failures = []
for xml in sorted(out.glob("*/**/*.xml")):  # the suites' files, and the extension's one folder down
    if xml.name == "coverage.xml":
        continue
    platform = xml.relative_to(out).parts[0]
    try:
        root = ET.parse(xml).getroot()
    except ET.ParseError:
        print(f"| {platform} | {xml.stem} | unreadable | | | |")
        continue
    suites = [root] if root.tag == "testsuite" else list(root)
    n = {k: sum(int(s.get(k, 0)) for s in suites) for k in ("tests", "failures", "errors", "skipped")}
    print(f"| {platform} | {xml.stem} | {n['tests']} | {n['failures']} | {n['errors']} | {n['skipped']} |")
    for case in root.iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            failures.append(f"- {platform}/{xml.stem}: {case.get('classname')}::{case.get('name')}")
for cov in sorted(out.glob("*/coverage.xml")):
    rate = float(ET.parse(cov).getroot().get("line-rate", 0))
    print(f"\nCoverage {cov.parent.name}: {rate:.0%} of lines")
if failures:
    print("\n## Failures\n")
    print("\n".join(failures[:200]))
PY
cat "$OUT/SUMMARY.md"
exit $status
