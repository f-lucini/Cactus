# A mac-job.sh job: install the working tree as ec2-user, run the unit tests and the e2e scenarios
# that need no AWS login, then the desktop checks 1-2 (VS Code attaches; it closes at stop).
# colima shares only the home directory with the containers: pytest's temporary directories go there.
rm -rf ~/cactus && mkdir -p ~/cactus && cd ~/cactus && curl -fsSL "$CODE_URL" | tar -xz
[ -d ~/venv ] || python3.13 -m venv ~/venv
. ~/venv/bin/activate && pip install -q -e '.[dev,ui]'
python -m pytest -q -p no:cacheprovider 2>&1 | tail -1
CACTUS_E2E=1 python -m pytest tests/e2e -m 'not aws' -q -rs -p no:cacheprovider --basetemp ~/e2e-tmp 2>&1 | tail -6
mkdir -p ~/ws/demo && cd ~/ws/demo && { [ -d .git ] || { git init -q; echo demo > README.md; git add .; git -c user.name=t -c user.email=t@t commit -qm init; }; }
cd ~; pkill -f "Visual Studio Code.app/Contents/MacOS/Code"; sleep 3
PYTHONUNBUFFERED=1 nohup cactus start --no-aws --yes ~/ws/demo > ~/start.log 2>&1 &
for i in $(seq 1 120); do code --status 2>/dev/null | grep -q "Dev Container" && break; sleep 5; done
C=$(docker ps -q --filter label=cactus.workspace)
for i in $(seq 1 60); do docker exec -u vscode "$C" sh -c 'grep -q session-window ~/.vscode-server/data/logs/*/exthost*/remoteexthost.log' 2>/dev/null && break; sleep 5; done
echo "1. attached: $(code --status 2>/dev/null | grep -o '\[Dev Container[^]]*\]')"
cactus stop ~/ws/demo | tail -1
for i in $(seq 1 30); do code --status 2>/dev/null | grep -q "Dev Container" || break; sleep 1; done
sleep 5
echo "2. window gone after ${i}s: $(code --status 2>/dev/null | grep -c 'Dev Container') left; containers left: $(docker ps -aq --filter label=cactus.workspace | wc -l | tr -d ' ')"
