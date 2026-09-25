#!/usr/bin/env bash
# A linux-job.sh job ($CODE_URL defined): install the working tree as `ubuntu`
# and run the unit tests and the e2e scenarios that need no AWS login.
set -e
sudo -u ubuntu -H bash -lc "
set -e
rm -rf ~/cactus && mkdir -p ~/cactus && cd ~/cactus && curl -fsSL '$CODE_URL' | tar -xz
[ -d ~/venv ] || python3 -m venv ~/venv
. ~/venv/bin/activate && pip install -q -e '.[dev,ui]'
python -m pytest -q 2>&1 | tail -1
CACTUS_E2E=1 python -m pytest tests/e2e -m 'not aws' -q -rs 2>&1 | tail -6
"
