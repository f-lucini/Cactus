#!/usr/bin/env bash
# The whole test suite on one Linux, WSL or macOS test machine, as the user the tests run as
# (never root). Started by ubuntu-cactus.sh, wsl-cactus.ps1 and mac-cactus.sh, from the
# working tree they unpacked into ~/cactus. Environment:
#   CODE_URL     the working tree (push.sh), already unpacked by the caller
#   RESULTS_URL  presigned PUT for results.tgz (put-url.sh): JUnit XML, coverage, logs, screenshots
#   CREDS_URL    optional: presigned GET of short-lived AWS credentials (aws-creds.sh); with it the
#                `aws` scenarios run on the profile cactus-e2e, else they are left out
#   CACTUS_E2E_ROLE, CACTUS_E2E_MODEL  passed through to the e2e suite
#   SUITES       which suites, default "unit e2e ui ext"
# Each suite's exit code goes to summary.txt; the script itself fails if any suite failed.
# bash 3.2 compatible (macOS): no associative arrays, no ${var,,}.
set -u
cd ~/cactus
OUT=~/results
rm -rf "$OUT" && mkdir -p "$OUT"
SUITES=${SUITES:-unit e2e ui ext}
[ -d ~/venv ] || python3 -m venv ~/venv
. ~/venv/bin/activate
pip install -q -e '.[dev,ui]' 'coverage>=7.10' playwright > "$OUT/install.log" 2>&1 || { tail "$OUT/install.log"; exit 1; }
# The browser only: its system libraries come with the machine's setup (root).
python -m playwright install chromium >> "$OUT/install.log" 2>&1

# Measure the host code in the pytest process and in the `python -m cactus` and `cactus-ui`
# processes the e2e and UI tests start (coverage's subprocess patch, 7.10 and later).
cat > "$OUT/.coveragerc" <<'RC'
[run]
source = cactus, api
branch = true
parallel = true
patch = subprocess
RC
export COVERAGE_RCFILE="$OUT/.coveragerc"
export COVERAGE_FILE="$OUT/.coverage"

if [ -n "${CREDS_URL:-}" ]; then
  # Short-lived credentials of the profile the user named for the AWS scenarios: a profile of
  # its own, so nothing else on the machine uses them. They expire on their own.
  mkdir -p ~/.aws && chmod 700 ~/.aws
  curl -fsSL "$CREDS_URL" -o ~/.aws/credentials && chmod 600 ~/.aws/credentials
  printf '[profile cactus-e2e]\nregion = %s\n' "${CACTUS_E2E_REGION:-eu-west-1}" > ~/.aws/config
  export CACTUS_E2E_PROFILE=cactus-e2e
  export CACTUS_E2E_BEDROCK_PROFILE=${CACTUS_E2E_BEDROCK_PROFILE:-cactus-e2e}   # the scan's analysis, with --model
  E2E_MARKERS="e2e or not e2e"
else
  E2E_MARKERS="not aws"
fi

# A display for the extension host and the editors (Linux and WSL): Xvfb when none is set.
if [ "$(uname)" = Linux ] && [ -z "${DISPLAY:-}" ] && command -v Xvfb >/dev/null; then
  pgrep -x Xvfb >/dev/null || { Xvfb :99 -screen 0 1600x1000x24 >/dev/null 2>&1 & sleep 2; }
  export DISPLAY=:99
fi

# colima shares only the home directory with containers, and pytest's temporary directories are
# under /var/folders on macOS.
BASETEMP=""
[ "$(uname)" = Darwin ] && rm -rf ~/pytest-tmp && BASETEMP="--basetemp=$HOME/pytest-tmp"

suite() {  # suite <name> <command...>: log, exit code in summary.txt
  name=$1; shift
  echo "== $name"
  start=$(date +%s)
  "$@" > "$OUT/$name.log" 2>&1
  code=$?
  echo "$name: exit $code ($(( $(date +%s) - start ))s)" | tee -a "$OUT/summary.txt"
  tail -3 "$OUT/$name.log"
}

for s in $SUITES; do
  case $s in
    unit)
      suite unit coverage run -m pytest -q -p no:cacheprovider --junitxml="$OUT/unit.xml" ;;
    e2e)
      suite e2e env CACTUS_E2E=1 coverage run -m pytest tests/e2e -m "$E2E_MARKERS" -q -rs -p no:cacheprovider \
        $BASETEMP --junitxml="$OUT/e2e.xml" ;;
    ui)
      # The Web UI is built from the checkout (dist/ is not committed), as a user's install builds it.
      suite ui-build bash -c 'cd ui/web && npm ci --no-audit --no-fund && npm run build'
      suite ui env CACTUS_UI_TESTS=1 CACTUS_E2E=1 CACTUS_UI_ARTIFACTS="$OUT/ui" coverage run -m pytest tests/ui \
        -q -rs -p no:cacheprovider $BASETEMP --junitxml="$OUT/ui.xml" ;;
    ext)
      suite ext bash -c 'cd ui/vscode-extension && npm ci --no-audit --no-fund && CACTUS_EXT_TESTS=1 CACTUS_PYTHON="$(command -v python)" CACTUS_EXT_ARTIFACTS="$0/ext" npm test' "$OUT" ;;
  esac
done

# Results of a suite run outside this shell (wsl-cactus.ps1: the extension from Windows' VS Code),
# with its exit code in exit.txt.
if [ -n "${EXTRA_RESULTS:-}" ] && [ -f "$EXTRA_RESULTS/exit.txt" ]; then
  name=$(basename "$EXTRA_RESULTS")
  cp -r "$EXTRA_RESULTS" "$OUT/$name"
  echo "$name: exit $(tr -dc '0-9' < "$EXTRA_RESULTS/exit.txt") (run from Windows)" | tee -a "$OUT/summary.txt"
fi

coverage combine -q >/dev/null 2>&1
coverage report --skip-empty > "$OUT/coverage.txt" 2>&1 && tail -1 "$OUT/coverage.txt"
coverage xml -q -o "$OUT/coverage.xml" >/dev/null 2>&1
{ uname -a; python --version; docker version --format 'docker {{.Client.Version}} / {{.Server.Version}}' 2>&1; } > "$OUT/platform.txt"
tar -czf ~/results.tgz -C "$OUT" .
[ -n "${RESULTS_URL:-}" ] && curl -fsS -T ~/results.tgz "$RESULTS_URL" && echo "results uploaded"
! grep -qv 'exit 0 ' "$OUT/summary.txt"
