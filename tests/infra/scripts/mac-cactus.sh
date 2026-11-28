# A mac-job.sh job (EC2 Mac) or scaleway-mac.sh job (Scaleway Mac mini): unpack the working tree
# ($CODE_URL; scaleway-mac.sh copies it to ~/cactus over SSH instead) and run test-suite.sh (unit,
# e2e, Web UI, extension), then the desktop checks 1-2 (VS Code attaches; it closes at stop), with
# a PASS or FAIL line.
if [ -n "${CODE_URL:-}" ]; then
  rm -rf ~/cactus && mkdir -p ~/cactus && cd ~/cactus && curl -fsSL "$CODE_URL" | tar -xz
else
  cd ~/cactus || exit 1
fi
[ -d ~/venv ] || python3.13 -m venv ~/venv
bash tests/infra/scripts/test-suite.sh; suites=$?
# shellcheck source=/dev/null
. ~/venv/bin/activate
mkdir -p ~/ws/demo && cd ~/ws/demo || exit 1
{ [ -d .git ] || { git init -q; echo demo > README.md; git add .; git -c user.name=t -c user.email=t@t commit -qm init; }; }
cd ~ || exit 1; pkill -f "Visual Studio Code.app/Contents/MacOS/Code"; sleep 3
PYTHONUNBUFFERED=1 nohup cactus start -p none --yes ~/ws/demo > ~/start.log 2>&1 &
# VS Code attaches over SSH, the default (--ide vscode,attach=ssh).
for i in $(seq 1 120); do code --status 2>/dev/null | grep -q "SSH:" && break; sleep 5; done
C=$(docker ps -q --filter label=cactus.workspace)
for i in $(seq 1 60); do docker exec -u vscode "$C" sh -c 'grep -q session-window ~/.vscode-server/data/logs/*/exthost*/remoteexthost.log' 2>/dev/null && break; sleep 5; done
attached=$(code --status 2>/dev/null | grep -o '\[SSH:[^]]*\]' | head -1)
echo "1. attached: $attached"
cactus stop ~/ws/demo | tail -1
for i in $(seq 1 30); do code --status 2>/dev/null | grep -q "SSH:" || break; sleep 1; done
sleep 5
left=$(code --status 2>/dev/null | grep -c 'SSH:'); containers=$(docker ps -aq --filter label=cactus.workspace | wc -l | tr -d ' ')
echo "2. window gone after ${i}s: $left left; containers left: $containers"
if [ -n "$attached" ] && [ "$left" -eq 0 ] && [ "$containers" -eq 0 ]; then echo "PASS desktop 1-2"; else echo "FAIL desktop 1-2"; suites=1; fi
exit $suites
